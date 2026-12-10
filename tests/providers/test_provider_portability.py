import json
from contextlib import closing
from pathlib import Path

import pytest

from agent_world_studio.app_providers import (
    ProviderUnavailable,
    get_provider,
    list_providers,
)
from agent_world_studio.app_providers.contracts import (
    AppProvider,
    ProviderSession,
    ProviderSessionClosed,
    ToolFailure,
    ToolSuccess,
)
from agent_world_studio.models import JsonObject, ResolvedProviderConfig, ServiceSpec

pytestmark = pytest.mark.provider

APPS = {"gmail": "email", "slack": "team_messaging"}
FIXTURES = Path(__file__).parents[1] / "fixtures"
EMAIL_ID = "aa00000000000001"
CHANNEL_ID = "CATL00001"
DELIVERY_SUBJECT = "Delivery window confirmed"
DELIVERY_MESSAGE = "Shipment ATL-17 delivery confirmed."


@pytest.mark.parametrize(
    ("provider_id", "package", "module"),
    [
        ("automationbench", "automation-bench", "automationbench"),
        ("env0", "mock-gmail", "mock_gmail"),
        ("env0", "mock-slack", "mock_slack"),
    ],
)
def test_offline_distribution_matches_only_the_pinned_simulator(
    provider_id, package, module, tmp_path, monkeypatch
):
    from importlib.metadata import distribution
    from shutil import copytree, ignore_patterns

    if not any(p.available and p.id == provider_id for p in list_providers()):
        pytest.skip(f"Install the {provider_id} extra")
    expected = get_provider(provider_id).version
    installed = distribution(package)
    copytree(
        installed.locate_file(module),
        tmp_path / module,
        ignore=ignore_patterns("__pycache__"),
    )
    metadata = tmp_path / f"{package.replace('-', '_')}-{installed.version}.dist-info"
    metadata.mkdir()
    for name in ("METADATA", "WHEEL", "entry_points.txt"):
        (metadata / name).write_text(installed.read_text(name))
    monkeypatch.syspath_prepend(str(tmp_path))

    assert get_provider(provider_id).version == expected
    origin = metadata / "direct_url.json"
    origin.write_text(json.dumps({"vcs_info": {"commit_id": "0" * 40}}))
    with pytest.raises(ProviderUnavailable, match="installed Git revision"):
        get_provider(provider_id)
    origin.unlink()
    with (tmp_path / module / "__init__.py").open("a") as source:
        source.write("\n# changed distribution\n")
    with pytest.raises(ProviderUnavailable, match="differ from the pinned wheel"):
        get_provider(provider_id)


@pytest.fixture(
    params=[
        "automationbench",
        pytest.param("env0", marks=pytest.mark.subprocess_provider),
    ]
)
def provider(request: pytest.FixtureRequest) -> AppProvider:
    provider_id = request.param
    if not any(info.id == provider_id and info.available for info in list_providers()):
        pytest.skip(f"Install the {provider_id} extra")
    return get_provider(provider_id)


def _call(session: ProviderSession, tool: str, args: JsonObject) -> JsonObject:
    result = session.execute(tool, args)
    assert isinstance(result, ToolSuccess), result
    assert isinstance(result.payload, dict)
    return result.payload


def _subject(email: JsonObject) -> str:
    if "message" in email:
        return email["message"]["subject"]
    return next(
        header["value"]
        for header in email["payload"]["headers"]
        if header["name"] == "Subject"
    )


def test_gmail_and_slack_behavior_is_portable(provider: AppProvider) -> None:
    discovered = {app.app_id: app for app in provider.list_apps()}
    services = [
        ServiceSpec(
            id=app, category=category, provider=provider.id, app=app, purpose=category
        )
        for app, category in APPS.items()
    ]
    for service in services:
        app = discovered[service.app]
        assert app.capabilities.custom_seeding and app.capabilities.tool_execution
        assert (
            app.capabilities.state_inspection
            and app.capabilities.reset
            and app.capabilities.session_isolation
        )

    config = ResolvedProviderConfig(provider=provider.id, version=provider.version)
    fixture = json.loads((FIXTURES / f"{provider.id}_seed.json").read_text())
    schema = provider.seed_schema(list(APPS))
    seed = {name: fixture[name] for name in schema["properties"]}
    with (
        closing(provider.create(config, services, seed)) as first,
        closing(provider.create(config, services, seed)) as second,
    ):
        baseline = first.state()
        assert second.state() == baseline
        assert {tool.app_id for tool in first.tools()} == set(APPS)
        email = _call(first, "gmail_get_email_by_id", {"message_id": EMAIL_ID})
        history = _call(first, "slack_list_channel_messages", {"channel": CHANNEL_ID})
        assert _subject(email) == "Shipment ATL-17"
        assert len(history["messages"]) == 1
        assert _subject(email) in history["messages"][0]["text"]

        sent = _call(
            first,
            "gmail_send_email",
            {
                "to": "maya@example.test",
                "subject": DELIVERY_SUBJECT,
                "body": "Shipment arrives at noon.",
            },
        )
        message_id = (sent["message"] if "message" in sent else sent)["id"]
        posted = _call(
            first,
            "slack_send_channel_message",
            {"channel": CHANNEL_ID, "text": DELIVERY_MESSAGE},
        )
        assert (
            _subject(_call(first, "gmail_get_email_by_id", {"message_id": message_id}))
            == DELIVERY_SUBJECT
        )
        history = _call(first, "slack_list_channel_messages", {"channel": CHANNEL_ID})
        assert len(history["messages"]) == 2
        assert any(
            item["ts"] == posted["ts"] and item["text"] == DELIVERY_MESSAGE
            for item in history["messages"]
        )

        mutated = first.state()
        assert (
            mutated["gmail"] != baseline["gmail"]
            and mutated["slack"] != baseline["slack"]
        )
        assert isinstance(
            second.execute("gmail_get_email_by_id", {"message_id": message_id}),
            ToolFailure,
        )
        assert second.state() == baseline
        first.reset()
        assert first.state() == baseline
        first.close()
        first.close()
        with pytest.raises(ProviderSessionClosed):
            first.state()
        assert second.state() == baseline


