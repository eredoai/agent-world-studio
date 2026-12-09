import asyncio
import json
import sqlite3
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path

import pytest

from agent_world_studio import load_world
from agent_world_studio.app_providers.contracts import (
    ProviderSessionClosed,
    ToolFailure,
    ToolSuccess,
)
from agent_world_studio.models import (
    JsonObject,
    ToolCatalog,
    ValidationReport,
    WorldManifest,
)
from agent_world_studio.runtime.domain_store import DomainRows
from agent_world_studio.runtime.session import WorldSessionClosed
from agent_world_studio.runtime.world import world_revision

pytestmark = pytest.mark.provider
if find_spec("automationbench") is None:
    pytest.skip("Install the automationbench extra", allow_module_level=True)

EMAIL_ID = "aa00000000000001"


@pytest.fixture
def domain_seed() -> DomainRows:
    return {
        "orders": [{"id": "O81", "customer_id": "C17", "status": "paid"}],
        "customers": [{"id": "C17", "name": "Sam Lee"}],
    }


@pytest.fixture
def provider_seed(automationbench_seed: JsonObject) -> JsonObject:
    return {name: automationbench_seed[name] for name in ("meta", "gmail", "slack")}


def test_world_sessions_read_write_reset_and_isolate_both_stores(
    atlas_world_dir: Path,
    domain_seed: DomainRows,
    provider_seed: JsonObject,
) -> None:
    world = load_world(atlas_world_dir)
    with (
        world.open_session(
            domain_seed=domain_seed, provider_seed=provider_seed
        ) as first,
        world.open_session(
            domain_seed=domain_seed, provider_seed=provider_seed
        ) as second,
    ):
        baseline = first.state()
        assert first.execute("orders.get", {"id": "O81"}) == ToolSuccess(
            payload={"id": "O81", "status": "paid"}
        )
        read = first.execute("company_email.get", {"message_id": EMAIL_ID})
        assert (
            isinstance(read, ToolSuccess)
            and read.payload["message"]["subject"] == "Shipment ATL-17"
        )
        assert first.execute(
            "orders.update_note", {"id": "O81", "changes": {"note": "Confirmed"}}
        ) == (ToolSuccess(payload={"id": "O81", "note": "Confirmed"}))
        sent = first.execute(
            "company_email.send",
            {
                "to": "maya@example.test",
                "subject": "Confirmed",
                "body": "Shipment arrives at noon.",
            },
        )
        assert isinstance(sent, ToolSuccess)
        updated = first.state()
        assert updated["domain"]["orders"][0]["note"] == "Confirmed"
        assert any(
            message["id"] == sent.payload["message"]["id"]
            for message in updated["provider"]["gmail"]["messages"]
        )
        assert second.state() == baseline

        unapproved = first.execute(
            "company_chat.slack_list_channel_messages", {"channel": "CATL00001"}
        )
        assert (
            isinstance(unapproved, ToolFailure)
            and unapproved.error.code == "unknown_tool"
        )
        domain_seed["orders"][0]["status"] = "shipped"
        first.reset()
        assert first.state() == baseline
    first.close()
    with pytest.raises(WorldSessionClosed):
        first.state()


