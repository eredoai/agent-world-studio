"""Read the common evaluation artifacts written by agws evaluate."""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..bundle_manifest import BundleManifest
from ..evaluation.evidence import read_private_grade
from ..evaluation.results import (
    AttemptFailure,
    AttemptGrade,
    AttemptHeartbeat,
    AttemptStart,
    SavedConfig,
    SavedScores,
    ScoredEpisode,
)
from ..llm.usage import Usage, combined
from ..models import CompanySpec
from ..scenarios import TaskSpec
from .artifacts import is_evaluation_run, list_artifacts, output_folders
from .loaders import BundleError, read_model
from .stages import check_hashes, read_bundle
from .usage import RunUsage

STALE_AFTER = timedelta(seconds=90)
FAILURE_STATUS = {"GradeError": "Grade error", "GradeInterrupted": "Interrupted"}


@dataclass
class Attempt:
    scenario_id: str
    status: str
    grade: AttemptGrade | None = None
    failure: AttemptFailure | None = None
    last_seen: datetime | None = None


@dataclass
class Run:
    path: str
    config: SavedConfig | None
    status: str
    scores: SavedScores | None = None
    problem: str | None = None
    attempts: list[Attempt] = field(default_factory=list)
    usage: RunUsage | None = None
    usage_problem: str | None = None
    number: int = 0
    company: str = "Unknown company"

    @property
    def passed(self) -> int:
        return sum(e.score for e in self.episodes)

    @property
    def graded(self) -> int:
        return len(self.episodes)

    @property
    def episodes(self) -> list[ScoredEpisode]:
        if self.scores:
            return self.scores.episodes
        return [a.grade.episode for a in self.attempts if a.grade]

    @property
    def revision(self) -> str | None:
        return (self.config and self.config.bundle_revision) or (
            self.scores.bundle_revision if self.scores else None
        )


@dataclass
class Trace:
    scenario_id: str
    episode: ScoredEpisode | None
    attempt: Attempt | None
    task: TaskSpec | None = None
    solver: Usage | None = None
    judge: Usage | None = None
    total: Usage | None = None
    duration: timedelta | None = None
    judged: bool = False
    evidence: bool = False
    judge_unknown: bool = False
    problem: str | None = None

    @property
    def status(self) -> str:
        if self.episode:
            return "Passed" if self.episode.score else "Failed"
        return self.attempt.status if self.attempt else "No result"

    @property
    def name(self) -> str:
        key = self.task.task_plan_id if self.task else self.scenario_id
        return key.replace("_", " ").capitalize()


