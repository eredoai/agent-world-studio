import asyncio
import json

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
    responses = iter(
        ("broken JSON", incomplete, json.dumps({"tools": [handling, contact]}))
    )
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
