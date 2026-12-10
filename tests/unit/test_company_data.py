from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from agent_world_studio.generation.state.applications import build_evidence
from agent_world_studio.generation.state.company_data import (
    CompanyData,
    CompanyDataRequest,
)
from agent_world_studio.models import DomainModel, ScaleSpec, ServiceSpec, ServicesSpec


@pytest.fixture
def request_data():
    end = datetime(2025, 4, 10, 9, 30, tzinfo=UTC)
    domain = DomainModel.model_validate(
        {
            "entities": {
                "contacts": {
                    "population_role": "customers",
                    "fields": {"email": {"type": "string", "required": True}},
                },
                "quotes": {
                    "fields": {
                        "buyer": {
                            "type": "reference",
                            "target": "contacts",
                            "required": True,
                        },
                        "seats": {"type": "integer", "required": True},
                    }
                },
            }
        }
    )
    return CompanyDataRequest(
        "a" * 64,
        domain,
        ScaleSpec(customers=1, employees=1, events=4),
        {"gmail", "slack"},
        end - timedelta(days=30),
        end,
    )


@pytest.fixture
def proposal():
    buyer = "mara@example.test"
    rep = "sam@example.test"
    mailbox = "dispatch@example.test"
    return {
        "customers": [
            {"key": "mara", "first_name": "Mara", "last_name": "Lee", "email": buyer}
        ],
        "employees": [
            {"key": "sam", "first_name": "Sam", "last_name": "Cho", "email": rep}
        ],
        "records": {
            "contacts": {"mara": {}},
            "quotes": {"berlin": {"buyer": "mara", "seats": 25}},
        },
        "events": [
            {
                "app": "gmail",
                "at": "2025-04-07T12:00:00+02:00",
                "sender": buyer,
                "recipient": mailbox,
                "thread": "berlin",
                "subject": "Berlin",
                "text": "Could you price 25 seats?",
            },
            {
                "app": "gmail",
                "at": "2025-04-07T12:15:00+02:00",
                "sender": mailbox,
                "recipient": buyer,
                "thread": "berlin",
                "subject": "Berlin",
                "text": "Yes, I will send the quote.",
            },
            {
                "app": "slack",
                "at": "2025-04-07T12:20:00+02:00",
                "sender": mailbox,
                "recipient": rep,
                "thread": "deal-review",
                "subject": "Deal review",
                "text": "Ready for review.",
            },
            {
                "app": "slack",
                "at": "2025-04-07T12:25:00+02:00",
                "sender": rep,
                "recipient": mailbox,
                "thread": "deal-review",
                "subject": "Deal review",
                "text": "I will review it.",
            },
        ],
    }


@pytest.mark.parametrize("provider", ["automationbench", "env0"])
def test_company_people_records_and_conversations_share_identities(
    provider, proposal, request_data
):
    baseline = CompanyData.model_validate(proposal, context=request_data).background
    buyer = baseline.customers[0]
    assert baseline.domain_rows["contacts"] == [{"id": buyer.id, "email": buyer.email}]
    assert baseline.domain_rows["quotes"][0]["buyer"] == buyer.id

    services = ServicesSpec(
        services=[
            ServiceSpec(id=app, category=app, app=app, provider=provider, purpose=app)
            for app in sorted(request_data.apps)
        ]
    )
    seed, _ = build_evidence(
        provider,
        services,
        [],
        {},
        {},
        "case",
        background=baseline,
        clock=baseline.as_of,
    )
    if provider == "automationbench":
        messages = seed["gmail"]["messages"]
        assert (
            messages[0]["date"]
            == messages[0]["internal_date"]
            == "2025-04-07T10:00:00Z"
        )
        assert messages[1]["to"] == [buyer.email]
        assert messages[0]["thread_id"] == messages[1]["thread_id"]
        posts = seed["slack"]["messages"]
    else:
        mailbox = seed["gmail"]["users"]["default"]
        messages = mailbox["messages"]
        assert len(mailbox["threads"]) == 1
        assert messages[0]["internalDate"] == "2025-04-07T10:00:00"
        assert messages[1]["to"] == buyer.email
        assert messages[0]["threadId"] == messages[1]["threadId"]
        posts = seed["slack"]["workspaces"]["workspace_001"]["messages"]
    assert [m["id"] for m in messages] == [e.id for e in baseline.events[:2]]
    assert posts[0]["ts"] == posts[1]["thread_ts"]
    assert posts[1]["user_id"] == baseline.employees[0].id


@pytest.mark.parametrize(
    "mistake", ["count", "reference", "future", "precision", "person", "thread"]
)
def test_invalid_company_data_is_rejected_before_persistence(
    proposal, request_data, mistake
):
    if mistake == "count":
        proposal["events"].pop()
    elif mistake == "reference":
        proposal["records"]["quotes"]["berlin"]["buyer"] = "unknown"
    elif mistake == "future":
        proposal["events"][0]["at"] = "2025-05-01T09:00:00Z"
    elif mistake == "precision":
        proposal["events"][0]["at"] = "2025-04-07T09:00:00.000001Z"
    elif mistake == "person":
        proposal["records"]["contacts"]["mara"]["email"] = "sam@example.test"
    else:
        proposal["events"][-1]["recipient"] = "other@example.test"
    with pytest.raises(ValidationError):
        CompanyData.model_validate(proposal, context=request_data)


@pytest.mark.parametrize(
    "mistake", ["app", "time", "identity", "missing_table", "foreign_key"]
)
def test_reusing_company_data_checks_the_world_contract(
    proposal, request_data, mistake
):
    baseline = CompanyData.model_validate(proposal, context=request_data).background
    match mistake:
        case "app":
            request_data.apps.remove("slack")
        case "time":
            baseline.events[0].at = request_data.start - timedelta(seconds=1)
        case "identity":
            baseline.domain_rows["contacts"][0]["email"] = "other@example.test"
        case "missing_table":
            del baseline.domain_rows["quotes"]
        case "foreign_key":
            baseline.domain_rows["quotes"][0]["buyer"] = "missing"
    with pytest.raises(ValueError):
        request_data.validate_saved(baseline)