def _traces(
    directory: Path, run: Run, bundle_path: Path | None, reviewer: bool
) -> list[Trace]:
    episodes = {e.scenario_id: e for e in run.episodes}
    attempts = {a.scenario_id: a for a in run.attempts}
    traces = []
    bundle = None
    if bundle_path:
        try:
            bundle = read_bundle(bundle_path)
        except BundleError as error:
            run.problem = str(error)
    task_ids = set(bundle.ids) if bundle else set()
    progress = directory / "progress"
    local_progress = progress.resolve() == progress
    for key in run.config.scenario_ids:
        episode = episodes.get(key)
        attempt = attempts.get(key)
        trace = Trace(key, episode, attempt)
        traces.append(trace)
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", key):
            trace.problem = "Invalid scenario ID"
            continue
        if bundle and bundle.manifest and key in task_ids:
            name = f"scenarios/{key}/task.json"
            try:
                if name not in bundle.manifest.artifact_hashes:
                    raise BundleError("Missing task hash")
                check_hashes(bundle.path, {name: bundle.manifest.artifact_hashes[name]})
                task = read_model(bundle.path / name, TaskSpec)
                if not task or task.scenario_id != key:
                    raise BundleError(
                        "Task identity differs from the selected scenario"
                    )
                trace.task = task
            except BundleError as error:
                trace.problem = str(error)
        if not episode:
            continue
        trace.judge_unknown = "answer_rubric" in episode.assertions
        saved = run.usage.by_scenario.get(key) if run.usage else None
        try:
            if not local_progress:
                raise BundleError("Progress directory resolves outside the run")
            start = read_model(progress / f"{key}.start.json", AttemptStart)
            grade = (
                attempt.grade
                if attempt
                else read_model(progress / f"{key}.grade.json", AttemptGrade)
            )
            if grade and grade.episode != episode:
                raise BundleError("Grade differs from the saved result")
            if saved and start and start.attempt_id != saved.attempt_id:
                raise BundleError("Usage belongs to another attempt")
            if (
                start
                and grade
                and start.started_at.tzinfo
                and grade.completed_at.tzinfo
            ):
                trace.duration = grade.completed_at - start.started_at
            trace.solver = (
                saved.solver if saved else grade.solver_usage if grade else None
            )
            trace.judge = saved.judge if saved else None
            trace.total = saved.total if saved else None
            if saved and (saved.judge or saved.total):
                trace.judge_unknown = False
            if not saved and "answer_rubric" not in episode.assertions:
                trace.total = trace.solver
        except BundleError as error:
            trace.problem = str(error)
        if reviewer:
            private = directory / "private" / f"{key}.json"
            trace.evidence = private.resolve() == private and private.is_file()
            if "answer_rubric" in episode.assertions:
                try:
                    record = read_private_grade(directory, run.config, episode)
                except (ValueError, OSError):
                    record = None
                    trace.problem = "Invalid private grading evidence"
                trace.judged = bool(record and record.judge)
                trace.judge = record.judge_usage if record else None
                trace.judge_unknown = not record or (
                    trace.judged and trace.judge is None
                )
                if trace.judge_unknown:
                    trace.total = None
                elif trace.judge:
                    trace.total = combined([trace.solver, trace.judge])
                else:
                    trace.total = trace.solver
    return traces


def _comparison(runs: list[Run], current: Run, baseline: str | None) -> dict:
    candidates = [
        run
        for run in runs
        if run is not current
        and run.scores
        and current.scores
        and run.revision == current.revision
        and run.config.runtime_revision
        and run.config.runtime_revision == current.config.runtime_revision
    ]
    base = (
        next((r for r in candidates if r.path == baseline), None)
        if baseline
        else next(iter(candidates), None)
    )
    before = {e.scenario_id: e.score for e in base.episodes} if base else {}
    pairs = [
        (e, before[e.scenario_id]) for e in current.episodes if e.scenario_id in before
    ]
    pairs.sort(key=lambda pair: pair[0].score - pair[1])
    return dict(
        candidates=candidates,
        baseline=base,
        pairs=pairs,
        previous=sum(score for _, score in pairs),
        after=sum(e.score for e, _ in pairs),
        changed=sum(e.score != score for e, score in pairs),
    )


def _attempts(directory: Path, config: SavedConfig) -> list[Attempt]:
    progress = directory / "progress"
    if progress.is_symlink() or progress.resolve() != progress:
        raise BundleError("Progress directory resolves outside the run")
    now = datetime.now(UTC)
    attempts = []
    for key in config.scenario_ids:
        if key not in config.assertion_ids:
            raise BundleError(
                "Run configuration is missing its expected assertion inventory"
            )
        # assertion_ids keys are validated slugs before they become file names.
        failure = read_model(progress / f"{key}.failure.json", AttemptFailure)
        grade = read_model(progress / f"{key}.grade.json", AttemptGrade)
        if grade:
            grade.episode.check_identity(config, key)
        last_seen = None
        if failure:
            status = FAILURE_STATUS.get(failure.error, "Failed")
            grade = None
        elif grade:
            status = "Graded"
        elif start := read_model(progress / f"{key}.start.json", AttemptStart):
            heartbeat = read_model(progress / f"{key}.heartbeat.json", AttemptHeartbeat)
            last_seen = heartbeat.updated_at if heartbeat else start.started_at
            if last_seen.tzinfo is None:
                raise BundleError("Attempt timestamps require a time zone")
            status = "Stale" if now - last_seen > STALE_AFTER else "Running"
        else:
            status = "Pending"
        attempts.append(Attempt(key, status, grade, failure, last_seen))
    return attempts


