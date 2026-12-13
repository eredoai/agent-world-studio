"""Read aggregate usage without opening runner logs or private diagnostics."""

from decimal import Decimal
from pathlib import Path
from uuid import UUID

from pydantic import Field

from ..llm.usage import Usage
from ..models import ContractModel, Slug
from .artifacts import output_folders
from .loaders import BundleError, read_model


class RecordedUsage(Usage):
    # A missing field on disk must not inherit the accumulator's zero.
    calls: int = Field(ge=0, strict=True)
    prompt_tokens: int | None = Field(default=None, ge=0, strict=True)
    completion_tokens: int | None = Field(default=None, ge=0, strict=True)
    cached_tokens: int | None = Field(default=None, ge=0, strict=True)
    cost_usd: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)


class TaskUsage(ContractModel):
    attempt_id: UUID
    solver: RecordedUsage | None
    judge: RecordedUsage | None
    total: RecordedUsage | None


class RunUsage(ContractModel):
    by_scenario: dict[Slug, TaskUsage]
    total: RecordedUsage | None
    cost_per_graded_attempt_usd: Decimal | None


class GenerationReport(ContractModel):
    total: RecordedUsage
    by_stage: dict[Slug, RecordedUsage] = Field(default_factory=dict)
    shared: RecordedUsage
    by_scenario: dict[Slug, RecordedUsage]
    accepted: int
    cost_per_accepted_scenario_usd: Decimal | None


def generation_reports(root: Path) -> dict[str, GenerationReport | None]:
    reports = {}
    for directory, files, _, _ in output_folders(root):
        for name in files:
            if not (
                name.endswith(".usage.json")
                or name == "usage.json"
                and directory.name == "generation"
            ):
                continue
            path = directory / name
            key = path.relative_to(root).as_posix()
            try:
                reports[key] = read_model(path, GenerationReport)
            except BundleError:
                reports[key] = None
    return dict(sorted(reports.items()))
