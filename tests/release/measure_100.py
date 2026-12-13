"""Offline 100-case Sales workload with scripted Inspect attempts and real grading."""

import asyncio
import json
import math
import os
import resource
import sys
import tomllib
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import tomli_w
from aiohttp import web

TESTS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TESTS), str(TESTS / "integration/prime")]
from enterprise_sales import (
    BUYER,
    FIXTURES,
    SalesGenerator,
    general_case,
    grade_summary,
)
from scripted_model import scripted_model
from review_sales import review_sample

from agent_world_studio import generate, load_bundle
from agent_world_studio.artifacts import digest_json, runtime_revision
from agent_world_studio.evaluation.config import EvaluationConfig
from agent_world_studio.evaluation.evidence import read_private_grade
from agent_world_studio.evaluation.recording import RunRecorder
from agent_world_studio.evaluation.results import AttemptGrade, AttemptStart
from agent_world_studio.evaluation.run import evaluate

KEY_ENV = "AGWS_OFFLINE_MEASUREMENT_KEY"


def population(request) -> dict:
    """Use the existing Sales contracts with one new target per seeded variant."""
    number = int(request.seed.rsplit("-v", 1)[1])
    if request.plan.behavior_id == "summarize":
        role, entity = "opportunity", "opportunities"
        fields = {
            "buyer": request.background.domain_rows["contacts"][0]["id"],
            "stage": "Approved",
            "seats": 100 + number,
            "unit_price": 120,
        }
    else:
        role, entity = "buyer", "contacts"
        fields = {"name": f"Buyer {number}", "email": f"buyer{number}@bertram.example"}
    return {
        "record_bindings": {role: "target"},
        "new_records": [{"entity": entity, "key": "target", "fields": fields}],
    }


def proposal(request) -> dict:
    (record_id,) = request.references["roles"].values()
    number = int(request.scenario_id.rsplit("-v", 1)[1])
    data = general_case(request.plan.behavior_id, record_id)
    if request.plan.behavior_id == "summarize":
        seats = str(100 + number)
        answer = data["solution"]["final_answer"].replace("25", seats)
        data["solution"]["final_answer"] = answer
        data["obligations"]["read_opportunity"]["omission"]["final_answer"] = answer
        for key in ("summary_facts", "answer_rubric"):
            omission = data["obligations"][key]["omission"]
            omission["final_answer"] = omission["final_answer"].replace("25", seats)
        data["equivalent_answer"] = data["equivalent_answer"].replace("25", seats)
    else:
        recipient = f"buyer{number}@bertram.example"
        verifier = data["verifier"]
        verifier["emails"][0]["recipient"] = recipient
        check = verifier["checks"][0]
        check["sql"] = check["sql"].replace(BUYER, recipient)
    return data


class RecordedSales(SalesGenerator):
    def __init__(self, retry: bool):
        super().__init__()
        self.reject_first_summary = retry
        self.calls = Counter()
        self.prompt_bytes = Counter()
        self.response_bytes = Counter()
        self.seconds = []

    @contextmanager
    def progress(self, action: str):
        started = perf_counter()
        yield
        if action.startswith("generating initial state for "):
            self.seconds.append(perf_counter() - started)

    async def generate(self, *, response_model, validation_context=None, **kwargs):
        name = response_model.__name__
        self.calls[name] += 1
        self.prompt_bytes[name] += sum(
            len(kwargs[key].encode()) for key in ("system_prompt", "user_prompt")
        )
        if name == "GeneralPopulation":
            value = response_model.model_validate(
                population(validation_context), context=validation_context
            )
        elif name == "GeneralCase":
            data = proposal(validation_context)
            if self.reject_first_summary and data["expected_evidence_rows"] == 1:
                self.reject_first_summary = False
                data["expected_evidence_rows"] = 2
            value = response_model.model_validate(data, context=validation_context)
        else:
            value = await super().generate(
                response_model=response_model,
                validation_context=validation_context,
                **kwargs,
            )
        self.response_bytes[name] += len(value.model_dump_json().encode())
        return value