def evaluation_view(
    root: Path,
    query: dict[str, str],
    *,
    companies: dict[str, str],
    reviewer: bool = False,
    result_sources: tuple[Path, ...] | None = None,
    bundle_sources: tuple[Path, ...] | None = None,
) -> dict:
    selected = query.get("run")
    revision = query.get("revision")
    evidence = query.get("evidence")
    rows = []
    companies = companies.copy()
    bundles = list(bundle_sources or ())
    for path, files, kind, _ in output_folders(root, sources=result_sources):
        if kind == "evaluation_bundle":
            bundles.append(path)
        if kind == "world" and "company.json" in files:
            try:
                company = read_model(path / "company.json", CompanySpec)
            except BundleError:
                continue
            if company:
                companies[company.company_id] = company.name
        if "config.json" not in files:
            continue
        try:
            config = read_model(path / "config.json", SavedConfig)
        except BundleError as error:
            if revision is None and is_evaluation_run(path, files):
                run = Run(
                    path.relative_to(root).as_posix(),
                    None,
                    "Unreadable",
                    problem=str(error),
                )
                rows.append(((path / "config.json").lstat().st_mtime_ns, run))
            continue
        if config is None:
            continue
        run = Run(path.relative_to(root).as_posix(), config, "No result")
        try:
            if config.started_at is not None:
                run.status = "Running"
                if "results.json" not in files or "failure.json" in files:
                    run.attempts = _attempts(path, config)
                    if any(a.status == "Stale" for a in run.attempts):
                        run.status = "Stale"
            if "failure.json" in files:
                failure = path / "failure.json"
                if failure.resolve() != failure:
                    raise BundleError("Failure artifact resolves outside the run")
                detail = json.loads(failure.read_bytes())
                if not isinstance(detail, dict) or not isinstance(
                    detail.get("error"), str
                ):
                    raise BundleError("Invalid evaluation failure record")
                run.status = FAILURE_STATUS.get(detail["error"], "Failed")
                run.problem = json.dumps(detail, ensure_ascii=False)
                for attempt in run.attempts:
                    if attempt.status == "Running":
                        attempt.status = "Interrupted"
            elif results := read_model(path / "results.json", SavedScores):
                if (
                    (results.backend, results.model, results.harness)
                    != (config.backend, config.model, config.harness)
                    or (
                        config.bundle_revision is not None
                        and config.bundle_revision != results.bundle_revision
                    )
                    or sorted(e.scenario_id for e in results.episodes)
                    != sorted(config.scenario_ids)
                    or any(
                        e.bundle_revision != results.bundle_revision
                        for e in results.episodes
                    )
                ):
                    raise BundleError("Result identity differs from the saved run")
                for episode in results.episodes:
                    episode.check_identity(config, episode.scenario_id)
                run.status = "Completed"
                run.scores = results
        except (BundleError, ValueError) as error:
            run.status, run.problem = "Unreadable", str(error)
        if "usage.json" in files and run.scores:
            try:
                usage = read_model(path / "usage.json", RunUsage)
                if usage and not usage.by_scenario.keys() <= set(config.scenario_ids):
                    raise BundleError("Usage does not match the task inventory")
                run.usage = usage
            except BundleError as error:
                run.usage_problem = str(error)
        if revision is None or revision == run.revision:
            rows.append(((path / "config.json").stat().st_mtime_ns, run))
    runs = [r for _, r in sorted(rows, key=lambda row: row[0], reverse=True)]
    for number, run in enumerate(reversed(runs), 1):
        run.number = number
        if run.config and run.config.company:
            company_id = run.config.company
            run.company = companies.get(
                company_id, company_id.replace("_", " ").title()
            )
    current = next((r for r in runs if r.path == selected), None)
    if selected is None and runs and evidence is None:
        current = runs[0]
    if selected is not None and current is None:
        raise BundleError("This evaluation run is unavailable in the workspace")
    if evidence is not None:
        if not reviewer:
            raise BundleError("Private grading evidence is unavailable")
        if current is None or current.config is None or current.status == "Unreadable":
            raise BundleError("Select a readable evaluation run to review evidence")
        episode = next((e for e in current.episodes if e.scenario_id == evidence), None)
        if episode is None:
            raise BundleError("This attempt has no recorded score in the selected run")
        try:
            grade = read_private_grade(root / current.path, current.config, episode)
        except ValueError as error:
            raise BundleError("Invalid private grading evidence") from error
        return dict(
            template="evidence.html", current=current, episode=episode, grade=grade
        )
    artifacts, bundle_path = [], None
    traces = []
    tab = query.get("tab", "traces")
    if tab not in {"traces", "overview", "reports", "compare", "runs"}:
        raise BundleError("Unknown evaluation view")
    data = {}
    if current:
        directory = root / current.path
        if current.revision:
            for bundle in sorted(
                bundles, key=lambda path: path != current.config.bundle
            ):
                if bundle.resolve() != bundle:
                    continue
                try:
                    manifest = read_model(bundle / "manifest.json", BundleManifest)
                except BundleError:
                    continue
                if manifest and manifest.bundle_revision == current.revision:
                    bundle_path = bundle.relative_to(root).as_posix()
                    break
        if not current.config or current.status == "Unreadable":
            tab = "runs"
        if tab == "overview" or (tab == "runs" and selected):
            artifacts = [
                f.path.relative_to(root).as_posix()
                for f in list_artifacts(directory)
                if f.path.relative_to(directory).parts[0] != "progress"
            ]
        if tab == "compare":
            data.update(_comparison(runs, current, query.get("baseline")))
        elif tab != "runs":
            traces = _traces(
                directory,
                current,
                root / bundle_path if bundle_path else None,
                reviewer,
            )
    else:
        tab = "runs"
    graded = [t for t in traces if t.episode]
    failed = [t for t in graded if not t.episode.score]
    judges = [t for t in graded if t.judge or t.judge_unknown]
    search = query.get("search", "").casefold()
    visible = [
        t
        for t in traces
        if (not query.get("outcome") or t.episode and t.status == query["outcome"])
        and search
        in f"{t.name} {t.scenario_id} {t.task.family_id if t.task else ''}".casefold()
    ]
    trace = next(
        (t for t in visible if t.scenario_id == query.get("trace")),
        next(iter(visible), None),
    )
    if tab == "overview":
        durations = [
            t.duration.total_seconds() for t in graded if t.duration is not None
        ]
        data["average_duration"] = (
            sum(durations) / len(graded)
            if graded and len(durations) == len(graded)
            else None
        )
        completed = {r.config.run_id or r.path: r for r in runs if r.scores}
        data.update(
            completed_count=len(completed),
            evaluation_total=combined(
                r.usage.total if r.usage else None for r in completed.values()
            ),
        )
        groups = {}
        for item in graded:
            name = item.task.family_id if item.task else item.scenario_id
            groups.setdefault(name, []).append(item)
        data["groups"] = groups
    if tab == "traces" and reviewer and trace and trace.evidence:
        try:
            record = read_private_grade(directory, current.config, trace.episode)
        except (ValueError, OSError):
            trace.problem = "Invalid private grading evidence"
        else:
            if record:
                data.update(receipts=record.receipts, answer=record.final_answer)
    return dict(
        runs=runs,
        current=current,
        artifacts=artifacts,
        bundle_path=bundle_path,
        tab=tab,
        traces=traces,
        visible=visible,
        trace=trace,
        failed=failed,
        judge_usage=combined(t.judge for t in judges),
        has_judges=bool(judges),
        solver_usage=combined(t.solver for t in graded),
        run_usage=combined(t.total for t in graded),
        **data,
    )
