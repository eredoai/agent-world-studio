"""Check full and selected loading and repeat two scripted solvers on a fixed sample."""

import argparse
import asyncio
import json
import os
import resource
import sys
from collections import Counter
from pathlib import Path
from time import perf_counter

from aiohttp import web

from measure_100 import (
    KEY_ENV,
    build_workload,
    grade_summary,
    scripted_model,
    size,
    timing,
)
from calibrate_difficulty import Holdout, calibration_report
from agent_world_studio import load_bundle
from agent_world_studio.artifacts import runtime_revision, write_json
from agent_world_studio.evaluation.config import EvaluationConfig
from agent_world_studio.evaluation.run import evaluate
from agent_world_studio.runtime.episode import open_episode
from agent_world_studio.verification.queries import attempt_database, run_query


def build(root: Path) -> Path:
    path, client, elapsed = build_workload(root, 3000, False)
    write_json(
        root / "generation.json",
        {
            "runtime_revision": runtime_revision(),
            **timing(elapsed, client.seconds),
            "calls": client.calls,
            "prompt_bytes": client.prompt_bytes,
            "response_bytes": client.response_bytes,
            "bundle_bytes": size(path),
            "paid_requests": 0,
        },
    )
    return path


def select(path: Path, root: Path) -> tuple[dict, Holdout, dict]:
    start = perf_counter()
    bundle = load_bundle(path)
    full = perf_counter() - start
    manifest = bundle.manifest
    assert len(manifest.scenario_ids) == bundle.report.accepted == 3000
    ids = [
        key for key in manifest.scenario_ids if int(key.rsplit("-v", 1)[1]) % 30 == 1
    ]
    assert len(ids) == 100
    sample = Holdout(
        company=bundle.world.company.company_id,
        bundle_revision=manifest.bundle_revision,
        scenario_ids=ids,
        minimum_cases=50,
    )
    write_json(root / "selection.json", sample)
    start = perf_counter()
    selected = load_bundle(
        path, scenario_ids=ids, expected_revision=sample.bundle_revision
    )
    subset = perf_counter() - start
    assert selected.manifest == manifest
    cases = {key: selected.scenario(key) for key in ids}
    assert all(item == bundle.scenario(key) for key, item in cases.items())
    for key, item in cases.items():
        # A point lookup must still leave every background and target row in scope.
        with (
            open_episode(selected, key) as episode,
            attempt_database(episode.initial, episode.initial, []) as db,
        ):
            rows = run_query(
                db,
                "SELECT count(*) AS n FROM before_rows",
                answer="",
                clock=item.scenario.clock,
            )
            assert rows == [{"n": sum(map(len, item.domain_rows.values()))}]
    return (
        cases,
        sample,
        {"full_seconds": round(full, 3), "selected_seconds": round(subset, 3)},
    )


async def compare(path: Path, root: Path, cases: dict, sample: Holdout) -> list[dict]:
    app = scripted_model(
        {c.task.instruction: c.reference_solution.actions for c in cases.values()},
        {
            c.task.instruction: c.reference_solution.final_answer or "Done"
            for c in cases.values()
        },
    )
    requests = Counter()
    turns = Counter()

    @web.middleware
    async def count(request, handler):
        body = await request.json()
        requests[body["model"]] += 1
        if body["model"] != "sales-fixture":
            messages = body["messages"]
            prompt = next(m["content"] for m in messages if m["role"] == "user")
            turns[(prompt, len(messages))] += 1
        return await handler(request)

    async def judge(request):
        messages = (await request.json())["messages"]
        verdict = grade_summary(json.loads(messages[1]["content"]))
        return web.json_response(
            {"choices": [{"message": {"content": json.dumps(verdict)}}]}
        )

    app.middlewares.append(count)
    app.router.add_post("/judge/chat/completions", judge)
    runner = web.AppRunner(app)
    await runner.setup()
    metrics = []
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        for model in ("scripted", "no-op") * 2:
            requests.clear()
            turns.clear()
            config = EvaluationConfig(
                backend="inspect-ai",
                bundle=path,
                model=model,
                base_url=f"{url}/v1",
                output_dir=root / "eval",
                scenario_ids=sample.scenario_ids,
                api_key_env=KEY_ENV,
                max_concurrency=2,
                judge=dict(
                    model="sales-fixture",
                    base_url=f"{url}/judge",
                    api_key_env=KEY_ENV,
                    temperature=0,
                ),
            )
            started = perf_counter()
            summary = await asyncio.to_thread(evaluate, config)
            seconds = perf_counter() - started
            assert [
                e["scenario_id"] for e in summary["episodes"]
            ] == sample.scenario_ids
            for episode in summary["episodes"]:
                case = cases[episode["scenario_id"]]
                control = "reference" if model == "scripted" else "no_op"
                expected = next(
                    r for r in case.validation_report.replays if r.case == control
                )
                assert episode["assertions"] == {
                    a.id: a.passed for a in expected.assertions
                }
                assert episode["score"] == expected.score
            assert requests == {
                model: 300 if model == "scripted" else 100,
                "sales-fixture": 50,
            }, (requests, turns.most_common(3))
            assert all(n == 1 for n in turns.values())
            metrics.append(
                dict(
                    model=model,
                    seconds=round(seconds, 3),
                    attempts_per_second=round(len(cases) / seconds, 2),
                    calls=dict(requests),
                    directory=summary["directory"],
                    private_bytes=size(Path(summary["directory"]) / "private"),
                )
            )
    finally:
        await runner.cleanup()
    return metrics


def check(root: Path, bundle: Path | None) -> None:
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    path = bundle or build(root)
    cases, sample, loading = select(path, root)
    metrics = asyncio.run(compare(path, root, cases, sample))
    rates = calibration_report(path, sample, [Path(m["directory"]) for m in metrics])
    assert len(rates["groups"]) == 2
    assert len({g["comparison_settings_sha256"] for g in rates["groups"]}) == 1
    for group in rates["groups"]:
        assert len(group["runs"]) == 2
        targets = group["by_feature"]["target"]
        assert sum(t["graded"] for t in targets.values()) == 200
        assert all(
            t["success_rate"] == int(group["solver"] == "scripted")
            for t in targets.values()
        )
    write_json(root / "scripted_rates.json", rates)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    report = dict(
        runtime_revision=runtime_revision(),
        bundle_revision=sample.bundle_revision,
        loading=loading,
        attempts=400,
        runs=metrics,
        paid_requests=0,
        peak_rss_bytes=peak if sys.platform == "darwin" else peak * 1024,
    )
    write_json(root / "scale.json", report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="New private directory for reports and attempts"
    )
    parser.add_argument(
        "--bundle", type=Path, help="Reuse a generated 3,000-case Sales fixture"
    )
    args = parser.parse_args()
    os.environ.pop(KEY_ENV, None)
    os.environ["NO_PROXY"] = "127.0.0.1"
    check(args.output.resolve(), args.bundle)
