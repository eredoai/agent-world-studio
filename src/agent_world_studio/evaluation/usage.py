"""Summarize completed attempts, including grades restored from checkpoints."""

from dataclasses import dataclass, field
from pathlib import Path

from ..artifacts import write_json
from ..llm.usage import Usage
from ..models import JsonObject
from .evidence import PrivateGrade


@dataclass
class EvaluationUsage:
    attempts: dict[str, JsonObject] = field(default_factory=dict)
    total: Usage | None = field(default_factory=Usage)

    def record(self, solver: Usage | None, grade: PrivateGrade) -> None:
        judge = grade.judge_usage
        combined = None
        if solver is None or (grade.judge is not None and judge is None):
            # Missing solver data must never turn judge-only spend into an attempt cost.
            self.total = None
        else:
            combined = solver.model_copy()
            if judge is not None:
                combined.add(judge)
            if self.total is not None:
                self.total.add(combined)
        if solver is not None or judge is not None:
            self.attempts[grade.scenario_id] = {
                "attempt_id": str(grade.attempt_id),
                "solver": solver.model_dump(mode="json") if solver else None,
                "judge": judge.model_dump(mode="json") if judge else None,
                "total": combined.model_dump(mode="json") if combined else None,
            }

    def save(self, path: Path) -> None:
        if self.attempts:
            write_json(
                path,
                {
                    "by_scenario": self.attempts,
                    "total": self.total.model_dump(mode="json") if self.total else None,
                    "cost_per_graded_attempt_usd": self.total.average_cost(
                        len(self.attempts)
                    )
                    if self.total
                    else None,
                },
            )
