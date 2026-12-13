"""Portable scores shared by all three evaluation backends and the dashboard."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from ..config import PositiveCount
from ..llm.usage import Usage
from ..models import ContractModel, NonBlankText, Sha256Digest, Slug
from .config import Backend, EvaluationConfig, Harnesses, ScenarioIds
from .environment import RunEnvironment


class SavedConfig(EvaluationConfig):
    kind: Literal["evaluation_run"] = "evaluation_run"
    resumed_from: Path | None = None
    run_id: UUID | None = None
    judge_prompt_revision: Sha256Digest | None = None
    scenario_ids: ScenarioIds
    # Existing artifacts may contain the fixed backend-to-harness mapping.
    harnesses: Harnesses | None = Field(default=None, exclude=True)
    # Earlier run configurations only recorded the revision in results.json.
    bundle_revision: Sha256Digest | None = None
    runtime_revision: Sha256Digest | None = None
    environment: RunEnvironment | None = None
    company: Slug | None = None
    started_at: datetime | None = None
    harness_name: NonBlankText | None = None
    # Native runners can disable these limits or use sub-second timeouts.
    max_turns: PositiveCount | None = 6
    timeout_seconds: (
        PositiveCount | Annotated[float, Field(strict=True, gt=0)] | None
    ) = 300
    assertion_ids: dict[Slug, list[str]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def read_archived_run(cls, data: object) -> object:
        # Archived runs can carry a retired local path. Never open it or accept it in workflow settings.
        if (
            isinstance(data, dict)
            and data.get("kind") == "evaluation_run"
            and "budget_file" in data
        ):
            return {key: value for key, value in data.items() if key != "budget_file"}
        return data

    @property
    def harness(self) -> str:
        return self.harness_name or super().harness


class ScoredEpisode(ContractModel):
    scenario_id: str
    bundle_revision: Sha256Digest
    score: Literal[0, 1]
    assertions: dict[str, StrictBool] = Field(min_length=1)
    runtime_version: str
    runtime_revision: Sha256Digest | None = None
    provider_versions: dict[str, str]

    @model_validator(mode="after")
    def check_score(self) -> Self:
        expected = int(all(self.assertions.values()))
        if self.score != expected:
            raise ValueError(
                f"Scenario {self.scenario_id!r} scored {self.score}, but its assertions require {expected}"
            )
        return self

    def check_identity(self, config: SavedConfig, scenario_id: str) -> None:
        if self.scenario_id != scenario_id:
            raise ValueError(
                f"Runner grade belongs to a different scenario than {scenario_id!r}"
            )
        if (
            config.bundle_revision is not None
            and self.bundle_revision != config.bundle_revision
        ):
            raise ValueError("Runner scored a different bundle revision")
        if self.runtime_revision != config.runtime_revision:
            raise ValueError("Runner scored with a different Studio runtime revision")
        if config.environment is not None and (
            self.runtime_version != config.environment.runtime_version
            or self.provider_versions != config.environment.provider_versions
        ):
            raise ValueError(
                "Runner scored with a different runtime or provider version"
            )
        if config.assertion_ids and self.assertions.keys() != set(
            config.assertion_ids.get(scenario_id, ())
        ):
            raise ValueError(
                f"Runner assertion IDs differ from scenario {scenario_id!r}"
            )


class SavedScores(ContractModel):
    backend: Backend
    harness: str
    model: str
    directory: str
    bundle_revision: Sha256Digest
    episodes: list[ScoredEpisode]


class AttemptStart(ContractModel):
    started_at: datetime
    attempt_id: UUID | None = None


class AttemptHeartbeat(ContractModel):
    updated_at: datetime


class AttemptGrade(ContractModel):
    completed_at: datetime
    episode: ScoredEpisode
    solver_usage: Usage | None = Field(default=None, exclude_if=lambda v: v is None)


class AttemptFailure(ContractModel):
    failed_at: datetime
    error: str
    assertion_id: Slug | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    observed_shape: NonBlankText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
