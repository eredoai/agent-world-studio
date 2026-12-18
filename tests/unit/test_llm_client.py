import asyncio
import json
from copy import deepcopy

import pytest

from agent_world_studio.models import (
    DomainModel,
    DomainToolDefinition,
    ModelSettings,
)


@pytest.fixture
def model_settings(monkeypatch: pytest.MonkeyPatch) -> ModelSettings:
    monkeypatch.setenv("AGENT_WORLD_STUDIO_TEST_GENERATION_KEY", "test-key")
    return ModelSettings(
        model="test-model",
        base_url="https://model.example.test/v1",
        api_key_env="AGENT_WORLD_STUDIO_TEST_GENERATION_KEY",
        temperature=0.2,
    )


def test_domain_tool_generation_repairs_invalid_json_and_missing_write_coverage(
    model_settings: ModelSettings,
) -> None:
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("jinja2")

    from agent_world_studio.generation.world.domain_tools import generate_domain_tools
    from agent_world_studio.llm.client import OpenAICompatibleGenerator

    fields = ["handling_note", "contact_note"]
    domain = DomainModel.model_validate(
        {
            "entities": {
                "returns": {
                    "fields": {
                        field: {"type": "string", "required": False} for field in fields
                    }
                }
            },
            "writable_fields": {"returns": fields},
        }
    )
    handling, contact = [
        {
            "id": f"returns.update_{field}",
            "entity": "returns",
            "operation": "update",
            "read_fields": ["id", "contact_note"],
            "write_fields": [field],
        }
        for field in fields
    ]
    incomplete = json.dumps({"tools": [handling]})
    complete_tools = {
        "tools": [handling, contact],
        "read_exclusions": {
            f"returns.{field}": "Notes are only returned on writes." for field in fields
        },
    }
    responses = iter(("broken JSON", incomplete, json.dumps(complete_tools)))
    requests = []

    def complete(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://model.example.test/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-key"
        requests.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": next(responses)}}]}
        )

    async def generate() -> tuple[list[DomainToolDefinition], str]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(complete)) as client:
            return await generate_domain_tools(
                domain=domain,
                settings=model_settings,
                generator=OpenAICompatibleGenerator(client),
            )

    definitions, _ = asyncio.run(generate())
    assert [tool.write_fields for tool in definitions] == [
        ["handling_note"],
        ["contact_note"],
    ]
    initial, json_repair, coverage_repair = requests
    assert initial["response_format"] == {"type": "json_object"}
    assert json_repair["messages"][-2]["content"] == "broken JSON"
    assert coverage_repair["messages"][-2]["content"] == incomplete
    assert "returns.contact_note" in coverage_repair["messages"][-1]["content"]


def test_tool_generation_accounts_for_each_read_field():
    pytest.importorskip("httpx")
    pytest.importorskip("jinja2")
    from agent_world_studio.generation.world.domain_tools import _DomainToolsDraft

    domain = DomainModel.model_validate(
        {
            "entities": {
                "inventory": {
                    "fields": {
                        name: {"type": "string", "required": True}
                        for name in ["label", "dimensions", "private_note"]
                    }
                }
            }
        }
    )
    draft = {
        "tools": [
            {
                "id": "inventory.search",
                "entity": "inventory",
                "operation": "search",
                "read_fields": ["id", "label"],
            }
        ],
        "read_exclusions": {"inventory.private_note": "Internal use only."},
    }
    with pytest.raises(ValueError, match=r"inventory\.dimensions"):
        _DomainToolsDraft.model_validate(draft, context=domain)
    draft["tools"].append(
        {
            "id": "inventory.get",
            "entity": "inventory",
            "operation": "get",
            "read_fields": ["id", "dimensions"],
        }
    )
    tools = _DomainToolsDraft.model_validate(draft, context=domain).tools
    assert all("private_note" not in tool.read_fields for tool in tools)

    draft["read_exclusions"]["inventory.label"] = "Already exposed"
    with pytest.raises(ValueError, match=r"inventory\.label"):
        _DomainToolsDraft.model_validate(draft, context=domain)


