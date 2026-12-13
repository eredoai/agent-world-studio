"""Publish evaluation progress and portable scores from independent runner processes."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkdtemp
from typing import TypedDict
from uuid import uuid4

from ..artifacts import runtime_revision, write_json
from ..llm.usage import Usage
from ..runtime.bundle import EvaluationBundle
from ..runtime.episode import StudioEpisode
from ..verification.acceptance import verify_policy_controls
from ..verification.judge import PROMPT_REVISION, SYSTEM_PROMPT, model_judge
from ..verification.queries import VerifierQueryError
from ..verification.visibility import check_rubric_visibility
from .config import EvaluationConfig
from .environment import RunEnvironment, Sampling
from .evidence import JudgeMetadata, PrivateGrade, read_private_grade
from .results import (
    AttemptFailure,
    AttemptGrade,
    AttemptHeartbeat,
    AttemptStart,
    SavedConfig,
    SavedScores,
    ScoredEpisode,
)
from .usage import EvaluationUsage


class NativeLimits(TypedDict, total=False):
    max_turns: int | None
    timeout_seconds: float | None
    max_concurrency: int | None


@dataclass(frozen=True)
class RunRecorder:
    directory: Path
    config: SavedConfig

    @classmethod
    def create(
        cls,
        config: EvaluationConfig,
        bundle: EvaluationBundle,
        *,
        company: str | None = None,
        harness: str | None = None,
        limits: NativeLimits | None = None,
        sampling: Sampling | None = None,
    ) -> "RunRecorder":
        manifest = bundle.manifest
        ids = config.scenario_ids or manifest.scenario_ids
        output = config.output_dir.resolve()
        if output.is_relative_to(config.bundle.resolve()):
            raise ValueError("Evaluation output must be outside the published bundle")
        inventory = {}
        for key in ids:
            item = bundle.scenario(key)
            verify_policy_controls(bundle.world, item)
            if item.verifier.general and item.verifier.general.rubric:
                with bundle.open_session(key) as session:
                    check_rubric_visibility(item, session.state(), session.tools())
            inventory[key] = item.verifier.assertion_ids
        settings = config.model_dump() | (limits or {})
        judge = config.native_judge(bundle)
        saved = SavedConfig.model_validate(
            settings
            | {
                "run_id": uuid4(),
                "judge": judge,
                "judge_prompt_revision": PROMPT_REVISION if judge else None,
                "bundle": config.bundle.resolve(),
                "bundle_revision": manifest.bundle_revision,
                "runtime_revision": runtime_revision(),
                "environment": RunEnvironment.capture(
                    manifest, config.backend, sampling or Sampling()
                ),
                "scenario_ids": ids,
                "assertion_ids": inventory,
                "company": company or bundle.world.company.company_id,
                "harness_name": harness,
                "started_at": datetime.now(UTC),
                "output_dir": output,
            }
        )
        output.mkdir(parents=True, exist_ok=True)
        directory = Path(mkdtemp(prefix=f"{config.backend}-", dir=output))
        (directory / "progress").mkdir()
        (directory / "private").mkdir(mode=0o700)
        write_json(
            directory / "config.json", saved.model_dump(mode="json", by_alias=True)
        )
        return cls(directory, saved)

    @classmethod
    def open(cls, directory: Path) -> "RunRecorder":
        path = Path(directory).resolve()
        config = SavedConfig.model_validate_json((path / "config.json").read_bytes())
        if set(config.scenario_ids) != config.assertion_ids.keys():
            raise ValueError(
                "Run configuration is missing its expected assertion inventory"
            )
        return cls(path, config)

    def _event(self, scenario_id: str, kind: str) -> Path:
        # assertion_ids keys have been validated as bundle slugs.
        if scenario_id not in self.config.assertion_ids:
            raise ValueError(f"Unknown scenario {scenario_id!r} in this run")
        return self.directory / "progress" / f"{scenario_id}.{kind}.json"

    def start(self, scenario_id: str) -> None:
        path = self._event(scenario_id, "start")
        if not path.exists():
            write_json(
                path, AttemptStart(started_at=datetime.now(UTC), attempt_id=uuid4())
            )

    @asynccontextmanager
    async def heartbeat(self, scenario_id: str) -> AsyncIterator[None]:
        path = self._event(scenario_id, "heartbeat")
        stopped = asyncio.Event()

        async def refresh() -> None:
            while not stopped.is_set():
                write_json(path, AttemptHeartbeat(updated_at=datetime.now(UTC)))
                try:
                    await asyncio.wait_for(stopped.wait(), timeout=30)
                except TimeoutError:
                    continue

        task = asyncio.create_task(refresh())
        try:
            yield
        finally:
            stopped.set()
            await task

    async def grade(self, episode: StudioEpisode, final_answer: str) -> ScoredEpisode:
        """Grade once, persisting private evidence before returning portable flags."""
        key = episode.scenario.scenario.id
        start = AttemptStart.model_validate_json(self._event(key, "start").read_bytes())
        config = self.config
        if (
            config.bundle_revision != episode.manifest.bundle_revision
            or config.runtime_revision != runtime_revision()
            or (config.judge and config.judge_prompt_revision != PROMPT_REVISION)
        ):
            raise ValueError(
                "Cannot grade with a different bundle, runtime or judge revision"
            )
        judge_usage = Usage()
        judge = model_judge(config.judge, usage=judge_usage) if config.judge else None
        try:
            job = episode.prepare_grade(final_answer, judge=judge)
            result = await asyncio.to_thread(job)
        except asyncio.CancelledError:
            self.fail("GradeInterrupted", key)
            raise
        except VerifierQueryError as error:
            self.fail("GradeError", key, query_error=error)
            raise ValueError(
                f"Cannot grade assertion {error.assertion_id}: {error.observed_shape}"
            ) from None
        except (ValueError, RuntimeError, TimeoutError):
            self.fail("GradeError", key)
            raise
        scored = ScoredEpisode(**episode.diagnostics(result), score=result.score)
        item = result.rubric_input
        judged = item is not None and bool(item.answer.strip())
        general = job.scenario.verifier.general
        queries = {check.id: check.sql for check in general.checks} if general else {}
        if general and general.rubric:
            queries["answer_rubric"] = general.rubric.evidence_sql
        evidence = PrivateGrade(
            run_id=config.run_id,
            attempt_id=start.attempt_id,
            company=config.company,
            scenario_id=key,
            bundle_revision=scored.bundle_revision,
            runtime_revision=scored.runtime_revision,
            result=result,
            final_answer=job.final_answer,
            receipts=job.trace,
            queries=queries,
            rubric_input=item,
            judge_usage=judge_usage if judge_usage.calls else None,
            judge=JudgeMetadata.from_config(config) if judged else None,
            judge_prompt=SYSTEM_PROMPT if judged else None,
        )
        evidence.check_identity(config, start, scored)
        private = self.directory / "private"
        if private.is_symlink():
            raise ValueError("Private diagnostics must stay inside the run")
        write_json(private / f"{key}.json", evidence)
        return scored

    def complete(
        self, episode: ScoredEpisode | dict, *, solver_usage: Usage | None = None
    ) -> None:
        scored = ScoredEpisode.model_validate(episode)
        path = self._event(scored.scenario_id, "grade")
        scored.check_identity(self.config, scored.scenario_id)
        if path.exists():
            existing = AttemptGrade.model_validate_json(path.read_bytes())
            if existing.episode != scored:
                raise ValueError(
                    f"Conflicting grades for scenario {scored.scenario_id!r}"
                )
        else:
            write_json(
                path,
                AttemptGrade(
                    completed_at=datetime.now(UTC),
                    episode=scored,
                    solver_usage=solver_usage,
                ),
            )

    def fail(
        self,
        error: str,
        scenario_id: str | None = None,
        *,
        query_error: VerifierQueryError | None = None,
    ) -> None:
        """Record a safe runner error category. Never persist credentials from exceptions."""
        failure = {"backend": self.config.backend, "error": error}
        if scenario_id is not None:
            path = self._event(scenario_id, "failure")
            # A runner may also report the worker exiting after a grading failure.
            if not path.exists():
                event = AttemptFailure(
                    failed_at=datetime.now(UTC),
                    error=error,
                    assertion_id=query_error.assertion_id if query_error else None,
                    observed_shape=query_error.observed_shape if query_error else None,
                )
                write_json(path, event)
        if not (self.directory / "failure.json").exists():
            write_json(self.directory / "failure.json", failure)

    def finish(self) -> SavedScores:
        if (self.directory / "failure.json").exists():
            raise ValueError(
                f"The evaluation recorded a runner failure in {self.directory}"
            )
        episodes = []
        usage = EvaluationUsage()
        for scenario_id in self.config.scenario_ids:
            path = self._event(scenario_id, "grade")
            if not path.is_file():
                raise ValueError(f"Missing runner grade for scenario {scenario_id!r}")
            grade = AttemptGrade.model_validate_json(path.read_bytes())
            episode = grade.episode
            episode.check_identity(self.config, scenario_id)
            private = read_private_grade(self.directory, self.config, episode)
            if private is None:
                raise ValueError(
                    f"Missing private diagnostics for scenario {scenario_id!r}"
                )
            episodes.append(episode)
            usage.record(grade.solver_usage, private)
        usage.save(self.directory / "usage.json")
        summary = SavedScores(
            backend=self.config.backend,
            harness=self.config.harness,
            model=self.config.model,
            bundle_revision=self.config.bundle_revision,
            directory=str(self.directory),
            episodes=episodes,
        )
        write_json(self.directory / "results.json", summary)
        return summary
