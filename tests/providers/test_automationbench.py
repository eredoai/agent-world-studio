from contextlib import closing
from importlib.util import find_spec

import pytest
from pydantic import ValidationError

from agent_world_studio.app_providers import get_provider
from agent_world_studio.app_providers.contracts import (
    AppProvider,
    ProviderSession,
    ToolFailure,
    ToolSuccess,
)
from agent_world_studio.models import JsonObject, ResolvedProviderConfig, ServiceSpec

pytestmark = pytest.mark.provider
if find_spec("automationbench") is None:
    pytest.skip(
        "Install the automationbench extra to run the provider tests",
        allow_module_level=True,
    )

APP_CATEGORIES = {"gmail": "email", "slack": "team_messaging", "hubspot": "crm"}
GMAIL_ID = "aa00000000000001"
CONTACT_ID = "1000000017"
CONTACT_EMAIL = "maya@example.test"


@pytest.fixture(scope="module")
def provider() -> AppProvider:
    return get_provider("automationbench")


@pytest.fixture
def config(provider: AppProvider) -> ResolvedProviderConfig:
    return ResolvedProviderConfig(provider=provider.id, version=provider.version)


@pytest.fixture
def services(provider: AppProvider) -> list[ServiceSpec]:
    return [
        ServiceSpec(
            id=app_id,
            category=category,
            provider=provider.id,
            app=app_id,
            purpose=category,
        )
        for app_id, category in APP_CATEGORIES.items()
    ]


def _call(session: ProviderSession, tool: str, args: JsonObject) -> JsonObject:
    result = session.execute(tool, args)
    assert isinstance(result, ToolSuccess), result
    assert isinstance(result.payload, dict)
    return result.payload


@pytest.fixture
def communication_session(provider, config, services):
    from agent_world_studio.generation.state.applications import build_evidence
    from agent_world_studio.models import ServicesSpec
    from agent_world_studio.scenarios import (
        BackgroundPerson,
        HistoricalEvent,
        WorldBackground,
    )

    owner = "dispatch@example.test"
    staff = "lee@example.test"
    history = [
        ("gmail", "question", CONTACT_EMAIL, owner, "shipping"),
        ("gmail", "answer", owner, CONTACT_EMAIL, "shipping"),
        ("gmail", "followup", CONTACT_EMAIL, owner, "shipping"),
        ("gmail", "notice", owner, staff, "dispatch"),
        ("gmail", "archive", staff, CONTACT_EMAIL, "coordination"),
        ("slack", "dispatch", staff, owner, "shipping"),
        ("slack", "first reply", owner, staff, "shipping"),
        ("slack", "other topic", owner, staff, "ops"),
        ("slack", "second reply", staff, owner, "shipping"),
    ]
    background = WorldBackground(
        format_version=2,
        world_revision="a" * 64,
        as_of="2025-04-10T11:00:00Z",
        customers=[],
        employees=[
            BackgroundPerson(id="ULEE", first_name="Lee", last_name="Park", email=staff)
        ],
        domain_rows={},
        events=[
            HistoricalEvent(
                id=f"msg{index}",
                app=app,
                sender=sender,
                recipient=recipient,
                thread_id=thread,
                channel="operations" if app == "slack" else None,
                at=f"2025-04-10T10:0{index}:00Z",
                subject=thread,
                text=text,
                employee_id=None,
                customer_id=None,
            )
            for index, (app, text, sender, recipient, thread) in enumerate(history)
        ],
    )
    seed, _ = build_evidence(
        provider.id,
        ServicesSpec(services=services),
        [],
        {},
        {},
        "mailbox",
        background=background,
        clock=background.as_of,
    )
    with closing(provider.create(config, services, seed)) as session:
        yield session


def test_dispatch_mailbox_distinguishes_answered_and_new_mail(communication_session):
    def search(query):
        messages = _call(communication_session, "gmail_list_emails", {"query": query})[
            "messages"
        ]
        return {m["body_plain"] for m in messages}

    assert search("label:INBOX is:read") == {"question"}
    assert search("label:SENT is:read") == {"answer", "notice"}
    assert search("label:UNREAD") == search("is:unread") == {"followup"}
    assert search("label:INBOX") == {"question", "followup"}
    assert search("is:read") == {"question", "answer", "notice", "archive"}


def test_slack_history_exposes_seeded_replies_and_reset(communication_session):
    def history():
        messages = _call(
            communication_session,
            "slack_list_channel_messages",
            {"channel": "operations"},
        )["messages"]
        return {m["text"]: m for m in messages}

    parents = history()
    assert set(parents) == {"dispatch", "other topic"}
    assert parents["other topic"].get("reply_count", 0) == 0
    parent = parents["dispatch"]
    assert parent["reply_count"] == 2
    thread = {"channel": parent["channel"], "thread_ts": parent["ts"]}
    replies = _call(communication_session, "slack_get_thread_replies", thread)[
        "messages"
    ]
    assert [m["text"] for m in replies] == ["first reply", "second reply"]
    _call(
        communication_session, "slack_send_channel_message", thread | {"text": "Done"}
    )
    assert history()["dispatch"]["reply_count"] == 3
    communication_session.reset()
    assert history() == parents


