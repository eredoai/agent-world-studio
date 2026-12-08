"""Portable scores shared by all three evaluation backends and the dashboard."""

from typing import Literal

from pydantic import Field

from ..models import ContractModel, Sha256Digest
from .config import Backend, EvaluationConfig, Harnesses, ScenarioIds


class SavedConfig(EvaluationConfig):
    kind: Literal["evaluation_run"] = "evaluation_run"
    scenario_ids: ScenarioIds
    # Existing artifacts may contain the fixed backend-to-harness mapping.
    harnesses: Harnesses | None = Field(default=None, exclude=True)
    # Earlier run configurations only recorded the revision in results.json.
    bundle_revision: Sha256Digest | None = None


class ScoredEpisode(ContractModel):
    scenario_id: str
    bundle_revision: Sha256Digest
    score: Literal[0, 1]
    assertions: dict[str, bool]
    runtime_version: str
    provider_versions: dict[str, str]


class SavedScores(ContractModel):
    backend: Backend
    harness: str
    model: str
    directory: str
    bundle_revision: Sha256Digest
    episodes: list[ScoredEpisode]
