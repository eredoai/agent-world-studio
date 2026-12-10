"""Exercise real evaluator adapters with an authored rubric and a dependent write."""

import asyncio
import json
import shutil
import sys
import tomllib
from pathlib import Path

import pytest
import tomli_w

from enterprise_sales import FIXTURES, SalesGenerator, grade_summary
from agent_world_studio import generate, load_bundle

pytestmark = pytest.mark.provider


@pytest.fixture(scope="module")
def authored_answers(tmp_path_factory):
    pytest.importorskip("automationbench")
    config = tmp_path_factory.mktemp("general_sales") / "sales.toml"
    shutil.copyfile(FIXTURES / "general.toml", config)
    path = generate(config=config, generator=SalesGenerator())
    bundle = load_bundle(path)
    assert bundle.report.published_by_behavior == {
        "summarize": 1,
        "execute_dependent_steps": 1,
    }
    return path


@pytest.mark.parametrize(
    "backend",
    ["inspect-ai", "verifiers-v1", pytest.param("halo", marks=pytest.mark.halo)],
)
def test_evaluate_observes_final_answer_and_generated_receipt(
    backend, authored_answers, tmp_path, monkeypatch
):
    pytest.importorskip("verifiers.v1")
    from aiohttp import web
    from scripted_model import scripted_model

    if backend == "inspect-ai":
        pytest.importorskip("inspect_ai")
    if backend == "verifiers-v1":
        pytest.importorskip("agent_world_studio_taskset")
    halo = (
        Path(__file__).resolve().parents[3]
        / "environments/agent_world_studio_halo/.venv/bin/agws-halo"
    )
    if backend == "halo" and not halo.exists():
        pytest.skip("Install the standalone Halo environment")

    monkeypatch.setenv("SALES_FIXTURE_KEY", "fixture")
    bundle = load_bundle(authored_answers)
    cases = [bundle.scenario(key) for key in bundle.manifest.scenario_ids]
    candidate_answer = "Approved: 25 seats at an annual unit price of $120."
    app = scripted_model(
        {item.task.instruction: item.reference_solution.actions for item in cases},
        {
            item.task.instruction: candidate_answer
            for item in cases
            if item.plan.behavior_id == "summarize"
        },
    )
    judgments = []

    async def fixture_judge(request):
        body = await request.json()
        item = json.loads(body["messages"][1]["content"])
        judgments.append(item)
        return web.json_response(
            {"choices": [{"message": {"content": json.dumps(grade_summary(item))}}]}
        )

    async def exercise():
        judge = web.Application()
        judge.router.add_post("/v1/chat/completions", fixture_judge)
        agent_runner = web.AppRunner(app)
        judge_runner = web.AppRunner(judge)
        await agent_runner.setup()
        await judge_runner.setup()
        try:
            await web.TCPSite(agent_runner, "127.0.0.1", 0).start()
            await web.TCPSite(judge_runner, "127.0.0.1", 0).start()
            settings = tomllib.loads((FIXTURES / "general.toml").read_text())
            settings["evaluation"].update(
                backend=backend,
                base_url=f"http://127.0.0.1:{agent_runner.addresses[0][1]}/v1",
                halo_executable=str(halo),
                judge={
                    **settings["generation"]["models"]["default"],
                    "base_url": f"http://127.0.0.1:{judge_runner.addresses[0][1]}/v1",
                },
            )
            config = tmp_path / "sales.toml"
            config.write_text(tomli_w.dumps(settings))
            process = await asyncio.create_subprocess_exec(
                str(Path(sys.executable).with_name("agws")),
                "evaluate",
                "--config",
                str(config),
                "--bundle",
                str(authored_answers),
                stdout=asyncio.subprocess.PIPE,
            )
            stdout, _ = await process.communicate()
            assert process.returncode == 0
            scores = json.loads(stdout)["episodes"]
            assert len(scores) == 2 and all(episode["score"] == 1 for episode in scores)
            assert set().union(*(episode["assertions"] for episode in scores)) >= {
                "linked_receipt",
                "answer_rubric",
                "read_opportunity",
            }
            assert [item["answer"] for item in judgments] == [candidate_answer]
        finally:
            await judge_runner.cleanup()
            await agent_runner.cleanup()

    asyncio.run(exercise())
