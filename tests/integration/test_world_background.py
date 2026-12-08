import json
from contextlib import closing
from pathlib import Path

import pytest

from agent_world_studio import load_bundle, revalidate_scenarios
from agent_world_studio.app_providers import get_provider, list_providers
from agent_world_studio.generation.state.applications import build_evidence
from agent_world_studio.generation.state.background import build_background
from agent_world_studio.models import (
    CompanySpec,
    DomainModel,
    ResolvedProviderConfig,
    ScaleSpec,
    ServiceSpec,
    ServicesSpec,
)
from agent_world_studio.runtime.domain_store import create_domain_store
from agent_world_studio.runtime.seeds import earliest_scenario_time, stable_id

pytestmark = pytest.mark.provider


def test_published_scenarios_share_background_and_keep_case_records(
    generated_bundle: Path,
    tmp_path: Path,
):
    bundle = load_bundle(generated_bundle)
    background = bundle.background
    assert background is not None
    assert len(background.customers) == 20 and len(background.employees) == 10
    ids = {p.id for p in background.customers}
    members = {p.id: p.email for p in background.employees}
    assert len(ids) == 20 and len(members) == 10
    shared = {p.id: p.name for p in background.customers}
    case_ids = set()
    for key in bundle.manifest.scenario_ids:
        with bundle.open_session(key) as session:
            initial = session.state()
            rows = initial["domain"]["customers"]
            assert {r["id"]: r["name"] for r in rows if r["id"] in ids} == shared
            extra = {r["id"] for r in rows} - ids
            assert extra and extra.isdisjoint(case_ids)
            case_ids.update(extra)
            staff = initial["provider"]["slack"]["users"]
            assert {p["id"]: p["email"] for p in staff if p["id"] in members} == members
    assert load_bundle(generated_bundle, scenario_id=key).background == background
    output = revalidate_scenarios(
        bundle_path=generated_bundle,
        config=Path(__file__).parents[2] / "configs/examples/logistics.yaml",
        output_dir=tmp_path / "revalidated",
    )
    asset = output / "background.json"
    assert asset.read_bytes() == (generated_bundle / "background.json").read_bytes()
    asset.write_bytes(asset.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="artifact hashes"):
        load_bundle(output, scenario_id=key)


@pytest.mark.parametrize(
    "provider_id",
    ["automationbench", pytest.param("env0", marks=pytest.mark.subprocess_provider)],
)
def test_shared_people_and_history_are_visible_in_native_apps(
    provider_id, atlas_world_dir
):
    if not any(p.id == provider_id and p.available for p in list_providers()):
        pytest.skip(f"Install the {provider_id} extra")
    provider = get_provider(provider_id)
    company = CompanySpec.model_validate_json(
        (atlas_world_dir / "company.json").read_bytes()
    )
    company.scale = ScaleSpec(customers=4, employees=3, events=6, historical_days=90)
    fields = json.loads((atlas_world_dir / "domain_model.json").read_bytes())[
        "entities"
    ]["customers"]["fields"]
    domain = DomainModel.model_validate(
        {
            "entities": {
                "clients": {
                    "population_role": "customers",
                    "population_defaults": {"currency": "USD"},
                    "fields": {
                        **fields,
                        "email": {"type": "string", "required": True},
                        "currency": {"type": "string", "required": True},
                        "owner": {
                            "type": "reference",
                            "required": True,
                            "target": "employees",
                        },
                    },
                },
                "employees": {
                    "fields": {
                        "department": {
                            "type": "reference",
                            "required": True,
                            "target": "teams",
                        }
                    }
                },
                "teams": {
                    "fields": {
                        "lead": {
                            "type": "reference",
                            "target": "employees",
                            "required": True,
                        }
                    }
                },
            }
        }
    )
    apps = ["gmail", "slack"]
    if provider_id == "automationbench":
        apps.append("hubspot")
    services = ServicesSpec(
        services=[
            ServiceSpec(
                id=app, category=app, app=app, provider=provider.id, purpose=app
            )
            for app in apps
        ]
    )
    background = build_background("a" * 64, company, domain, services)
    assert background == build_background("a" * 64, company, domain, services)
    assert (
        background.customers
        != build_background("b" * 64, company, domain, services).customers
    )
    assert len(background.events) == 6
    assert max(e.at for e in background.events) < earliest_scenario_time(90)
    with closing(create_domain_store(domain, background.domain_rows)) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute(
            "SELECT count(*) FROM clients WHERE currency = 'USD'"
        ).fetchone() == (4,)

    config = ResolvedProviderConfig(provider=provider.id, version=provider.version)
    seed, _ = build_evidence(
        provider.id, services, [], {}, {}, "case-1", background=background
    )
    second, _ = build_evidence(
        provider.id, services, [], {}, {}, "case-2", background=background
    )
    assert all(second[app] == seed[app] for app in apps)
    with closing(provider.create(config, services.services, seed)) as session:
        baseline = session.state()
        email = next(e for e in background.events if e.app == "gmail")
        response = session.execute("gmail_get_email_by_id", {"message_id": email.id})
        assert response.success
        history = "C" + stable_id(background.world_revision, "population/history")
        slack_read = (
            "slack_get_channel_messages"
            if provider_id == "automationbench"
            else "slack_list_channel_messages"
        )
        response = session.execute(slack_read, {"channel": history})
        assert response.success
        assert {m["text"] for m in response.payload["messages"]} == {
            e.text for e in background.events if e.app == "slack"
        }
        if provider_id == "automationbench":
            assert {c["id"]: c["email"] for c in baseline["hubspot"]["contacts"]} == {
                p.id: p.email for p in background.customers
            }
        with closing(provider.create(config, services.services, second)) as other:
            other_start = other.state()
            recipient = background.customers[0].email
            sent = session.execute(
                "gmail_send_email",
                {"to": recipient, "subject": "New case", "body": "Received."},
            )
            assert sent.success
            assert session.state()["gmail"] != baseline["gmail"]
            assert other.state() == other_start
        session.reset()
        assert session.state() == baseline
