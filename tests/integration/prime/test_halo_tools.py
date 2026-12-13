"""Run the portable Halo CLI against an actual Studio worker and a local model."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from agent_world_studio import load_bundle
from agent_world_studio.evaluation.halo_native import HaloToolNames, record_event
from agent_world_studio.evaluation.recording import RunRecorder


@pytest.mark.halo
@pytest.mark.provider
def test_native_halo_registered_names_match_public_calls(generated_bundle, tmp_path):
    pytest.importorskip("verifiers.v1")
    from aiohttp import web
    from scripted_model import scripted_model

    project = (
        Path(__file__).resolve().parents[3] / "environments/agent_world_studio_halo"
    )
    if not (project / ".venv/bin/halo").is_file():
        pytest.skip("Sync the separate Halo uv project")
    bundle = load_bundle(generated_bundle)
    key = "dispatch_thread_reply_001-v001"
    item = bundle.scenario(key)
    actions = item.reference_solution.actions
    aliases = {
        canonical.replace(".", "__"): canonical
        for canonical in item.task.allowed_tool_ids
    }
    public = [
        a.model_copy(update={"tool_id": a.tool_id.replace(".", "__")}) for a in actions
    ]
    requests = []

    @web.middleware
    async def capture(request, handler):
        requests.append(await request.json())
        return await handler(request)

    async def run():
        app = scripted_model({item.task.instruction: public})
        app.middlewares.append(capture)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}/v1"
            proc = await asyncio.create_subprocess_exec(
                "uv",
                "run",
                "--no-sync",
                "--project",
                str(project),
                "halo",
                "run",
                "eval-env",
                "--root",
                str(project),
                "--dataset",
                str(generated_bundle),
                "--model",
                "scripted",
                "--base_url",
                endpoint,
                "--task",
                key,
                "--output-dir",
                str(tmp_path / "runs"),
                env=os.environ
                | {
                    "AGWS_STUDIO_PYTHON": sys.executable,
                    "HF_HOME": str(tmp_path / "hf"),
                    "EVAL_API_KEY": "fixture",
                },
                stdout=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            assert proc.returncode == 0
            return Path(stdout.decode().strip())
        finally:
            await runner.cleanup()

    directory = asyncio.run(run())
    recorder = RunRecorder.open(directory)
    names = HaloToolNames.model_validate_json(
        (directory / "private" / "halo_tools" / f"{key}.json").read_bytes()
    )
    assert names.portable_names
    assert names.run_id == recorder.config.run_id
    assert names.solver_to_canonical == aliases
    assert requests
    for request in requests:
        assert "solver_to_canonical" not in json.dumps(request)
        assert {t["function"]["name"] for t in request["tools"]} == aliases.keys()
    grade = json.loads((directory / "private" / f"{key}.json").read_bytes())
    assert str(names.attempt_id) == grade["attempt_id"]
    assert grade["result"]["score"] == 1
    assert [r["tool_id"] for r in grade["receipts"]] == [a.tool_id for a in actions]
    assert "solver_to_canonical" not in (directory / "results.json").read_text()
    assert (
        "solver_to_canonical"
        not in (directory / "halo" / key / "trajectory.jsonl").read_text()
    )
    metadata = recorder.config.environment.runner.model_dump()
    record_event(recorder, {"method": "runner", "metadata": metadata})
    with pytest.raises(ValueError, match="differs from the recorded run"):
        record_event(
            recorder,
            {
                "method": "runner",
                "metadata": metadata | {"python_version": "different"},
            },
        )
