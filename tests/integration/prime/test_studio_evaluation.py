import asyncio
import json
import shutil
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest


@pytest.mark.provider
@pytest.mark.skipif(
    find_spec("agent_world_studio_taskset") is None,
    reason="Install the workspace taskset",
)
def test_vf_run_scores_the_solvers_session(
    relocated_bundle: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiohttp import web
    from scripted_model import scripted_model

    from agent_world_studio.runtime.bundle import load_bundle

    for key in ("GENERATION_API_KEY", "EVAL_API_KEY", "PRIME_API_KEY"):
        monkeypatch.delenv(key, raising=False)

    async def evaluate() -> None:
        bundle = load_bundle(relocated_bundle)
        scenario = bundle.scenario("dispatch_thread_reply_001-v001")
        actions = scenario.reference_solution.actions
        runner = web.AppRunner(scripted_model({scenario.task.instruction: actions}))
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            port = runner.addresses[0][1]
            executable = shutil.which("vf-run")
            assert executable is not None
            for model, count, score in [("scripted", 2, 1), ("no-op", 1, 0)]:
                process = await asyncio.create_subprocess_exec(
                    executable,
                    "agent-world-studio-taskset",
                    "--env.taskset.world_path",
                    str(relocated_bundle),
                    "--env.agent.harness.id",
                    "null",
                    "--env.agent.runtime.type",
                    "subprocess",
                    "--env.agent.max_turns",
                    "6",
                    "--env.timeout.episode",
                    "300",
                    "--select.include.ids",
                    json.dumps([scenario.scenario.id]),
                    "--client.type",
                    "eval",
                    "--client.api_key_var",
                    "EVAL_API_KEY",
                    "--client.base_url",
                    f"http://127.0.0.1:{port}/v1",
                    "-m",
                    model,
                    "-r",
                    str(count),
                    "-c",
                    str(count),
                    "-o",
                    str(tmp_path),
                    "--run.dir",
                    model,
                    cwd=tmp_path,
                )
                assert await process.wait() == 0
                rows = (tmp_path / model / "traces.jsonl").read_text().splitlines()
                assert len(rows) == count
                for row in rows:
                    episode = json.loads(row)
                    (trace,) = episode["traces"]
                    assert episode["ok"] and trace["ok"], (
                        episode["errors"],
                        trace["errors"],
                    )
                    assert trace["rewards"] == {"studio": {"score": score, "weight": 1}}
                    assert (
                        trace["task"]["data"]["bundle_revision"]
                        == bundle.manifest.bundle_revision
                    )
                    assert {t["name"]: t["parameters"] for t in trace["tools"]} == {
                        t.id: t.parameters
                        for t in bundle.world.catalog.tools
                        if t.id in scenario.task.allowed_tool_ids
                    }
                    messages = [node["message"] for node in trace["nodes"]]
                    assert [m["content"] for m in messages if m["role"] == "user"] == [
                        scenario.task.instruction
                    ]
                    calls = [
                        c["name"] for m in messages for c in m.get("tool_calls", [])
                    ]
                    assert calls == (
                        [action.tool_id for action in actions] if score else []
                    )
                    expected = next(
                        r
                        for r in scenario.validation_report.replays
                        if r.case == ("reference" if score else "no_op")
                    )
                    assert trace["info"]["studio"]["assertions"] == {
                        a.id: a.passed for a in expected.assertions
                    }
        finally:
            await runner.cleanup()

    asyncio.run(evaluate())


@pytest.mark.provider
def test_prime_releases_tools_and_state_after_a_failed_call_and_deadline(
    relocated_bundle: Path,
) -> None:
    import sqlite3
    from urllib.parse import urlsplit

    pytest.importorskip("agent_world_studio_taskset")
    from agent_world_studio_taskset.tools import serve_tools
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from agent_world_studio.app_providers.contracts import ProviderSessionClosed
    from agent_world_studio.runtime.bundle import load_bundle
    from agent_world_studio.runtime.episode import open_episode

    async def run() -> None:
        bundle = load_bundle(relocated_bundle)
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(None) as deadline:
                with open_episode(bundle, "dispatch_thread_reply_001-v001") as episode:
                    apps, db = episode.session._apps, episode.session._db
                    async with serve_tools(
                        episode.session, episode.scenario.task.instruction
                    ) as url:
                        address = urlsplit(url)
                        async with (
                            streamable_http_client(url) as streams,
                            ClientSession(*streams) as client,
                        ):
                            await client.initialize()
                            failure = await client.call_tool(
                                "company_email.get", {"message_id": "missing"}
                            )
                            assert failure.is_error
                        deadline.reschedule(asyncio.get_running_loop().time())
                        await asyncio.Event().wait()
        with pytest.raises(ConnectionRefusedError):
            await asyncio.open_connection(address.hostname, address.port)
        with pytest.raises(ProviderSessionClosed):
            apps.state()
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            db.execute("SELECT 1")

    asyncio.run(run())


@pytest.mark.provider
def test_bridge_retry_resets_scored_session_and_releases_listener(relocated_bundle):
    from urllib.parse import urlsplit

    from agent_world_studio_taskset.worker import EpisodeWorker
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from agent_world_studio.runtime.bundle import load_bundle

    bundle = load_bundle(relocated_bundle)
    scenario = bundle.scenario("dispatch_thread_reply_001-v001")

    async def check():
        worker = await EpisodeWorker.start(
            [
                sys.executable,
                "-I",
                "-m",
                "agent_world_studio.evaluation.worker",
                str(relocated_bundle),
                bundle.manifest.bundle_revision,
                scenario.task.scenario_id,
                "--mcp",
            ],
            timeout=300,
        )
        try:
            ready = await worker.receive()
            assert ready["prompt"] == scenario.task.instruction
            address = urlsplit(ready["url"])
            async with (
                streamable_http_client(ready["url"]) as streams,
                ClientSession(*streams) as client,
            ):
                await client.initialize()
                tools = await client.list_tools()
                assert {tool.name for tool in tools.tools} == set(
                    scenario.task.allowed_tool_ids
                )
                for action in scenario.reference_solution.actions:
                    assert not (
                        await client.call_tool(action.tool_id, action.arguments)
                    ).is_error
            assert (await worker.request("grade"))["score"] == 1
            assert await worker.request("reset") == {"reset": True}
            assert (await worker.request("grade"))["score"] == 0
        finally:
            await worker.close()
        assert worker.process.returncode == 0
        with pytest.raises(ConnectionRefusedError):
            await asyncio.open_connection(address.hostname, address.port)

    asyncio.run(check())


@pytest.mark.provider
def test_repeated_inspect_runs_send_one_request_per_turn(generated_bundle, tmp_path):
    pytest.importorskip("inspect_ai")
    pytest.importorskip("verifiers.v1")
    from aiohttp import web
    from scripted_model import scripted_model

    from agent_world_studio.evaluation.config import EvaluationConfig
    from agent_world_studio.evaluation.run import evaluate
    from agent_world_studio.runtime.bundle import load_bundle

    bundle = load_bundle(generated_bundle)
    key = "dispatch_note_001-v001"
    prompt = bundle.scenario(key).task.instruction
    turns = []

    @web.middleware
    async def count(request, handler):
        turns.append((await request.json())["messages"])
        return await handler(request)

    async def repeat():
        app = scripted_model({prompt: []})
        app.middlewares.append(count)
        server = web.AppRunner(app)
        await server.setup()
        try:
            await web.TCPSite(server, "127.0.0.1", 0).start()
            config = EvaluationConfig(
                backend="inspect-ai",
                model="no-op",
                bundle=generated_bundle,
                scenario_ids=[key],
                base_url=f"http://127.0.0.1:{server.addresses[0][1]}/v1",
                api_key_env="STUDIO_INSPECT_TEST_KEY",
                output_dir=tmp_path / "eval",
            )
            for attempt in (1, 2):
                result = await asyncio.to_thread(evaluate, config)
                assert result["episodes"][0]["score"] == 0
                assert len(turns) == attempt
            assert turns[0] == turns[1]
        finally:
            await server.cleanup()

    asyncio.run(repeat())