def test_reset_failure_closes_the_database_and_application_session(
    atlas_world_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = load_world(atlas_world_dir).open_session()
    db, apps = session._db, session._apps
    assert db is not None

    def fail_reset() -> None:
        raise RuntimeError("simulator reset failed")

    with session:
        monkeypatch.setattr(apps, "reset", fail_reset)
        with pytest.raises(RuntimeError, match="simulator reset failed"):
            session.reset()
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            db.execute("SELECT 1")
        with pytest.raises(ProviderSessionClosed):
            apps.state()
        with pytest.raises(WorldSessionClosed):
            session.tools()


def test_bundle_load_checks_hashes_and_session_open_rejects_schema_drift(
    atlas_bundle: Path,
) -> None:
    catalog_path = atlas_bundle / "tools.json"
    catalog = ToolCatalog.model_validate_json(catalog_path.read_bytes())
    tool = next(tool for tool in catalog.tools if tool.id == "orders.get")
    tool.parameters["required"] = []
    catalog_path.write_text(catalog.model_dump_json(), encoding="utf-8")
    with pytest.raises(ValueError, match="tools.json.*manifest hash"):
        load_world(atlas_bundle)

    manifest_path = atlas_bundle / "manifest.json"
    manifest = WorldManifest.model_validate_json(manifest_path.read_bytes())
    manifest.artifact_hashes["tools.json"] = sha256(
        catalog_path.read_bytes()
    ).hexdigest()
    manifest.world_revision = world_revision(manifest.artifact_hashes)
    manifest_path.write_text(manifest.model_dump_json(), encoding="utf-8")
    with pytest.raises(ValueError, match="orders.get.*incompatible runtime schema"):
        load_world(atlas_bundle).open_session()


def test_load_world_checks_runtime_validation_and_accepts_legacy_manifests(
    atlas_bundle: Path,
) -> None:
    report_path = atlas_bundle / "validation_report.json"
    manifest_path = atlas_bundle / "manifest.json"
    manifest = WorldManifest.model_validate_json(manifest_path.read_bytes())
    manifest.status = "passed"
    manifest_path.write_text(manifest.model_dump_json(), encoding="utf-8")
    with pytest.raises(
        ValueError, match="Manifest status does not match validation_report.json"
    ):
        load_world(atlas_bundle)

    report = ValidationReport.model_validate_json(report_path.read_bytes())
    report.status = "passed"
    report_path.write_text(report.model_dump_json(), encoding="utf-8")
    manifest.artifact_hashes["validation_report.json"] = sha256(
        report_path.read_bytes()
    ).hexdigest()
    legacy = manifest.model_dump(mode="json")
    legacy["reviewed_permissions_revision"] = manifest.world_revision
    manifest_path.write_text(json.dumps(legacy), encoding="utf-8")
    restored = load_world(atlas_bundle).manifest
    assert restored == manifest
    assert "reviewed_permissions_revision" not in restored.model_dump()


def test_mcp_client_lists_and_calls_only_approved_tools(
    atlas_world_dir: Path,
    domain_seed: DomainRows,
    provider_seed: JsonObject,
) -> None:
    sdk = pytest.importorskip("mcp")
    from agent_world_studio.runtime.server import create_server

    async def exercise() -> None:
        world = load_world(atlas_world_dir)
        with world.open_session(
            domain_seed=domain_seed, provider_seed=provider_seed
        ) as session:
            async with sdk.Client(
                create_server(session), read_timeout_seconds=5
            ) as client:
                listing = (await client.list_tools()).tools
                for public, approved in zip(listing, session.tools(), strict=True):
                    assert public.name == approved.id
                    assert public.input_schema == approved.parameters
                    assert public.output_schema == approved.returns

                order = await client.call_tool("orders.get", {"id": "O81"})
                assert order.structured_content == {"id": "O81", "status": "paid"}
                changed = await client.call_tool(
                    "orders.update_note", {"id": "O81", "changes": {"note": "MCP"}}
                )
                assert changed.structured_content == {"id": "O81", "note": "MCP"}
                email = await client.call_tool(
                    "company_email.get", {"message_id": EMAIL_ID}
                )
                assert (
                    email.structured_content["message"]["subject"] == "Shipment ATL-17"
                )

                denied = await client.call_tool(
                    "orders.update_note",
                    {"id": "O81", "changes": {"status": "shipped"}},
                )
                assert denied.is_error
                for name in (
                    "state",
                    "reset",
                    "company_chat.slack_list_channel_messages",
                ):
                    with pytest.raises(sdk.MCPError, match="Unknown tool"):
                        await client.call_tool(name, {})
                assert session.state()["domain"]["orders"][0]["note"] == "MCP"

    asyncio.run(exercise())