def test_provider_only_exposes_selected_apps(provider: AppProvider) -> None:
    config = ResolvedProviderConfig(provider=provider.id, version=provider.version)
    gmail = ServiceSpec(
        id="email",
        category="email",
        provider=provider.id,
        app="gmail",
        purpose="Dispatch email",
    )
    with pytest.raises(ValueError, match="slack"):
        provider.create(config, [gmail], {"slack": {}})

    with closing(provider.create(config, [gmail], {})) as session:
        assert {tool.app_id for tool in session.tools()} == {"gmail"}
        result = _call(session, "gmail_list_emails", {})
        assert result.get("messages", []) == []
        assert "slack" not in session.state()
        unselected = session.execute("slack_list_channels", {})
        assert (
            isinstance(unselected, ToolFailure)
            and unselected.error.code == "unknown_tool"
        )


@pytest.mark.parametrize(
    "failure", ["timeout", "server", "rejected", "empty_rejection"]
)
def test_env0_distinguishes_infrastructure_from_native_rejections(failure: str) -> None:
    from contextlib import ExitStack
    import httpx
    from agent_world_studio.app_providers.contracts import ProviderInfrastructureError
    from agent_world_studio.app_providers.env0 import _Env0Session

    def respond(request: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            raise httpx.ReadTimeout("simulator unavailable", request=request)
        if failure == "empty_rejection":
            return httpx.Response(400)
        return httpx.Response(
            503 if failure == "server" else 400, json={"error": "rejected"}
        )

    with ExitStack() as resources:
        client = resources.enter_context(
            httpx.Client(base_url="http://env0", transport=httpx.MockTransport(respond))
        )
        session = _Env0Session({"gmail": client}, resources)
        if failure in {"rejected", "empty_rejection"}:
            result = session.execute("gmail_list_emails", {})
            assert isinstance(result, ToolFailure)
            assert result.error.code == "native_error"
            if failure == "empty_rejection":
                assert (
                    result.error.message == "env0 gmail_list_emails returned HTTP 400"
                )
        else:
            with pytest.raises(ProviderInfrastructureError):
                session.execute("gmail_list_emails", {})
        with pytest.raises(ProviderInfrastructureError):
            session.state()
        with pytest.raises(ProviderInfrastructureError):
            session.reset()
        with pytest.raises(ProviderSessionClosed):
            session.state()


@pytest.mark.parametrize(
    "body",
    [
        b"not JSON",
        b"[]",
        b'{"ok":false}',
        b'{"ok":false,"error":" "}',
        b'{"ok":"false"}',
    ],
)
def test_env0_classifies_malformed_tool_replies_as_infrastructure_errors(body):
    from contextlib import ExitStack
    import httpx
    from agent_world_studio.app_providers.contracts import ProviderInfrastructureError
    from agent_world_studio.app_providers.env0 import _Env0Session

    replies = iter([body, b'{"ok":false,"error":"channel_not_found"}'])
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=next(replies))
    )
    with ExitStack() as resources:
        client = resources.enter_context(
            httpx.Client(base_url="http://env0", transport=transport)
        )
        session = _Env0Session({"slack": client}, resources)
        with pytest.raises(ProviderInfrastructureError, match="slack_list_channels"):
            session.execute("slack_list_channels", {})
        rejected = session.execute("slack_list_channels", {})
        assert isinstance(rejected, ToolFailure)
        assert (rejected.error.code, rejected.error.message) == (
            "native_error",
            "channel_not_found",
        )