def test_scenario_repairs_branch_bounds_and_missing_evidence_fields(
    model_settings, atlas_world_dir
):
    import httpx
    from agent_world_studio.generation.state.records import (
        ContentRequest,
        ScenarioContent,
        layout_for,
        plan_branch,
    )
    from agent_world_studio.llm.client import OpenAICompatibleGenerator
    from agent_world_studio.models import ScalarField
    from agent_world_studio.task_plans import TaskPlans
    from pathlib import Path

    domain = DomainModel.model_validate_json(
        (atlas_world_dir / "domain_model.json").read_bytes()
    )
    domain.entities["orders"].fields["units"] = ScalarField(
        type="integer", required=True
    )
    plan = (
        TaskPlans.model_validate_json(
            (
                Path(__file__).parents[1]
                / "fixtures/task_plans/atlas_logistics/tasks.json"
            ).read_bytes()
        )
        .families[0]
        .plans[0]
    )
    effect = plan.outcome_intents[0]
    effect.condition.source.field = "units"
    effect.condition.equals = 3
    layout = layout_for(domain, plan)
    layout.branch = plan_branch(domain, layout.entities, effect, 1, "sample")
    request = ContentRequest(
        domain, layout, {"request", "confirmation"}, plan, "sample", 1
    )
    good = {
        "records": {"order": {"status": "paid"}, "_related_customers": {"name": "Sam"}},
        "evidence": {
            "request": "Pack {{order.units}} items",
            "confirmation": "Received",
        },
        "sampling": [
            {
                "name": "size",
                "type": "integer",
                "minimum": 1,
                "maximum": 4,
                "bindings": [{"role": "order", "field": "units"}],
            }
        ],
    }
    bad_bounds = deepcopy(good)
    bad_bounds["sampling"][0]["maximum"] = 2
    bad_field = deepcopy(good)
    bad_field["evidence"]["request"] = "{{order.missing}}"
    responses = iter([bad_bounds, bad_field, good])
    repairs = []

    def complete(request):
        repairs.append(json.loads(request.content)["messages"][-1]["content"])
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(next(responses))}}]},
        )

    async def generate():
        async with httpx.AsyncClient(transport=httpx.MockTransport(complete)) as client:
            return await OpenAICompatibleGenerator(client).generate(
                system_prompt="Author",
                user_prompt="Generate",
                response_model=ScenarioContent,
                settings=model_settings,
                validation_context=request,
            )

    content = asyncio.run(generate())
    assert "outside sampling group" in repairs[1]
    assert "unavailable scalar order.missing" in repairs[2]
    assert content._materialized.evidence["request"] == "Pack 3 items"
    from pydantic import ValidationError
    from agent_world_studio.task_plans import InitialStateCheck

    plan.initial_state_checks.append(
        InitialStateCheck.model_validate(
            {
                "reason": "Paid orders in this task were booked before today",
                "when": {
                    "source": {"role": "order", "field": "status"},
                    "equals": "paid",
                },
                "left": {"role": "order", "field": "note"},
                "op": "lt",
                "right": {"type": "scenario_date", "format": "date"},
            }
        )
    )
    binding = {"role": "order", "field": "note", "format": "datetime"}
    good["sampling"].append(
        {
            "type": "date",
            "name": "date",
            "minimum": -2,
            "maximum": -1,
            "bindings": [binding],
        }
    )
    with pytest.raises(ValidationError, match="Expected an ISO date"):
        ScenarioContent.model_validate(good, context=request)
    binding["format"] = "date"
    assert (
        len(
            ScenarioContent.model_validate(good, context=request)._materialized.facts[
                "order"
            ]["note"]
        )
        == 10
    )


def test_transient_requests_retry_with_configured_timeout(model_settings):
    import httpx
    from agent_world_studio.llm.client import GenerationError, OpenAICompatibleGenerator
    from agent_world_studio.models import ScaleSpec

    attempts = []
    model_settings.timeout_seconds = 240

    def respond(request):
        attempts.append(request.extensions["timeout"]["read"])
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(
            401,
            json={
                "error": {"code": "invalid_api_key", "message": "private credential"}
            },
        )

    async def generate():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await OpenAICompatibleGenerator(client).generate(
                system_prompt="Author",
                user_prompt="Generate",
                response_model=ScaleSpec,
                settings=model_settings,
            )

    with pytest.raises(GenerationError, match="HTTP 401") as error:
        asyncio.run(generate())
    assert attempts == [240, 240] and "private credential" not in str(error.value)
    assert "invalid_api_key" in str(error.value)


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("http://model.example.test/v1", False),
        ("http://localhost.example.test/v1", False),
        ("http://192.168.1.1/v1", False),
        ("http://localhost:8000/v1", True),
        ("http://127.0.0.2/v1", True),
        ("http://[::1]:8000/v1", True),
    ],
)
def test_generation_checks_transport_before_sending_key(model_settings, url, allowed):
    import httpx
    from agent_world_studio.llm.client import OpenAICompatibleGenerator
    from agent_world_studio.models import ScaleSpec

    settings = ModelSettings.model_validate(
        model_settings.model_dump() | {"base_url": url}
    )
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    async def generate():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await OpenAICompatibleGenerator(client).generate(
                system_prompt="Author",
                user_prompt="Generate",
                response_model=ScaleSpec,
                settings=settings,
            )

    if allowed:
        assert asyncio.run(generate()) == ScaleSpec()
        assert requests[0].headers["Authorization"] == "Bearer test-key"
    else:
        with pytest.raises(ValueError, match="requires HTTPS"):
            asyncio.run(generate())
        assert requests == []