def size(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def timing(seconds: float, durations: list[float]) -> dict:
    return {
        "seconds": round(seconds, 3),
        "per_second": round(len(durations) / seconds, 2),
        "p95_ms": round(
            sorted(durations)[math.ceil(0.95 * len(durations)) - 1] * 1000, 2
        ),
    }


async def run_inspect(
    path: Path, cases: dict, retry: bool, *, restart: bool = False
) -> dict:
    actions, answers = {}, {}
    for key, item in cases.items():
        solution = item.reference_solution
        prompt = item.task.instruction
        if int(key.rsplit("-v", 1)[1]) % 5:
            actions[prompt] = solution.actions
            answers[prompt] = solution.final_answer
        else:
            actions[prompt] = solution.wrong_actions
            answers[prompt] = solution.wrong_answer
    assert len(actions) == len(cases)
    app = scripted_model(actions, answers)
    calls, request_bytes, response_bytes = Counter(), Counter(), Counter()
    first_calls, resumed_calls = Counter(), Counter()

    @web.middleware
    async def record(request, handler):
        stage = "judge" if request.path.startswith("/judge/") else "solver"
        calls[stage] += 1
        request_bytes[stage] += len(await request.read())
        if restart and stage == "solver":
            messages = (await request.json())["messages"]
            # A cancelled request may reach loopback after the next run starts.
            attempt = request.headers["Authorization"]
            counts = {"Bearer first": first_calls, "Bearer resumed": resumed_calls}[
                attempt
            ]
            counts[next(m["content"] for m in messages if m["role"] == "user")] += 1
        response = await handler(request)
        response_bytes[stage] += len(response.body or b"")
        return response

    async def judge(request):
        if restart and calls["judge"] == len(cases) // 10 + 1:
            return web.Response(status=400)
        if retry and calls["judge"] == 1:
            return web.Response(status=429, headers={"Retry-After": "0"})
        body = await request.json()
        decision = grade_summary(json.loads(body["messages"][1]["content"]))
        return web.json_response(
            {"choices": [{"message": {"content": json.dumps(decision)}}]}
        )

    app.middlewares.append(record)
    app.router.add_post("/judge/chat/completions", judge)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        config = EvaluationConfig(
            backend="inspect-ai",
            model="scripted",
            bundle=path,
            output_dir=path.parents[1] / "eval",
            base_url=f"{url}/v1",
            api_key_env=KEY_ENV,
            max_concurrency=1,
            judge={
                "model": "sales-fixture",
                "base_url": f"{url}/judge",
                "api_key_env": KEY_ENV,
                "temperature": 0,
            },
        )
        started = perf_counter()
        previous = None
        completed = {}
        discarded = {}
        if restart:
            os.environ[KEY_ENV] = "first"
            try:
                await asyncio.to_thread(evaluate, config)
            except ValueError as error:
                if "HTTP 400" not in str(error):
                    raise
            else:
                raise AssertionError("Expected judge interruption")
            (previous,) = config.output_dir.glob("inspect-ai-*")
            assert not (previous / "results.json").exists()
            progress = previous / "progress"
            # Inspect can start another sample while propagating the judge error.
            failures = {
                p.name.removesuffix(".failure.json"): json.loads(p.read_bytes())[
                    "error"
                ]
                for p in progress.glob("*.failure.json")
            }
            assert list(failures.values()).count("GradeError") == 1
            for key in failures:
                assert not (progress / f"{key}.grade.json").exists()
                assert not (previous / "private" / f"{key}.json").exists()
            completed = {
                p.stem: p.read_bytes() for p in (previous / "private").glob("*.json")
            }
            assert len(completed) == len(cases) * 3 // 5
            assert set(completed) == {
                p.name.removesuffix(".grade.json")
                for p in progress.glob("*.grade.json")
            }
            os.environ[KEY_ENV] = "resumed"
        summary = await asyncio.to_thread(evaluate, config, resume_from=previous)
        elapsed = perf_counter() - started
        if restart:
            for key, original in completed.items():
                assert (
                    Path(summary["directory"]) / "private" / f"{key}.json"
                ).read_bytes() == original
            discarded = {
                key: first_calls[cases[key].task.instruction] for key in failures
            }
            for key, item in cases.items():
                prompt = item.task.instruction
                required = 1 + len(actions[prompt])
                actual = first_calls[prompt], resumed_calls[prompt]
                expected = (
                    (required, 0)
                    if key in completed
                    else (discarded.get(key, 0), required)
                )
                assert actual == expected, (key, actual, expected)
    finally:
        if restart:
            os.environ.pop(KEY_ENV, None)
        await runner.cleanup()
    return {
        "directory": summary["directory"],
        "grades_reused": len(completed),
        "interrupted_solver_calls": discarded,
        "seconds": elapsed,
        "requests": calls,
        "request_bytes": request_bytes,
        "response_bytes": response_bytes,
    }


def audit(run: RunRecorder, cases: dict, metrics: dict) -> str:
    directory = run.directory
    assert run.config.scenario_ids == list(cases)
    durations, inventory = [], []
    scores, tool_calls, decisions = Counter(), 0, 0
    for key, item in cases.items():
        progress = directory / "progress"
        start = AttemptStart.model_validate_json(
            (progress / f"{key}.start.json").read_bytes()
        )
        grade = AttemptGrade.model_validate_json(
            (progress / f"{key}.grade.json").read_bytes()
        )
        durations.append((grade.completed_at - start.started_at).total_seconds())
        episode = grade.episode
        evidence = read_private_grade(directory, run.config, episode)
        assert evidence is not None
        tool_calls += len(evidence.receipts)
        decisions += int(evidence.judge is not None)
        control = "reference" if int(key.rsplit("-v", 1)[1]) % 5 else "wrong_outcome"
        expected = next(r for r in item.validation_report.replays if r.case == control)
        assert episode.score == expected.score
        assert episode.assertions == {a.id: a.passed for a in expected.assertions}
        scores[episode.score] += 1
        inventory.append(
            [key, item.scenario.state_revision, episode.score, episode.assertions]
        )
    metrics.update(
        timing(metrics.pop("seconds"), durations),
        attempts=len(durations),
        scores=scores,
        tool_calls=tool_calls,
        semantic_decisions=decisions,
        judge_retries=metrics["requests"]["judge"] - decisions,
        run_bytes=size(directory),
        private_evidence_bytes=size(directory / "private"),
    )
    return digest_json(inventory)


def build_workload(
    root: Path, count: int, retry: bool
) -> tuple[Path, RecordedSales, float]:
    settings = tomllib.loads((FIXTURES / "general.toml").read_text())
    settings["scenarios"].update(variants_per_plan=count // 2, max_concurrency=1)
    settings["tasks"]["max_concurrency"] = 1
    config = root / "workflow.toml"
    config.write_text(tomli_w.dumps(settings))
    generator = RecordedSales(retry)
    started = perf_counter()
    path = generate(config=config, generator=generator, progress=generator.progress)
    return path, generator, perf_counter() - started


def measure(root: Path, retry: bool, *, count: int = 100) -> dict:
    path, generator, elapsed = build_workload(root, count, retry)
    bundle = load_bundle(path)
    report = bundle.report
    cases = {key: bundle.scenario(key) for key in bundle.manifest.scenario_ids}
    assert report.accepted == len(cases) == len(generator.seconds) == count, (
        report.rejections
    )
    assert len({c.scenario.state_revision for c in cases.values()}) == len(cases)
    retries = generator.calls["GeneralCase"] - len(cases)
    assert retries == int(retry)
    generation = {
        **timing(elapsed, generator.seconds),
        "accepted": report.accepted,
        "rejected": report.rejected,
        "draft_retries": retries,
        "requests": generator.calls,
        "requests_per_case": generator.calls.total() / len(cases),
        "prompt_bytes": generator.prompt_bytes,
        "validated_response_bytes": generator.response_bytes,
        "replays": Counter(
            r.case for c in cases.values() for r in c.validation_report.replays
        ),
        "bundle_bytes": size(path),
        "generation_bytes": size(path.parents[1]),
    }
    metrics = asyncio.run(run_inspect(path, cases, retry))
    run = RunRecorder.open(Path(metrics.pop("directory")))
    inventory = audit(run, cases, metrics)
    assert metrics["judge_retries"] == int(retry)
    metrics["requests_per_attempt"] = metrics["requests"].total() / len(cases)
    return {
        "inventory_sha256": inventory,
        "generation": generation,
        "evaluation": metrics,
        "sample": review_sample(bundle, root / "private" / "reviews"),
    }


if __name__ == "__main__":
    os.environ.pop(KEY_ENV, None)
    os.environ["NO_PROXY"] = "127.0.0.1"
    results = {}
    for label in ("clean", "retry"):
        with TemporaryDirectory() as directory:
            results[label] = measure(Path(directory), retry=label == "retry")
    assert results["clean"]["inventory_sha256"] == results["retry"]["inventory_sha256"]
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    results.update(
        runtime_revision=runtime_revision(),
        peak_rss_bytes=peak if sys.platform == "darwin" else peak * 1024,
        provider_tokens=None,
        paid_requests=0,
        spend_usd=0,
    )
    print(json.dumps(results, indent=2))
