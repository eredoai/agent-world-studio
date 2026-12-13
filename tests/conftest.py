import asyncio
import json
import shutil
import tomllib
from pathlib import Path

import pytest
import tomli_w

from agent_world_studio.models import JsonObject

FIXTURES = Path(__file__).with_name("fixtures")


@pytest.fixture(scope="session")
def atlas_world_dir() -> Path:
    return FIXTURES / "worlds" / "atlas_logistics"


@pytest.fixture
def atlas_bundle(tmp_path: Path, atlas_world_dir: Path) -> Path:
    return shutil.copytree(atlas_world_dir, tmp_path / "atlas")


@pytest.fixture
def automationbench_seed() -> JsonObject:
    return json.loads((FIXTURES / "automationbench_seed.json").read_bytes())


@pytest.fixture(scope="session")
def reviewed_task_world(
    atlas_world_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Small hand-authored world with a real native seed contract and reply tool."""
    pytest.importorskip("automationbench")
    from agent_world_studio.app_providers import get_provider
    from agent_world_studio.artifacts import hash_file, write_json
    from agent_world_studio.models import ProviderToolSpec
    from agent_world_studio.runtime.world import load_world, world_revision

    atlas_bundle = shutil.copytree(
        atlas_world_dir, tmp_path_factory.mktemp("worlds") / "atlas"
    )
    provider = get_provider("automationbench")
    company_file = atlas_bundle / "company.json"
    company = json.loads(company_file.read_bytes())
    company["policies"].append(
        {
            "id": "thread_continuity",
            "text": "Reply to a customer's inquiry in its original email thread.",
            "enforcement": "reply_in_original_thread",
        }
    )
    write_json(company_file, company)
    native = next(
        t
        for app in provider.list_apps()
        if app.app_id == "gmail"
        for t in app.tools
        if t.name == "gmail_reply_to_email"
    )
    tool_file = atlas_bundle / "tools.json"
    catalog = json.loads(tool_file.read_bytes())
    catalog["tools"].append(
        ProviderToolSpec(
            id="company_email.reply",
            native_name=native.name,
            source="provider",
            service_id="company_email",
            description=native.description,
            parameters=native.parameters,
            returns=native.returns,
        ).model_dump(mode="json", exclude_none=True)
    )
    write_json(tool_file, catalog)
    services_file = atlas_bundle / "services.json"
    services = json.loads(services_file.read_bytes())
    services["provider_seed_schema"] = provider.seed_schema(["gmail", "slack"])
    write_json(services_file, services)
    manifest_file = atlas_bundle / "manifest.json"
    manifest = json.loads(manifest_file.read_bytes())
    report = json.loads((atlas_bundle / "validation_report.json").read_bytes())
    report["status"] = manifest["status"] = "passed"
    write_json(atlas_bundle / "validation_report.json", report)
    for name in (
        "company.json",
        "services.json",
        "tools.json",
        "validation_report.json",
    ):
        manifest["artifact_hashes"][name] = hash_file(atlas_bundle / name)
    manifest["world_revision"] = world_revision(manifest["artifact_hashes"])
    write_json(manifest_file, manifest)
    with load_world(atlas_bundle).open_session() as session:
        assert "company_email.reply" in {tool.id for tool in session.tools()}
    return atlas_bundle


@pytest.fixture(scope="session")
def reviewed_task_plans(
    tmp_path_factory: pytest.TempPathFactory, reviewed_task_world: Path
) -> Path:
    from agent_world_studio.artifacts import artifact_revision, hash_file, write_json
    from agent_world_studio.generation.tasks.coverage import summarize
    from agent_world_studio.generation.tasks.storage import validate_tasks
    from agent_world_studio.runtime.world import load_world
    from agent_world_studio.task_plans import (
        TaskPlanManifest,
        TaskPlanReport,
        TaskPlans,
    )

    world = load_world(reviewed_task_world)
    plans = TaskPlans.model_validate_json(
        (FIXTURES / "task_plans/atlas_logistics/tasks.json").read_bytes()
    )
    reply = plans.families[1].model_copy(deep=True)
    reply.id = "dispatch_thread_reply"
    reply.description = "Return shipment status in the original request thread."
    case = reply.plans[0]
    case.id = "dispatch_thread_reply_001"
    case.instruction_template = "Reply in the original thread of {{ request_id }} with the status of order {{ order_id }} as the entire body."
    case.required_tool_ids = ["orders.get", "company_email.get", "company_email.reply"]
    case.allowed_tool_ids = case.required_tool_ids.copy()
    case.outcome_intents[0].reply_to_role = "request"
    case.policy_ids = ["thread_continuity"]
    plans.families.append(reply)
    directory = tmp_path_factory.mktemp("hand_authored_plans")
    signatures, near, coverage = summarize(plans)
    report = TaskPlanReport(
        world_id=world.manifest.world_id,
        world_revision=world.manifest.world_revision,
        status="passed",
        attempted=3,
        accepted=3,
        signatures=signatures,
        near_duplicates=near,
        coverage=coverage,
    )
    write_json(directory / "tasks.json", plans)
    write_json(directory / "validation_report.json", report)
    hashes = {
        name: hash_file(directory / name)
        for name in ("tasks.json", "validation_report.json")
    }
    manifest = TaskPlanManifest(
        world_id=report.world_id,
        world_revision=report.world_revision,
        task_plans_revision=artifact_revision(hashes),
        artifact_hashes=hashes,
        status="passed",
        model_versions={},
        prompt_versions={},
        generation={"source": "hand_authored"},
    )
    write_json(directory / "manifest.json", manifest)
    validate_tasks(world_path=reviewed_task_world, plans_path=directory)
    return directory


@pytest.fixture(scope="session")
def generated_bundle(
    reviewed_task_world: Path,
    reviewed_task_plans: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> Path:
    """Published scenarios shared by readers. Copy before changing bundle files."""
    from scenario_fixtures import FixtureGenerator
    from agent_world_studio.generation.state import generate_scenarios

    root = tmp_path_factory.mktemp("scenario_generation")
    config = tomllib.loads(
        (FIXTURES.parents[1] / "configs/examples/example.toml").read_text(
            encoding="utf-8"
        )
    )
    config["scenarios"] = {"variants_per_plan": 2}
    config["output_dir"] = "workflow"
    config_path = root / "world.toml"
    config_path.write_text(tomli_w.dumps(config))
    published = asyncio.run(
        generate_scenarios(
            world_path=reviewed_task_world,
            plans_path=reviewed_task_plans,
            config=config_path,
            generator=FixtureGenerator(),
        )
    )
    assert published == root / "workflow/bundles/default"
    return published.rename(root / "published")
