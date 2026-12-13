"""Measure offline generation and scripted evaluation separately on recorded responses."""

import json
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from enterprise_sales import FIXTURES, SalesGenerator, grade_summary

from agent_world_studio import generate, load_bundle
from agent_world_studio.runtime.episode import open_episode
from agent_world_studio.verification.judge import RubricDecision, RubricInput
from agent_world_studio.verification.trajectory import resolve_arguments


class RecordedGenerator(SalesGenerator):
    def __init__(self) -> None:
        super().__init__()
        self.calls = Counter()
        self.prompt_bytes = 0

    async def generate(self, *, response_model, **kwargs):
        self.calls[response_model.__name__] += 1
        self.prompt_bytes += sum(
            len(kwargs[key].encode()) for key in ("system_prompt", "user_prompt")
        )
        return await super().generate(response_model=response_model, **kwargs)


def measure(config: Path, output_dir: Path) -> dict:
    generator = RecordedGenerator()
    started = perf_counter()
    path = generate(config=config, output_dir=output_dir, generator=generator)
    elapsed = perf_counter() - started
    bundle = load_bundle(path)
    ids = bundle.manifest.scenario_ids
    generation = {
        "seconds": elapsed,
        "accepted": bundle.report.accepted,
        "rejected": bundle.report.rejected,
        "requests": generator.calls,
        "prompt_bytes": generator.prompt_bytes,
        "controls": sum(len(bundle.scenario(k).validation_report.replays) for k in ids),
        "bundle_bytes": sum(p.stat().st_size for p in path.rglob("*") if p.is_file()),
    }

    decisions = 0

    def judge(item: RubricInput) -> RubricDecision:
        nonlocal decisions
        decisions += 1
        return RubricDecision.model_validate(grade_summary(item.model_dump()))

    calls = 0
    started = perf_counter()
    for key in ids:
        with open_episode(bundle, key) as episode:
            solution = episode.scenario.reference_solution
            results = []
            for action in solution.actions:
                arguments = resolve_arguments(action.arguments, results)
                result = episode.session.execute(action.tool_id, arguments)
                assert result.success, result
                results.append(result.payload)
                calls += 1
            grade = episode.grade(solution.final_answer, judge=judge)
            assert grade.score == 1, grade
    return {
        "generation": generation,
        "evaluation": {
            "seconds": perf_counter() - started,
            "attempts": len(ids),
            "tool_calls": calls,
            "semantic_decisions": decisions,
        },
    }


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        samples = {
            name: measure(FIXTURES / f"{name}.toml", Path(directory) / name)
            for name in ("workflow", "general")
        }
        print(json.dumps(samples, indent=2))
