"""Publish evaluation progress and portable scores from independent runner processes."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkdtemp
from typing import TypedDict

from ..artifacts import runtime_revision, write_json
from ..runtime.bundle import EvaluationBundle
from .config import EvaluationConfig
from .results import (
    AttemptFailure,
    AttemptGrade,
    AttemptStart,
    SavedConfig,
    SavedScores,
    ScoredEpisode,
)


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
    ) -> "RunRecorder":
        manifest = bundle.manifest
        ids = config.scenario_ids or manifest.scenario_ids
        output = config.output_dir.resolve()
        if output.is_relative_to(config.bundle.resolve()):
            raise ValueError("Evaluation output must be outside the published bundle")
        settings = config.model_dump() | (limits or {})
        saved = SavedConfig.model_validate(
            settings
            | {
                "bundle": config.bundle.resolve(),
                "bundle_revision": manifest.bundle_revision,
                "runtime_revision": runtime_revision(),
                "scenario_ids": ids,
                "assertion_ids": {
                    key: bundle.scenario(key).verifier.assertion_ids for key in ids
                },
                "company": company or bundle.world.company.company_id,
                "harness_name": harness,
                "started_at": datetime.now(UTC),
                "output_dir": output,
            }
        )
        output.mkdir(parents=True, exist_ok=True)
        directory = Path(mkdtemp(prefix=f"{config.backend}-", dir=output))
        (directory / "progress").mkdir()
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
            write_json(path, AttemptStart(started_at=datetime.now(UTC)))

    def complete(self, episode: ScoredEpisode | dict) -> None:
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
                path, AttemptGrade(completed_at=datetime.now(UTC), episode=scored)
            )

    def fail(self, error: str, scenario_id: str | None = None) -> None:
        """Record a safe runner error category. Never persist credentials from exceptions."""
        failure = {"backend": self.config.backend, "error": error}
        if scenario_id is not None:
            write_json(
                self._event(scenario_id, "failure"),
                AttemptFailure(failed_at=datetime.now(UTC), error=error),
            )
        if not (self.directory / "failure.json").exists():
            write_json(self.directory / "failure.json", failure)

    def finish(self) -> SavedScores:
        if (self.directory / "failure.json").exists():
            raise ValueError(
                f"The evaluation recorded a runner failure in {self.directory}"
            )
        episodes = []
        for scenario_id in self.config.scenario_ids:
            path = self._event(scenario_id, "grade")
            if not path.is_file():
                raise ValueError(f"Missing runner grade for scenario {scenario_id!r}")
            episode = AttemptGrade.model_validate_json(path.read_bytes()).episode
            episode.check_identity(self.config, scenario_id)
            episodes.append(episode)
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
