from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from agent_world_studio.generation.state.applications import build_evidence
from agent_world_studio.generation.state.company_data import (
    CompanyData,
    CompanyDataRequest,
)
from agent_world_studio.models import (
    DomainModel,
    ResolvedProviderConfig,
    ScaleSpec,
    ServiceSpec,
    ServicesSpec,
)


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


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Review sc07/ar02.", "Unresolved local record key 'sc07'"),
        ("[[record:quotes:missing]]", "Unknown record placeholder"),
        ("[[record:mara]]", "Ambiguous record placeholder"),
        ("[[record:quotes:sc07]", "complete"),
    ],
)
def test_shared_message_rejects_unresolved_record_keys(
    proposal, request_data, text, reason
):
    proposal["records"]["quotes"] = {
        "sc07": {"buyer": "mara", "seats": 25},
        "mara": {"buyer": "mara", "seats": 30},
    }
    proposal["events"][0]["text"] = text
    with pytest.raises(ValidationError, match=reason):
        CompanyData.model_validate(proposal, context=request_data)


@pytest.mark.provider
def test_shared_record_placeholders_are_readable_through_mail_and_slack(
    proposal, request_data
):
    pytest.importorskip("automationbench")
    from agent_world_studio.app_providers import get_provider

    proposal["records"]["quotes"]["sc07"] = {"buyer": "mara", "seats": 50}
    proposal["events"][0]["subject"] = "Berlin quote [[record:quotes:sc07]]"
    proposal["events"][0]["text"] = "Mara [[record:contacts:mara]] · EXT-sc07"
    proposal["events"][2]["text"] = "Review [[record:quotes:sc07]] for Berlin."
    background = CompanyData.model_validate(proposal, context=request_data).background
    quote = background.domain_rows["quotes"][1]
    provider = get_provider("automationbench")
    services = ServicesSpec(
        services=[
            ServiceSpec(
                id=app, category=app, app=app, provider=provider.id, purpose=app
            )
            for app in sorted(request_data.apps)
        ]
    )
    seed, _ = build_evidence(
        provider.id, services, [], {}, {}, "case", background=background
    )
    config = ResolvedProviderConfig(provider=provider.id, version=provider.version)
    with closing(provider.create(config, services.services, seed)) as session:
        email = session.execute(
            "gmail_get_email_by_id", {"message_id": background.events[0].id}
        )
        assert email.success
        message = email.payload["message"]
        assert message["subject"] == f"Berlin quote {quote['id']}"
        assert message["body_plain"] == f"Mara {quote['buyer']} · EXT-sc07"
        history = session.execute(
            "slack_get_channel_messages",
            {"channel": seed["slack"]["messages"][0]["channel_id"]},
        )
        assert history.success
        assert f"Review {quote['id']} for Berlin." in {
            post["text"] for post in history.payload["messages"]
        }


def test_advance_booking_claims_are_checked_against_capture_not_pickup():
    from agent_world_studio.scenarios import WorldBackground

    request = CompanyDataRequest(
        "b" * 64,
        DomainModel.model_validate(
            {
                "entities": {
                    "trips": {
                        "fields": {
                            "receipt": {"type": "string", "required": True},
                            "pickup_time": {"type": "string", "required": True},
                        }
                    }
                }
            }
        ),
        ScaleSpec(customers=0, employees=0, events=2),
        {"gmail"},
        datetime(2025, 2, 1, tzinfo=UTC),
        datetime(2025, 4, 10, tzinfo=UTC),
    )
    trip = {"entity": "trips", "record_id": "booking"}
    charge = {**trip, "event_type": "cancellation_fee_capture"}
    pickup = "2025-04-09T16:20:00Z"
    message = {"app": "gmail", "thread": "dispute", "subject": "LR-5584"}
    rider, staff = "rider@example.test", "dispatch@example.test"
    data = {
        "customers": [],
        "employees": [],
        "records": {
            "trips": {"booking": {"receipt": "LR-5584", "pickup_time": pickup}}
        },
        "business_events": [
            {
                **trip,
                "id": "cancel",
                "kind": "cancellation",
                "at": "2025-02-28T21:00:00Z",
                "actor": "driver",
            },
            {
                **trip,
                "id": "charge",
                "kind": "cancellation_fee_capture",
                "at": "2025-03-01T00:10:00+03:00",
                "actor": "billing",
                "prerequisites": ["cancel"],
            },
            {
                **trip,
                "id": "pickup",
                "kind": "scheduled_pickup",
                "at": pickup,
                "actor": "dispatch",
            },
        ],
        "events": [
            {
                **message,
                "at": "2025-03-01T10:00:00Z",
                "sender": rider,
                "recipient": staff,
                "text": "I dispute the fee.",
                "claims": [{**charge, "kind": "allegation"}],
            },
            {
                **message,
                "at": "2025-03-01T11:00:00Z",
                "sender": staff,
                "recipient": rider,
                "text": "The fee was captured for your April booking.",
                "claims": [{**charge, "kind": "confirmation", "event_id": "charge"}],
            },
        ],
    }
    background = CompanyData.model_validate(data, context=request).background
    saved = WorldBackground.model_validate_json(background.model_dump_json())
    complaint, reply = saved.events
    assert reply.parent_id == complaint.id
    assert reply.claims[0].record_id == saved.domain_rows["trips"][0]["id"]
    assert reply.claims[0].event_id == saved.business_events[1].id != "charge"
    assert saved.business_events[1].at == datetime(2025, 2, 28, 21, 10, tzinfo=UTC)

    saved.business_events[1].at = datetime(2025, 4, 1, tzinfo=UTC)
    with pytest.raises(ValidationError, match="confirmation.*conflicts.*2025-04-01"):
        WorldBackground.model_validate_json(saved.model_dump_json())
    data["business_events"][1]["at"] = "2025-04-01T00:00:00Z"
    with pytest.raises(ValidationError, match="confirmation.*conflicts"):
        CompanyData.model_validate(data, context=request)
    data["business_events"].pop(1)
    with pytest.raises(ValidationError, match="lacks a timestamped business event"):
        CompanyData.model_validate(data, context=request)
    data["events"][1].update(
        text="Your scheduled pickup is in April.",
        claims=[
            {
                **trip,
                "event_type": "scheduled_pickup",
                "kind": "reminder",
                "event_id": "pickup",
            }
        ],
    )
    CompanyData.model_validate(data, context=request)
    data["events"][1]["at"] = "2025-03-01T09:59:59Z"
    with pytest.raises(ValidationError, match="earlier parent"):
        CompanyData.model_validate(data, context=request)
