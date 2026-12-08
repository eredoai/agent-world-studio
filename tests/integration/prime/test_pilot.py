import asyncio
import json
import sys
from pathlib import Path

import pytest


@pytest.mark.provider
@pytest.mark.parametrize(
    "backend,harness",
    [
        ("verifiers-v1", "null"),
        ("inspect-ai", "generate"),
        pytest.param("halo", "native-tool-use", marks=pytest.mark.halo),
    ],
)
def test_pilot_native_scores_and_tool_schemas(
    relocated_bundle: Path,
    tmp_path: Path,
    backend: str,
    harness: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip(
        "verifiers.v1"
    )  # The model fixture supports Prime's streaming dialect.
    root = Path(__file__).resolve().parents[3]
    halo = root / "environments/agent_world_studio_halo/.venv/bin/agws-halo"
    if backend == "inspect-ai":
        pytest.importorskip("inspect_ai")
    if backend == "halo" and not halo.exists():
        pytest.skip("Sync the separate Halo uv project")

    from aiohttp import web
    from scripted_model import scripted_model

    from agent_world_studio.runtime.bundle import load_bundle

    for key in ("GENERATION_API_KEY", "EVAL_API_KEY", "PRIME_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    bundle = load_bundle(relocated_bundle)
    scenario_id = "dispatch_thread_reply_001-v001"
    scenario = bundle.scenario(scenario_id)
    expected_tools = {
        t.id: t.parameters
        for t in bundle.world.catalog.tools
        if t.id in scenario.task.allowed_tool_ids
    }
    bodies = []
    overlap = None
    waiting = set()

    @web.middleware
    async def capture(request, handler):
        body = await request.json()
        bodies.append(body)
        if overlap is not None:
            waiting.add(
                next(m["content"] for m in body["messages"] if m["role"] == "user")
            )
            if len(waiting) == 2:
                overlap.set()
            await asyncio.wait_for(overlap.wait(), 10)
        return await handler(request)

    async def evaluate() -> None:
        nonlocal overlap
        second = bundle.scenario("dispatch_thread_reply_001-v002")
        app = scripted_model(
            {
                item.task.instruction: item.reference_solution.actions
                for item in (scenario, second)
            }
        )
        app.middlewares.append(capture)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            port = runner.addresses[0][1]
            config = tmp_path / "pilot.toml"
            config.write_text(
                f'backend = "verifiers-v1"\nbundle = "relocated"\nscenario_ids = ["{scenario_id}"]\n'
                f'model = "scripted"\nbase_url = "http://127.0.0.1:{port}/v1"\noutput_dir = "runs"\n'
                f"halo_executable = {json.dumps(str(halo))}\n"
            )
            for model, case in [("scripted", "reference"), ("no-op", "no_op")]:
                bodies.clear()
                proc = await asyncio.create_subprocess_exec(
                    str(Path(sys.executable).with_name("agws")),
                    "evaluate",
                    "--config",
                    str(config),
                    "--backend",
                    backend,
                    "--model",
                    model,
                    cwd=tmp_path,
                    stdout=asyncio.subprocess.PIPE,
                )
                stdout, _ = await proc.communicate()
                assert proc.returncode == 0
                summary = json.loads(stdout)
                directory = Path(summary["directory"])
                assert json.loads((directory / "results.json").read_bytes()) == summary
                assert (summary["backend"], summary["harness"]) == (backend, harness)
                assert summary["bundle_revision"] == bundle.manifest.bundle_revision
                (episode,) = summary["episodes"]
                expected = next(
                    r for r in scenario.validation_report.replays if r.case == case
                )
                assert episode["scenario_id"] == scenario_id
                assert episode["score"] == expected.score
                assert episode["assertions"] == {
                    a.id: a.passed for a in expected.assertions
                }
                assert bodies
                for body in bodies:
                    assert [
                        m["content"] for m in body["messages"] if m["role"] == "user"
                    ] == [scenario.task.instruction]
                    assert {
                        t["function"]["name"]: t["function"]["parameters"]
                        for t in body["tools"]
                    } == expected_tools
            assert len(list((tmp_path / "runs").glob("*/results.json"))) == 2
            # The endpoint rejects this model with HTTP 400. An unhealthy runner
            # must not publish an ordinary zero-scored episode.
            proc = await asyncio.create_subprocess_exec(
                str(Path(sys.executable).with_name("agws")),
                "evaluate",
                "--config",
                str(config),
                "--backend",
                backend,
                "--model",
                "unknown",
                cwd=tmp_path,
                stdout=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            assert proc.returncode != 0 and stdout == b""
            (failure,) = (tmp_path / "runs").glob("*/failure.json")
            assert json.loads(failure.read_bytes())["backend"] == backend
            assert not (failure.parent / "results.json").exists()
            if backend in {"inspect-ai", "halo"}:
                overlap = asyncio.Event()
                config.write_text(
                    config.read_text().replace(
                        json.dumps([scenario_id]),
                        json.dumps([scenario_id, second.scenario.id]),
                    )
                    + "max_concurrency = 2\n"
                )
                proc = await asyncio.create_subprocess_exec(
                    str(Path(sys.executable).with_name("agws")),
                    "evaluate",
                    "--config",
                    str(config),
                    "--backend",
                    backend,
                    cwd=tmp_path,
                    stdout=asyncio.subprocess.PIPE,
                )
                stdout, _ = await proc.communicate()
                assert proc.returncode == 0 and overlap.is_set()
                episodes = json.loads(stdout)["episodes"]
                assert [(e["scenario_id"], e["score"]) for e in episodes] == [
                    (scenario_id, 1),
                    (second.scenario.id, 1),
                ]
        finally:
            await runner.cleanup()

    asyncio.run(evaluate())
