"""Exercise the provider fields assumed by planning and consumed in scenario replay."""

import json
from contextlib import closing
from pathlib import Path

import pytest

from agent_world_studio.app_providers import get_provider, list_providers
from agent_world_studio.app_providers.contracts import ToolSuccess
from agent_world_studio.generation.tasks.capabilities import ToolCapabilities
from agent_world_studio.models import (
    ProviderToolSpec,
    ResolvedProviderConfig,
    ServiceSpec,
)

pytestmark = pytest.mark.provider


@pytest.mark.parametrize(
    "provider_id",
    ["automationbench", pytest.param("env0", marks=pytest.mark.subprocess_provider)],
)
def test_evidence_fields_in_real_approved_tool_results(provider_id):
    if not any(p.id == provider_id and p.available for p in list_providers()):
        pytest.skip(f"Install the {provider_id} extra")
    from agent_world_studio.generation.state.applications import observed_evidence

    provider = get_provider(provider_id)
    fixture_path = Path(__file__).parents[1] / f"fixtures/{provider_id}_seed.json"
    fixture = json.loads(fixture_path.read_bytes())
    all_apps = ["gmail", "slack"]
    services = [
        ServiceSpec(id=app, category=app, provider=provider_id, app=app, purpose=app)
        for app in all_apps
    ]
    cfg = ResolvedProviderConfig(provider=provider_id, version=provider.version)
    seed = {app: fixture[app] for app in provider.seed_schema(all_apps)["properties"]}
    with closing(provider.create(cfg, services, seed)) as session:
        catalog = [
            ProviderToolSpec(
                id=tool.name,
                native_name=tool.name,
                source="provider",
                service_id=tool.app_id,
                parameters=tool.parameters,
                description=tool.description,
                returns=tool.returns,
            )
            for tool in session.tools()
        ]
        capabilities = ToolCapabilities(catalog)
        expected = {
            "gmail": {
                "content": "Can you confirm the delivery window?",
                "sender": "maya@example.test",
            },
            "slack": {"content": "Shipment ATL-17 needs a delivery confirmation."},
        }
        args = {
            "gmail": {"message_id": "aa00000000000001"},
            "slack": {"channel": "CATL00001"},
        }
        for app in all_apps:
            reads = capabilities.read_evidence(app)
            assert reads
            for tool_id in reads:
                result = session.execute(tool_id, args[app])
                assert isinstance(result, ToolSuccess), result
                assert (
                    observed_evidence(provider_id, app, result.payload) == expected[app]
                )
        assert capabilities.send_email("gmail") == ["gmail_send_email"]
