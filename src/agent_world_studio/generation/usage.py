"""Collect generation costs separately from the immutable output artifacts."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from ..artifacts import write_json
from ..llm.client import OpenAICompatibleGenerator, StructuredGenerator
from ..llm.usage import Usage
from .progress import StageSummary


@dataclass
class GenerationUsage:
    path: Path
    stages: dict[str, Usage] = field(default_factory=dict)
    shared: Usage = field(default_factory=Usage)
    scenarios: dict[str, Usage] = field(default_factory=dict)
    accepted: int = 0

    def record(self, stage: str, usage: object) -> None:
        self.stages[stage].record(usage)
        key = _scenario.get()
        target = self.shared if key is None else self.scenarios[key]
        target.record(usage)

    def save(self) -> None:
        total = self.shared.model_copy()
        for usage in self.scenarios.values():
            total.add(usage)
        if total.calls:
            write_json(
                self.path,
                {
                    "total": total.model_dump(mode="json"),
                    "by_stage": {
                        k: v.model_dump(mode="json") for k, v in self.stages.items()
                    },
                    "shared": self.shared.model_dump(mode="json"),
                    "by_scenario": {
                        k: v.model_dump(mode="json")
                        for k, v in sorted(self.scenarios.items())
                    },
                    "accepted": self.accepted,
                    "cost_per_accepted_scenario_usd": total.average_cost(self.accepted),
                },
            )


_scenario: ContextVar[str | None] = ContextVar("generation_scenario", default=None)
_run: ContextVar[GenerationUsage | None] = ContextVar("generation_usage", default=None)


@contextmanager
def generation_report(path: Path) -> Iterator[GenerationUsage]:
    # A full generation shares one report across all three standalone stages.
    if existing := _run.get():
        try:
            yield existing
        finally:
            existing.save()
        return
    report = GenerationUsage(path)
    token = _run.set(report)
    try:
        yield report
    finally:
        _run.reset(token)
        report.save()


@asynccontextmanager
async def generation_client(
    generator: StructuredGenerator | None,
    output: Path,
    stage: str,
    summary: StageSummary,
) -> AsyncIterator[StructuredGenerator]:
    if generator is not None:
        yield generator
        return
    with generation_report(output.with_name(output.name + ".usage.json")) as report:
        summary.usage = Usage()
        report.stages[stage] = summary.usage

        async with httpx.AsyncClient() as client:
            yield OpenAICompatibleGenerator(
                client, record_usage=lambda usage: report.record(stage, usage)
            )


@contextmanager
def scenario_usage(key: str) -> Iterator[GenerationUsage | None]:
    report = _run.get()
    if report is None:
        yield None
        return
    report.scenarios[key] = Usage()
    token = _scenario.set(key)
    try:
        yield report
    finally:
        _scenario.reset(token)