def test_discovers_apps_and_native_contracts(provider: AppProvider) -> None:
    apps = {app.app_id: app for app in provider.list_apps()}
    assert {"gmail", "slack", "hubspot", "google_drive", "google_sheets"} <= apps.keys()
    for app_id, app in apps.items():
        assert app.provider == provider.id
        assert app.capabilities.custom_seeding
        assert app.capabilities.tool_execution
        assert app.capabilities.state_inspection
        assert app.capabilities.reset
        assert app.capabilities.session_isolation
        assert app.tools and all(tool.app_id == app_id for tool in app.tools)

    assert "chatgpt_send_prompt" not in {tool.name for tool in apps["chatgpt"].tools}
    assert "linkedin_ads_create_audience" in {
        tool.name for tool in apps["linkedin_ads"].tools
    }
    gmail_read = next(
        tool for tool in apps["gmail"].tools if tool.name == "gmail_get_email_by_id"
    )
    assert gmail_read.parameters["required"] == ["message_id"]
    assert "format" in gmail_read.parameters["properties"]
    assert "world" not in gmail_read.parameters["properties"]

    schema = provider.seed_schema(["gmail", "slack"])
    assert set(schema["properties"]) == {"meta", "gmail", "slack"}


def test_discovered_drive_search_uses_selected_sheets_state(
    provider: AppProvider, config: ResolvedProviderConfig
) -> None:
    drive = ServiceSpec(
        id="files",
        category="files",
        provider=provider.id,
        app="google_drive",
        purpose="Find files",
    )
    sheets = ServiceSpec(
        id="reports",
        category="spreadsheets",
        provider=provider.id,
        app="google_sheets",
        purpose="Track shipments",
    )
    search = "google_drive_find_multiple_files"

    with closing(provider.create(config, [drive], {})) as session:
        assert search not in {tool.name for tool in session.tools()}
        assert set(session.state()) == {"google_drive", "meta"}

    with closing(provider.create(config, [drive, sheets], {})) as session:
        spreadsheet = _call(
            session, "google_sheets_create_spreadsheet", {"title": "Dispatch Report"}
        )["spreadsheet"]
        files = _call(session, search, {"title": "Dispatch Report"})["results"]
        assert files[0]["id"] == spreadsheet["id"]
        session.reset()
        assert _call(session, search, {"title": "Dispatch Report"})["results"] == []


def test_seeded_email_links_to_an_isolated_hubspot_contact(
    provider: AppProvider,
    config: ResolvedProviderConfig,
    services: list[ServiceSpec],
    automationbench_seed: JsonObject,
) -> None:
    with (
        closing(provider.create(config, services, automationbench_seed)) as first,
        closing(provider.create(config, services, automationbench_seed)) as second,
    ):
        baseline = first.state()
        email = _call(first, "gmail_get_email_by_id", {"message_id": GMAIL_ID})[
            "message"
        ]
        contact = _call(first, "hubspot_find_contact", {"email": email["from"]})[
            "contact"
        ]
        assert email["from"] == contact["email"] == CONTACT_EMAIL
        assert contact["id"] == CONTACT_ID
        assert contact["jobtitle"] == "Logistics Coordinator"

        _call(
            first,
            "hubspot_update_contact",
            {"contact_id": CONTACT_ID, "jobtitle": "Dispatch Lead"},
        )
        contact = _call(first, "hubspot_find_contact", {"email": CONTACT_EMAIL})[
            "contact"
        ]
        assert contact["jobtitle"] == "Dispatch Lead"
        assert first.state()["hubspot"]["contacts"][0]["jobtitle"] == "Dispatch Lead"
        assert second.state() == baseline
        first.reset()
        assert first.state() == baseline


def test_rejects_non_object_hubspot_properties_before_a_write(
    provider: AppProvider,
    config: ResolvedProviderConfig,
    services: list[ServiceSpec],
    automationbench_seed: JsonObject,
) -> None:
    with closing(provider.create(config, services, automationbench_seed)) as session:
        baseline = session.state()
        result = session.execute(
            "hubspot_update_contact",
            {
                "contact_id": CONTACT_ID,
                "jobtitle": "Rejected edit",
                "additional_properties_json": "[]",
            },
        )
        assert isinstance(result, ToolFailure)
        assert result.error.code == "invalid_arguments"
        assert "additional_properties_json" in result.error.message
        assert session.state() == baseline


def test_discards_native_write_on_validation_error(
    provider: AppProvider, config: ResolvedProviderConfig, services: list[ServiceSpec]
) -> None:
    seed = {"hubspot": {"tickets": [{"id": "T-1", "subject": "Original subject"}]}}
    with closing(provider.create(config, services, seed)) as session:
        baseline = session.state()
        result = session.execute(
            "hubspot_update_ticket",
            {"ticket_id": "T-1", "subject": "Rejected edit", "priority": "CRITICAL"},
        )
        assert isinstance(result, ToolFailure)
        assert result.error.code == "native_error"
        assert session.state() == baseline


def test_rejects_a_malformed_native_seed(
    provider: AppProvider,
    config: ResolvedProviderConfig,
    services: list[ServiceSpec],
    automationbench_seed: JsonObject,
) -> None:
    del automationbench_seed["slack"]["channels"][0]["name"]
    with pytest.raises(ValidationError, match=r"slack\.channels\.0\.name"):
        provider.create(config, services, automationbench_seed)

    with closing(provider.create(config, services, {})) as session:
        assert _call(session, "hubspot_get_all_contacts", {})["contacts"] == []


def test_rejects_stale_provider_revision(
    provider: AppProvider, config: ResolvedProviderConfig, services: list[ServiceSpec]
) -> None:
    stale_revision = config.model_copy(update={"version": "outdated"})
    with pytest.raises(ValueError, match="outdated"):
        provider.create(stale_revision, services, {})
