import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from agent_world_studio.llm.budget import (
    BudgetError,
    BudgetTransport,
    create_budget,
    spending_report,
)
from agent_world_studio.llm.client import OpenAICompatibleGenerator
from agent_world_studio.models import ModelSettings, ScaleSpec


@pytest.fixture
def ledger(tmp_path):
    path = tmp_path / "budget.sqlite"
    create_budget(
        path,
        total_usd=Decimal("0.03"),
        scenario_usd=Decimal("0.03"),
        request_usd=Decimal("0.01"),
        max_requests=4,
        max_tokens=256,
    )
    return path


async def generate(ledger, handler):
    settings = ModelSettings(
        model="fixture",
        base_url="https://model.example.test/v1",
        api_key_env="STUDIO_BUDGET_TEST_KEY",
        temperature=0,
    )
    transport = BudgetTransport(ledger, "generation", httpx.MockTransport(handler))
    async with httpx.AsyncClient(transport=transport) as client:
        return await OpenAICompatibleGenerator(client, require_key=False).generate(
            system_prompt="secret system",
            user_prompt="private prompt",
            response_model=ScaleSpec,
            settings=settings,
        )


def completion(content="{}", cost="0.005"):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}}],
            "usage": {
                "cost": cost,
                "prompt_tokens": 8,
                "completion_tokens": 2,
                "prompt_tokens_details": {"cached_tokens": 3},
            },
        },
    )


def test_repair_transient_retry_and_restart_share_reservations(ledger):
    requests = []

    def respond(request):
        body = json.loads(request.content)
        assert body["max_tokens"] == 256
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return completion("wrong" if len(requests) == 2 else "{}")

    assert asyncio.run(generate(ledger, respond)) == ScaleSpec()
    report = spending_report(ledger)
    assert report["available_usd"] == "0.01"
    measured, unknown = report["calls"]
    assert measured == dict(
        stage="ScaleSpec",
        count=2,
        state="measured",
        usd="0.01",
        prompt_tokens=16,
        completion_tokens=4,
        cached_tokens=6,
    )
    assert (unknown["count"], unknown["usd"]) == (1, "0.01")
    assert asyncio.run(generate(ledger, respond)) == ScaleSpec()
    with pytest.raises(BudgetError, match="remaining"):
        asyncio.run(generate(ledger, respond))
    assert len(requests) == 4
    assert b"private prompt" not in ledger.read_bytes()
    assert b"secret system" not in ledger.read_bytes()


def test_parallel_clients_cannot_spend_outstanding_reservations(ledger):
    async def exercise():
        pending, release = asyncio.Event(), asyncio.Event()
        calls = 0

        async def respond(request):
            nonlocal calls
            calls += 1
            if calls == 3:
                pending.set()
            await release.wait()
            return completion(cost="0.01")

        jobs = [asyncio.create_task(generate(ledger, respond)) for _ in range(3)]
        await asyncio.wait_for(pending.wait(), 2)
        assert spending_report(ledger)["calls"][0]["state"] == "reserved"
        with pytest.raises(BudgetError, match="remaining"):
            await asyncio.wait_for(generate(ledger, respond), 2)
        release.set()
        assert await asyncio.gather(*jobs) == [ScaleSpec()] * 3
        assert calls == 3

    asyncio.run(exercise())
    assert spending_report(ledger)["available_usd"] == "0"


@pytest.mark.parametrize("fault", ["no_usage", "overrun", "cancelled"])
def test_uncertain_billing_or_overspend_stops_subsequent_clients(ledger, fault):
    calls = []

    def respond(request):
        calls.append(request)
        if fault == "cancelled":
            raise asyncio.CancelledError
        if fault == "no_usage":
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "{}"}}]}
            )
        return completion(cost="0.0100000001")

    with pytest.raises(asyncio.CancelledError if fault == "cancelled" else BudgetError):
        asyncio.run(generate(ledger, respond))
    report = spending_report(ledger)
    assert report["stopped"]
    assert report["available_usd"] == ("0.019999999" if fault == "overrun" else "0.02")
    with pytest.raises(BudgetError):
        asyncio.run(generate(ledger, respond))
    assert len(calls) == 1
