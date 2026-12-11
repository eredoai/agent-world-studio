import asyncio
import json
import sys
from pathlib import Path

import pytest


def test_evaluate_rejects_remote_http_with_a_key_before_starting_a_run(
    tmp_path, monkeypatch
):
    from agent_world_studio.evaluation.config import EvaluationConfig
    from agent_world_studio.evaluation.run import evaluate

    config = EvaluationConfig(
        backend="inspect-ai",
        base_url="http://model.example.test/v1",
        api_key_env="STUDIO_TEST_KEY",
        model="scripted",
        bundle=tmp_path / "bundle",
        output_dir=tmp_path / "runs",
    )
    monkeypatch.setenv(config.api_key_env, "test-key")
    with pytest.raises(ValueError, match="requires HTTPS"):
        evaluate(config)
    assert not config.output_dir.exists()


@pytest.mark.provider
def test_workflow_evaluation_selection_and_saved_config(relocated_bundle, tmp_path):
    from agent_world_studio.evaluation.config import EvaluationConfig
    from agent_world_studio.evaluation.run import evaluate

    config = tmp_path / "atlas.toml"
    bundles = tmp_path / "workspace/bundles"
    bundles.mkdir(parents=True)
    bundle_path = relocated_bundle.rename(bundles / "atlas")
    workflow = (
        'output_dir = "workspace"\n'
        '[evaluation]\nbackend = "inspect-ai"\nmodel = "scripted"\n'
        'base_url = "http://127.0.0.1:18731/v1"\n'
    )
    config.write_text(workflow)
    selected = EvaluationConfig.load(config, {})
    assert selected.scenario_ids is None
    assert selected.bundle == bundle_path
    assert selected.output_dir == tmp_path / "workspace/eval"
    for invalid in ([], ["reply", "reply"]):
        config.write_text(workflow + f"scenario_ids = {json.dumps(invalid)}\n")
        with pytest.raises(ValueError, match="scenario_ids"):
            EvaluationConfig.load(config, {})
    config.write_text(workflow + 'scenario_ids = ["missing"]\n')
    with pytest.raises(ValueError, match="Unknown scenario 'missing'"):
        evaluate(EvaluationConfig.load(config, {}))
    assert not selected.output_dir.exists()
    config.write_text(workflow + '[evaluation.harnesses]\ninspect-ai = "generate"\n')
    with pytest.raises(ValueError, match="harnesses"):
        EvaluationConfig.load(config, {})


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

    from agent_world_studio.artifacts import runtime_revision
    from agent_world_studio.runtime.bundle import load_bundle

    for key in ("GENERATION_API_KEY", "EVAL_API_KEY", "PRIME_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    bundle = load_bundle(relocated_bundle)
    scenario_id = "dispatch_thread_reply_001-v001"
    scenarios = [bundle.scenario(key) for key in bundle.manifest.scenario_ids]
    by_instruction = {item.task.instruction: item for item in scenarios}
    bodies = []
    auth_headers = []
    overlap = None
    waiting = set()

    @web.middleware
    async def capture(request, handler):
        body = await request.json()
        auth_headers.append(request.headers.get("Authorization"))
        bodies.append(body)
        if backend == "halo" and body["model"] == "no-op":
            instruction = next(
                m["content"] for m in body["messages"] if m["role"] == "user"
            )
            key = by_instruction[instruction].scenario.id
            (running,) = [
                run
                for run in (tmp_path / "workspace/eval").glob("halo-*")
                if not (run / "results.json").exists()
            ]
            progress = running / "progress"
            async with asyncio.timeout(5):
                while not (progress / f"{key}.start.json").exists():
                    await asyncio.sleep(0.02)
            previous = bundle.manifest.scenario_ids.index(key)
            if previous:
                earlier = bundle.manifest.scenario_ids[previous - 1]
                assert (progress / f"{earlier}.grade.json").is_file()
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
                for item in scenarios
            }
        )
        app.middlewares.append(capture)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            port = runner.addresses[0][1]
            config = tmp_path / "atlas.toml"
            config.write_text(
                'output_dir = "workspace"\n[evaluation]\nbackend = "verifiers-v1"\n'
                f'model = "scripted"\nbase_url = "http://127.0.0.1:{port}/v1"\n'
                f"halo_executable = {json.dumps(str(halo))}\n"
            )
            for model, case in [("scripted", "reference"), ("no-op", "no_op")]:
                if model == "scripted":
                    expected_key = "pilot-test-key"
                    monkeypatch.setenv("EVAL_API_KEY", expected_key)
                else:
                    expected_key = "EMPTY"
                    monkeypatch.delenv("EVAL_API_KEY", raising=False)
                bodies.clear()
                auth_headers.clear()
                selected = (
                    [scenario_id]
                    if model == "scripted"
                    else bundle.manifest.scenario_ids
                )
                proc = await asyncio.create_subprocess_exec(
                    str(Path(sys.executable).with_name("agws")),
                    "evaluate",
                    "--config",
                    str(config),
                    "--bundle",
                    str(relocated_bundle),
                    "--backend",
                    backend,
                    "--model",
                    model,
                    *(["--scenario-id", scenario_id] if model == "scripted" else []),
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
                saved = json.loads((directory / "config.json").read_bytes())
                assert saved["scenario_ids"] == selected
                assert saved["bundle_revision"] == summary["bundle_revision"]
                assert saved["runtime_revision"] == runtime_revision()
                assert [
                    episode["scenario_id"] for episode in summary["episodes"]
                ] == selected
                for episode in summary["episodes"]:
                    item = bundle.scenario(episode["scenario_id"])
                    expected = next(
                        r for r in item.validation_report.replays if r.case == case
                    )
                    assert episode["score"] == expected.score
                    assert episode["runtime_revision"] == saved["runtime_revision"]
                    assert episode["assertions"] == {
                        a.id: a.passed for a in expected.assertions
                    }
                assert bodies
                assert set(auth_headers) == {f"Bearer {expected_key}"}
                for body in bodies:
                    (instruction,) = [
                        m["content"] for m in body["messages"] if m["role"] == "user"
                    ]
                    task = by_instruction[instruction].task
                    assert task.scenario_id in selected
                    assert {
                        t["function"]["name"]: t["function"]["parameters"]
                        for t in body["tools"]
                    } == {
                        t.id: t.parameters
                        for t in bundle.world.catalog.tools
                        if t.id in task.allowed_tool_ids
                    }
            assert len(list((tmp_path / "workspace/eval").glob("*/results.json"))) == 2
            # The endpoint rejects this model with HTTP 400. An unhealthy runner
            # must not publish an ordinary zero-scored episode.
            proc = await asyncio.create_subprocess_exec(
                str(Path(sys.executable).with_name("agws")),
                "evaluate",
                "--config",
                str(config),
                "--bundle",
                str(relocated_bundle),
                "--backend",
                backend,
                "--model",
                "unknown",
                "--scenario-id",
                scenario_id,
                cwd=tmp_path,
                stdout=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            assert proc.returncode != 0 and stdout == b""
            (failure,) = (tmp_path / "workspace/eval").glob("*/failure.json")
            report = json.loads(failure.read_bytes())
            if backend == "inspect-ai":
                assert report == {"backend": backend, "error": "ValueError"}
            else:
                assert report["backend"] == backend
            assert not (failure.parent / "results.json").exists()
            if backend in {"inspect-ai", "halo"}:
                overlap = asyncio.Event()
                config.write_text(config.read_text() + "max_concurrency = 2\n")
                proc = await asyncio.create_subprocess_exec(
                    str(Path(sys.executable).with_name("agws")),
                    "evaluate",
                    "--config",
                    str(config),
                    "--bundle",
                    str(relocated_bundle),
                    "--backend",
                    backend,
                    "--scenario-id",
                    scenario_id,
                    "--scenario-id",
                    second.scenario.id,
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
