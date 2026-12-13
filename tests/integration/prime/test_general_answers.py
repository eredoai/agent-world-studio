"""Exercise real evaluator adapters with an authored rubric and a dependent write."""

import asyncio
import json
import shutil
import sys
import tomllib
from html import unescape
from pathlib import Path

import pytest
import tomli_w

from enterprise_sales import FIXTURES, SalesGenerator, grade_summary
from agent_world_studio import generate, load_bundle
from agent_world_studio.evaluation.evidence import read_private_grade
from agent_world_studio.evaluation.recording import RunRecorder
from agent_world_studio.evaluation.results import ScoredEpisode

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
@pytest.mark.parametrize("outcome", ["pass", "fail", "judge_error"])
def test_evaluate_observes_final_answer_and_generated_receipt(
    backend, outcome, authored_answers, tmp_path, monkeypatch
):
    pytest.importorskip("verifiers.v1")
    from aiohttp import web
    from scripted_model import scripted_model
    from starlette.testclient import TestClient
    from agent_world_studio.dashboard.app import create_app
    from agent_world_studio.publication.catalog import Catalog, Company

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
    summary = next(item for item in cases if item.plan.behavior_id == "summarize")
    candidate_answer = "Approved: 25 seats at an annual unit price of $120."
    if outcome == "fail":
        candidate_answer = "Pending approval."
    private_reason = "Evidence available only to reviewers 68e44135"
    app = scripted_model(
        {item.task.instruction: item.reference_solution.actions for item in cases},
        {
            item.task.instruction: candidate_answer
            for item in cases
            if item.plan.behavior_id == "summarize"
        },
    )
    judgments = []
    prompts = []
    solver_requests = []

    @web.middleware
    async def observe_solver(request, handler):
        solver_requests.append(await request.text())
        return await handler(request)

    app.middlewares.append(observe_solver)

    async def fixture_judge(request):
        body = await request.json()
        prompts.append(body["messages"][0]["content"])
        item = json.loads(body["messages"][1]["content"])
        judgments.append(item)
        if outcome == "judge_error":
            raise web.HTTPBadRequest()
        decision = grade_summary(item) | {"reason": private_reason}
        response = {"choices": [{"message": {"content": json.dumps(decision)}}]}
        if outcome == "fail":
            response["usage"] = {
                "prompt_tokens": 731,
                "completion_tokens": 52,
                "prompt_tokens_details": {"cached_tokens": 128},
                "cost": 0.003,
            }
        return web.json_response(response)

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
            if outcome == "judge_error":
                settings["evaluation"]["scenario_ids"] = [summary.scenario.id]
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
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await process.communicate()
            assert private_reason.encode() not in stderr
            assert f" | {backend} | ".encode() in stderr
            assert solver_requests and all(
                private_reason not in req for req in solver_requests
            )
            assert [item["answer"] for item in judgments] == [candidate_answer]
            if outcome == "judge_error":
                assert process.returncode != 0
                assert b"Evaluation failed" in stderr
                assert f"{summary.scenario.id} | Error (GradeError)".encode() in stderr
                assert b"0/1 graded | 0 passed | 0 incorrect | errors: 1" in stderr
                (directory,) = (tmp_path / "run" / "eval").iterdir()
                progress = directory / "progress"
                assert not (directory / "results.json").exists()
                assert not list(progress.glob("*.grade.json"))
                assert not list((directory / "private").glob("*.json"))
                failure = progress / f"{summary.scenario.id}.failure.json"
                assert json.loads(failure.read_bytes())["error"] == "GradeError"
                return
            assert process.returncode == 0
            assert b"Evaluation finished" in stderr
            passed = 2 if outcome == "pass" else 1
            assert (
                f"2/2 graded | {passed} passed | {2 - passed} incorrect | errors: 0".encode()
                in stderr
            )
            saved = json.loads(stdout)
            scores = saved["episodes"]
            run = RunRecorder.open(Path(saved["directory"]))
            usage = json.loads((run.directory / "usage.json").read_bytes())
            for score in scores:
                key = score["scenario_id"]
                state = "Passed" if score["score"] else "Incorrect"
                assert f"{key} | {state}".encode() in stderr
                solver = usage["by_scenario"][key]["solver"]
                assert solver["calls"] > 0
                assert (
                    solver["prompt_tokens"]
                    == solver["completion_tokens"]
                    == solver["calls"]
                )
            assert b"Graded tasks | tokens:" in stderr
            assert b"Judge | tokens:" in stderr
            assert len(scores) == 2
            for score in scores:
                episode = ScoredEpisode.model_validate(score)
                is_summary = episode.scenario_id == summary.scenario.id
                assert episode.score == int(not is_summary or outcome == "pass")
                grade = read_private_grade(run.directory, run.config, episode)
                assert grade is not None
                if is_summary:
                    assert grade.final_answer == candidate_answer
                    assert grade.receipts[0]["tool_id"] == "get_opportunity"
                    assert (
                        grade.queries["read_opportunity"]
                        == summary.verifier.general.checks[0].sql
                    )
                    assert grade.rubric_input.model_dump(mode="json") == judgments[0]
                    assert grade.judge.model == "sales-fixture"
                    assert grade.judge_prompt == prompts[0]
                    assert grade.judge_usage.calls == 1
                    assert not grade.judge.self_judged
                    assertion = next(
                        a for a in grade.result.assertions if a.id == "answer_rubric"
                    )
                    assert assertion.evidence == private_reason
                    assert assertion.passed == (outcome == "pass")
                    client = TestClient(create_app(tmp_path))
                    query = {"run": run.directory.relative_to(tmp_path).as_posix()}
                    assert (
                        private_reason
                        not in client.get("/evaluations", params=query).text
                    )
                    detail = client.get(
                        "/evaluations", params=query | {"evidence": episode.scenario_id}
                    )
                    body = unescape(detail.text)
                    assert grade.queries["read_opportunity"] in body
                    assert candidate_answer in body and private_reason in body
                    assert (
                        grade.judge.model in body
                        and grade.judge.prompt_revision in body
                    )
                    assert "Self-judged" not in body and "Judge explanation" in body
                    assert json.dumps(grade.rubric_input.evidence, indent=2) in body
                    published = tmp_path / "published"
                    shutil.copytree(run.directory, published / "results" / "run")
                    company = Company(
                        id=grade.company,
                        name=bundle.world.company.name,
                        bundle_revision=grade.bundle_revision,
                    )
                    catalog = Catalog(backends=[backend], companies=[company])
                    (published / "catalog.json").write_text(catalog.model_dump_json())
                    local = TestClient(
                        create_app(published, published=True, reviewer=True)
                    )
                    selected = {"run": "results/run"}
                    overview = local.get("/evaluations", params=selected).text
                    assert (
                        "View judge trace" in overview
                        and private_reason not in overview
                    )
                    review = selected | {"evidence": episode.scenario_id}
                    trace = local.get("/evaluations", params=review)
                    for page in (overview, body, unescape(trace.text)):
                        assert "Judge usage" in page and "Total tokens" in page
                        if outcome == "fail":
                            for count in (731, 52, 783, 128, "0.003"):
                                assert f">{count}<" in page
                        else:
                            assert "Not reported" in page
                    for page in (body, unescape(trace.text)):
                        assert prompts[0] in page and private_reason in page
                    archived = (
                        published
                        / "results/run/private"
                        / f"{episode.scenario_id}.json"
                    )
                    record = json.loads(archived.read_bytes())
                    archived.write_text(
                        json.dumps(record | {"judge_prompt": "changed"})
                    )
                    invalid = local.get("/evaluations", params=review).text
                    assert "Invalid private grading evidence" in invalid
                    assert private_reason not in invalid
                    del record["judge_prompt"], record["judge_usage"]
                    archived.write_text(json.dumps(record))
                    history = local.get("/evaluations", params=review).text
                    assert private_reason in history
                    assert "Judge usage was not recorded" in history
                    assert (
                        "Judge totals unavailable"
                        in local.get("/evaluations", params=selected).text
                    )
                else:
                    assert grade.judge is grade.rubric_input is None
                    assert grade.judge_prompt is grade.judge_usage is None
            assert private_reason.encode() not in stdout
            for path in run.directory.rglob("*"):
                if path.is_file() and path.parent != run.directory / "private":
                    assert private_reason.encode() not in path.read_bytes()
            assert set().union(*(episode["assertions"] for episode in scores)) >= {
                "linked_receipt",
                "answer_rubric",
                "read_opportunity",
            }
        finally:
            await judge_runner.cleanup()
            await agent_runner.cleanup()

    asyncio.run(exercise())


