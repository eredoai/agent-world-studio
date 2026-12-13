"""Read the common evaluation artifacts written by agws evaluate."""

import json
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
)
from .artifacts import is_evaluation_run, list_artifacts, output_folders
from .loaders import BundleError, read_model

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

    @property
    def passed(self) -> int:
        if self.scores:
            return sum(e.score for e in self.scores.episodes)
        return sum(a.grade.episode.score for a in self.attempts if a.grade)

    @property
    def graded(self) -> int:
        return sum(a.grade is not None for a in self.attempts)

    @property
    def revision(self) -> str | None:
        return (self.config and self.config.bundle_revision) or (
            self.scores.bundle_revision if self.scores else None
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
    selected: str | None,
    revision: str | None,
    *,
    evidence: str | None = None,
    reviewer: bool = False,
    result_sources: tuple[Path, ...] | None = None,
    bundle_sources: tuple[Path, ...] | None = None,
) -> dict:
    rows = []
    bundles = list(bundle_sources or ())
    for path, files, kind, _ in output_folders(root, sources=result_sources):
        if kind == "evaluation_bundle":
            bundles.append(path)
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
        if revision is None or revision == run.revision:
            rows.append(((path / "config.json").stat().st_mtime_ns, run))
    runs = [r for _, r in sorted(rows, key=lambda row: row[0], reverse=True)]
    current = next((r for r in runs if r.path == selected), None)
    if selected is not None and current is None:
        raise BundleError("This evaluation run is unavailable in the workspace")
    if evidence is not None:
        if not reviewer:
            raise BundleError("Private grading evidence is unavailable")
        if current is None or current.config is None or current.status == "Unreadable":
            raise BundleError("Select a readable evaluation run to review evidence")
        episodes = (
            current.scores.episodes
            if current.scores
            else [a.grade.episode for a in current.attempts if a.grade]
        )
        episode = next((e for e in episodes if e.scenario_id == evidence), None)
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
    evidence_ids = set()
    if current:
        if reviewer:
            private = root / current.path / "private"
            if private.resolve() == private and private.is_dir():
                evidence_ids = {
                    p.stem for p in private.glob("*.json") if not p.is_symlink()
                }
        artifacts = [
            f.path.relative_to(root).as_posix()
            for f in list_artifacts(root / current.path)
            if f.path.relative_to(root / current.path).parts[0] != "progress"
        ]
        if current.revision:
            # A copied workspace retains the revision even when its original bundle path has moved.
            for bundle in sorted(
                bundles, key=lambda path: path != current.config.bundle
            ):
                try:
                    manifest = read_model(bundle / "manifest.json", BundleManifest)
                except BundleError:
                    continue
                if manifest and manifest.bundle_revision == current.revision:
                    bundle_path = bundle.relative_to(root).as_posix()
                    break
    return dict(
        runs=runs,
        current=current,
        artifacts=artifacts,
        bundle_path=bundle_path,
        evidence_ids=evidence_ids,
    )
