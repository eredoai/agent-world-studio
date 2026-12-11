"""Verify direct vf-run and inspect eval against one published task and a loopback model."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration" / "prime"))
from scripted_model import scripted_model

from agent_world_studio.artifacts import digest_json
from agent_world_studio.publication.catalog import Catalog
from agent_world_studio.runtime.bundle import load_bundle


async def check(root: Path, company_id: str, scenario_id: str) -> None:
    company = Catalog.load(root).select(company_id)
    bundle = load_bundle(
        company.bundle(root), expected_revision=company.bundle_revision
    )
    case = bundle.scenario(scenario_id)
    app = scripted_model(
        {case.task.instruction: case.reference_solution.actions},
        {case.task.instruction: case.reference_solution.final_answer or "Done"},
    )
    reference = next(
        replay
        for replay in case.validation_report.replays
        if replay.case == "reference"
    )
    expected_input = next(
        (item.observed for item in reference.assertions if item.id == "answer_rubric"),
        None,
    )
    judge_inputs = []

    @web.middleware
    async def judge(request: web.Request, handler):
        body = await request.json()
        if body.get("response_format") != {"type": "json_object"}:
            return await handler(request)
        item = json.loads(body["messages"][1]["content"])
        judge_inputs.append(item)
        verdict = {
            "passed": digest_json(item) == expected_input,
            "reason": "Compared the submitted text and starting facts to the reference replay.",
        }
        return web.json_response(
            {"choices": [{"message": {"content": json.dumps(verdict)}}]}
        )

    app.middlewares.append(judge)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}/v1"
        with TemporaryDirectory() as native_logs:
            commands = {
                "inspect-ai": [
                    "inspect",
                    "eval",
                    "inspect_tasks.py@studio",
                    "-T",
                    f"company={company.id}",
                    "--sample-id",
                    scenario_id,
                    "--model",
                    "openai-api/studio/scripted",
                    "--model-base-url",
                    endpoint,
                    "-M",
                    "responses_api=false",
                    "-M",
                    "strict_tools=false",
                    "--epochs",
                    "2",
                    "--max-samples",
                    "2",
                    "--log-dir",
                    native_logs,
                ],
                "verifiers-v1": [
                    "vf-run",
                    "agent-world-studio-taskset",
                    "--env.taskset.world_path",
                    str(company.bundle(root)),
                    "--select.include.ids",
                    json.dumps([scenario_id]),
                    "--env.agent.harness.id",
                    "null",
                    "--env.agent.runtime.type",
                    "subprocess",
                    "--env.agent.max_turns",
                    "6",
                    "--env.timeout.episode",
                    "300",
                    "--client.type",
                    "eval",
                    "--client.api_key_var",
                    "EVAL_API_KEY",
                    "--client.base_url",
                    endpoint,
                    "-r",
                    "2",
                    "-c",
                    "2",
                    "-m",
                    "scripted",
                    "-o",
                    native_logs,
                ],
            }
            for backend, command in commands.items():
                judge_inputs.clear()
                existing = set((root / "results").glob(f"{backend}-*"))
                process = await asyncio.create_subprocess_exec(
                    "uv",
                    "run",
                    "--no-sync",
                    *command,
                    cwd=root,
                    env=os.environ
                    | {"STUDIO_API_KEY": "EMPTY", "EVAL_API_KEY": "EMPTY"},
                )
                assert await process.wait() == 0, command
                candidates = set((root / "results").glob(f"{backend}-*")) - existing
                runs = [
                    path
                    for path in candidates
                    if json.loads((path / "config.json").read_text())["base_url"]
                    == endpoint
                ]
                assert len(runs) == 2
                assert len(judge_inputs) == 2 * (expected_input is not None)
                for directory in runs:
                    config = json.loads((directory / "config.json").read_text())
                    result = json.loads((directory / "results.json").read_text())
                    assert config["company"] == company.id
                    assert result["bundle_revision"] == company.bundle_revision
                    assert (result["model"], result["backend"]) == ("scripted", backend)
                    (episode,) = result["episodes"]
                    assert episode["scenario_id"] == scenario_id
                    assert episode["score"] == reference.score == 1
                    assert episode["assertions"] == {
                        check.id: check.passed for check in reference.assertions
                    }
                    assert (
                        directory / "progress" / f"{scenario_id}.start.json"
                    ).is_file()
                    assert (
                        directory / "progress" / f"{scenario_id}.grade.json"
                    ).is_file()
                    assert any(
                        directory.glob(
                            "*.eval" if backend == "inspect-ai" else "traces.jsonl"
                        )
                    )
                    print(
                        f"{backend} passed for {company.id}/{scenario_id}: {directory}"
                    )
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("company")
    parser.add_argument("scenario")
    args = parser.parse_args()
    asyncio.run(check(args.repo.resolve(), args.company, args.scenario))