def test_malformed_query_stays_unscored_and_reports_only_its_shape(
    authored_answers, tmp_path
):
    from starlette.testclient import TestClient
    from agent_world_studio.dashboard.app import create_app
    from agent_world_studio.evaluation.config import EvaluationConfig
    from agent_world_studio.runtime.episode import open_episode

    bundle = load_bundle(authored_answers)
    key = next(
        k
        for k in bundle.manifest.scenario_ids
        if bundle.scenario(k).verifier.general.rubric
    )
    run = RunRecorder.create(
        EvaluationConfig(
            backend="inspect-ai",
            model="scripted",
            bundle=authored_answers,
            scenario_ids=[key],
            base_url="http://127.0.0.1:8000/v1",
            output_dir=tmp_path,
        ),
        bundle,
    )
    run.start(key)
    with open_episode(bundle, key) as episode:
        check = episode.scenario.verifier.general.checks[0]
        check.sql = "SELECT 1 UNION ALL SELECT 'private extra row'"
        with pytest.raises(ValueError, match="Cannot grade assertion") as error:
            asyncio.run(run.grade(episode, "A response"))
    assert "private extra row" not in str(error.value)
    progress = run.directory / "progress"
    failure = json.loads((progress / f"{key}.failure.json").read_bytes())
    assert failure["error"] == "GradeError"
    assert failure["assertion_id"] == check.id
    assert failure["observed_shape"] == "at least 2 rows, 1 column"
    assert "private extra row" not in str(failure)
    assert not list(progress.glob("*.grade.json"))
    assert not list((run.directory / "private").glob("*.json"))
    with pytest.raises(ValueError, match="runner failure"):
        run.finish()
    assert not (run.directory / "results.json").exists()
    client = TestClient(create_app(tmp_path))
    detail = client.get("/evaluations", params={"run": run.directory.name}).text
    assert check.id in detail and failure["observed_shape"] in detail
    assert "Grade error" in detail and "Score 0" not in detail


