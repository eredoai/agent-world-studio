"""Compare an interrupted and resumed scripted workload with a clean run."""

import argparse
import asyncio
import json
import os
import resource
import sys
from pathlib import Path
from time import perf_counter

from measure_100 import KEY_ENV, RecordedSales, audit, measure, run_inspect

from agent_world_studio import generate_scenarios, load_bundle
from agent_world_studio.artifacts import runtime_revision, write_json
from agent_world_studio.evaluation.recording import RunRecorder
from agent_world_studio.verification.review_metrics import AttemptReviews


class Interrupted(Exception):
    pass


class InterruptedSales(RecordedSales):
    def __init__(self, stop_after: int):
        super().__init__(False)
        self.stop_after = stop_after

    async def generate(self, *, response_model, **kwargs):
        if (
            response_model.__name__ == "GeneralPopulation"
            and self.calls["GeneralCase"] == self.stop_after
        ):
            raise Interrupted
        return await super().generate(response_model=response_model, **kwargs)


async def resume_generation(root: Path, count: int, stop_after: int) -> Path:
    run = root / "run"
    checkpoints = root / "checkpoints"
    inputs = dict(
        config=root / "workflow.toml",
        world_path=run / "world",
        plans_path=run / "task_plans",
        checkpoint_dir=checkpoints,
    )
    partial = root / "partial"
    try:
        await generate_scenarios(
            **inputs, output_dir=partial, generator=InterruptedSales(stop_after)
        )
    except Interrupted:
        assert not (partial / "manifest.json").exists()
        assert len(list((checkpoints / "private").glob("*.json"))) == stop_after
    else:
        raise AssertionError("Expected interrupted generation")

    generator = RecordedSales(False)
    path = await generate_scenarios(
        **inputs, output_dir=root / "resumed/bundles/default", generator=generator
    )
    assert (
        generator.calls["GeneralPopulation"]
        == generator.calls["GeneralCase"]
        == count - stop_after
    )
    return path


def check(root: Path, count: int) -> dict:
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    started = perf_counter()
    clean = measure(root, retry=False, count=count)
    write_json(root / "clean.json", clean)
    stop_after = count * 2 // 5
    path = asyncio.run(resume_generation(root, count, stop_after))
    bundle = load_bundle(path)
    cases = {key: bundle.scenario(key) for key in bundle.manifest.scenario_ids}
    assert len(cases) == bundle.report.accepted == count
    metrics = asyncio.run(run_inspect(path, cases, False, restart=True))
    run = RunRecorder.open(Path(metrics.pop("directory")))
    inventory = audit(run, cases, metrics)
    assert inventory == clean["inventory_sha256"]
    assert metrics["judge_retries"] == 1
    lost = metrics["interrupted_solver_calls"]
    assert lost[f"summarize_001-v{count // 10 + 1:03}"] == 2
    assert metrics["requests"]["solver"] == clean["evaluation"]["requests"][
        "solver"
    ] + sum(lost.values())

    reviews = AttemptReviews(run.directory, bundle_path=path)
    packets = root / "private/packets"
    packets.mkdir(mode=0o700)
    for packet in reviews.packets():
        key = packet.identity.scenario_id
        if int(key.rsplit("-v", 1)[1]) <= 5:
            write_json(packets / f"{key}.json", packet)
    assert len(list(packets.glob("*.json"))) == 10
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(
        inventory_sha256=inventory,
        runtime_revision=runtime_revision(),
        accepted=bundle.report.accepted,
        candidates_reused=stop_after,
        elapsed_seconds=round(perf_counter() - started, 3),
        peak_rss_bytes=peak if sys.platform == "darwin" else peak * 1024,
        paid_requests=0,
        evaluation=metrics,
        run=str(run.directory),
        bundle=str(path),
        human_review=reviews.report([]).model_dump(mode="json"),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New private directory for both runs")
    parser.add_argument("--cases", type=int, choices=(100, 1000), default=100)
    args = parser.parse_args()
    os.environ.pop(KEY_ENV, None)
    os.environ["NO_PROXY"] = "127.0.0.1"
    report = check(args.output.resolve(), args.cases)
    write_json(args.output / "restart.json", report)
    print(json.dumps(report, indent=2))