def test_report_counts_repairs_and_retries_without_changing_requests(model_settings):
    import httpx
    from agent_world_studio.llm.client import OpenAICompatibleGenerator
    from agent_world_studio.llm.usage import Usage
    from agent_world_studio.models import ScaleSpec

    usage = Usage()
    calls = []

    def respond(request):
        body = json.loads(request.content)
        assert "max_tokens" not in body and "max_completion_tokens" not in body
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "0"},
                json={
                    "usage": {"cost": 0, "prompt_tokens": 0, "completion_tokens": 0},
                },
            )
        content = "invalid" if len(calls) == 2 else "{}"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"cost": "0.005", "prompt_tokens": 8, "completion_tokens": 2},
            },
        )

    async def generate():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await OpenAICompatibleGenerator(
                client, record_usage=usage.record
            ).generate(
                system_prompt="Author",
                user_prompt="Generate",
                response_model=ScaleSpec,
                settings=model_settings,
            )

    assert asyncio.run(generate()) == ScaleSpec()
    assert usage.calls == len(calls) == 3
    assert usage.prompt_tokens == 16
    assert usage.completion_tokens == 4
    assert usage.average_cost(1) == "0.010"


@pytest.mark.parametrize("metadata", [None, {}, {"cost": "NaN"}, {"cost": -1}])
def test_missing_or_invalid_pricing_keeps_generation_available(
    model_settings, metadata
):
    import httpx
    from agent_world_studio.llm.client import OpenAICompatibleGenerator
    from agent_world_studio.llm.usage import Usage
    from agent_world_studio.models import ScaleSpec

    usage = Usage()

    def respond(request):
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "{}"}}], "usage": metadata}
        )

    async def generate():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            generator = OpenAICompatibleGenerator(client, record_usage=usage.record)
            for _ in range(2):
                assert (
                    await generator.generate(
                        system_prompt="Author",
                        user_prompt="Generate",
                        response_model=ScaleSpec,
                        settings=model_settings,
                    )
                    == ScaleSpec()
                )

    asyncio.run(generate())
    assert usage.calls == 2
    assert usage.cost_usd is None
    assert usage.average_cost(2) is None


def test_total_only_usage_survives_aggregation_without_inventing_a_breakdown():
    from agent_world_studio.llm.usage import Usage

    usage = Usage()
    usage.record({"total_tokens": 15, "cost": 0})
    usage.record({"prompt_tokens": 8, "completion_tokens": 2})
    restored = Usage.model_validate_json(usage.model_dump_json())
    assert restored.total_tokens == 25
    assert (
        restored.prompt_tokens
        is restored.completion_tokens
        is restored.cost_usd
        is None
    )
    restored.record(None)
    assert restored.total_tokens is None


def test_malformed_completion_exhausts_only_the_validation_budget(model_settings):
    import httpx
    from agent_world_studio.llm.client import (
        InvalidModelResponse,
        OpenAICompatibleGenerator,
    )
    from agent_world_studio.models import ScaleSpec

    messages = []
    answers = ['{"employees":', "[]", '{"employees": 1,}']

    def respond(request):
        messages.append(json.loads(request.content)["messages"])
        answer = answers[len(messages) - 1]
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})

    async def generate():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await OpenAICompatibleGenerator(client).generate(
                system_prompt="Author",
                user_prompt="Generate",
                response_model=ScaleSpec,
                settings=model_settings,
            )

    with pytest.raises(InvalidModelResponse, match="after 3 attempts") as error:
        asyncio.run(generate())
    assert len(messages) == 3
    assert "malformed JSON" in messages[1][-1]["content"]
    assert [m["content"] for m in messages[2] if m["role"] == "assistant"] == answers[
        :2
    ]
    assert "Invalid JSON" in str(error.value)


@pytest.mark.parametrize(
    ("status", "kind"), [(502, "upstream_error"), (504, "timeout_error")]
)
def test_infrastructure_failure_retries_without_repair(model_settings, status, kind):
    import httpx
    from agent_world_studio.llm.client import (
        GenerationError,
        InvalidModelResponse,
        OpenAICompatibleGenerator,
    )
    from agent_world_studio.models import ScaleSpec

    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            status,
            headers={"Retry-After": "0"},
            json={"error": {"type": kind, "message": "private data"}},
        )

    async def generate():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await OpenAICompatibleGenerator(client).generate(
                system_prompt="Author",
                user_prompt="Generate",
                response_model=ScaleSpec,
                settings=model_settings,
            )

    with pytest.raises(GenerationError, match=f"HTTP {status} .*{kind}") as error:
        asyncio.run(generate())
    assert not isinstance(error.value, InvalidModelResponse)
    assert "private data" not in str(error.value)
    assert requests == [requests[0]] * 3