def test_cancelled_grade_is_unscored_while_another_attempt_finishes(
    authored_answers, tmp_path
):
    from aiohttp import web
    from agent_world_studio.evaluation.config import EvaluationConfig
    from agent_world_studio.runtime.episode import open_episode

    bundle = load_bundle(authored_answers)
    key = next(
        k
        for k in bundle.manifest.scenario_ids
        if bundle.scenario(k).verifier.general.rubric
    )

    async def exercise():
        waiting = asyncio.Event()
        release = asyncio.Event()

        async def slow_judge(request):
            waiting.set()
            await release.wait()
            decision = {"passed": True, "reason": "Late reply"}
            return web.json_response(
                {"choices": [{"message": {"content": json.dumps(decision)}}]}
            )

        app = web.Application()
        app.router.add_post("/v1/chat/completions", slow_judge)
        server = web.AppRunner(app)
        await server.setup()
        try:
            await web.TCPSite(server, "127.0.0.1", 0).start()
            config = EvaluationConfig(
                backend="inspect-ai",
                model="scripted",
                bundle=authored_answers,
                scenario_ids=[key],
                base_url=f"http://127.0.0.1:{server.addresses[0][1]}/v1",
                output_dir=tmp_path,
            )
            blocked = RunRecorder.create(config, bundle)
            fast = RunRecorder.create(config, bundle)
            blocked.start(key)
            fast.start(key)
            with (
                open_episode(bundle, key) as first,
                open_episode(bundle, key) as second,
            ):
                task = asyncio.create_task(blocked.grade(first, "Check this answer"))
                await asyncio.wait_for(waiting.wait(), timeout=5)
                score = await asyncio.wait_for(fast.grade(second, ""), timeout=5)
                assert score.score == 0
                fast.complete(score)
                evidence = read_private_grade(fast.directory, fast.config, score)
                assert evidence.rubric_input.answer == "" and evidence.judge is None
                (fast.directory / "private" / f"{key}.json").unlink()
                with pytest.raises(ValueError, match="Missing private diagnostics"):
                    fast.finish()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            failure = blocked.directory / "progress" / f"{key}.failure.json"
            assert json.loads(failure.read_bytes())["error"] == "GradeInterrupted"
            with pytest.raises(ValueError, match="runner failure"):
                blocked.finish()
        finally:
            release.set()
            await server.cleanup()
        return blocked.directory

    directory = asyncio.run(exercise())
    assert not (directory / "results.json").exists()
    assert not list((directory / "progress").glob("*.grade.json"))
    assert not list((directory / "private").glob("*.json"))


@pytest.mark.parametrize("priced", [True, False])
def test_inspect_reports_solver_and_judge_usage(authored_answers, tmp_path, priced):
    pytest.importorskip("inspect_ai")
    pytest.importorskip("verifiers.v1")
    from aiohttp import web
    from scripted_model import scripted_model

    from agent_world_studio.evaluation.config import EvaluationConfig
    from agent_world_studio.evaluation.run import evaluate

    bundle = load_bundle(authored_answers)
    key = next(
        k
        for k in bundle.manifest.scenario_ids
        if bundle.scenario(k).verifier.general.rubric
    )
    item = bundle.scenario(key)
    app = scripted_model(
        {item.task.instruction: item.reference_solution.actions},
        {item.task.instruction: item.reference_solution.final_answer},
    )
    observed = []

    @web.middleware
    async def meter(request, handler):
        body = await request.json()
        observed.append(body["model"])
        response = await handler(request)
        content = json.loads(response.body)
        content["usage"] = {
            "prompt_tokens": 12,
            "completion_tokens": 6,
            "total_tokens": 18,
        }
        if priced:
            content["usage"]["cost"] = 0.01
        return web.json_response(content)

    async def judge(request):
        body = await request.json()
        decision = grade_summary(json.loads(body["messages"][1]["content"]))
        return web.json_response(
            {"choices": [{"message": {"content": json.dumps(decision)}}]}
        )

    async def exercise():
        app.middlewares.append(meter)
        app.router.add_post("/judge/chat/completions", judge)
        server = web.AppRunner(app)
        await server.setup()
        try:
            await web.TCPSite(server, "127.0.0.1", 0).start()
            url = f"http://127.0.0.1:{server.addresses[0][1]}"
            config = EvaluationConfig(
                backend="inspect-ai",
                model="scripted",
                bundle=authored_answers,
                scenario_ids=[key],
                output_dir=tmp_path / "eval",
                base_url=f"{url}/v1",
                api_key_env="STUDIO_USAGE_TEST_KEY",
                judge=dict(
                    model="independent",
                    base_url=f"{url}/judge",
                    temperature=0,
                    api_key_env="STUDIO_USAGE_TEST_KEY",
                ),
            )
            summary = await asyncio.to_thread(evaluate, config)
            assert summary["episodes"][0]["score"] == 1
            return Path(summary["directory"])
        finally:
            await server.cleanup()

    directory = asyncio.run(exercise())
    assert observed == ["scripted", "scripted", "independent"]
    report = json.loads((directory / "usage.json").read_bytes())
    attempt = report["by_scenario"][key]
    assert attempt["solver"]["calls"] == 2
    assert attempt["judge"]["calls"] == 1
    assert (
        attempt["total"]
        == report["total"]
        == {
            "calls": 3,
            "prompt_tokens": 36,
            "completion_tokens": 18,
            "cached_tokens": None,
            "cost_usd": "0.03" if priced else None,
        }
    )
    assert report["cost_per_graded_attempt_usd"] == attempt["total"]["cost_usd"]

    from starlette.testclient import TestClient
    from agent_world_studio.dashboard.app import create_app

    client = TestClient(create_app(directory.parent))
    for tab in ("traces", "overview", "runs"):
        response = client.get(
            "/evaluations", params={"run": directory.name, "tab": tab}
        )
        assert ">54<" in response.text
        assert (">$0.03<" in response.text) == priced
        if not priced:
            assert "Not reported" in response.text
