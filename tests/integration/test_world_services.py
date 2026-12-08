import asyncio
import json
import tomllib
from hashlib import sha256
from importlib.util import find_spec
from io import StringIO
from pathlib import Path

import pytest
import tomli_w
from pydantic import BaseModel, JsonValue

from agent_world_studio import load_world
from agent_world_studio.artifacts import digest_json
from agent_world_studio.config import parse_world_config
from agent_world_studio.models import (
    CompanyProfile,
    CompanySpec,
    DomainModel,
    JsonObject,
    ModelSettings,
    RunStatus,
    ServicesSpec,
    ValidationReport,
    WorldGenerationCheckpoint,
    WorldManifest,
)

pytestmark = pytest.mark.provider
if any(find_spec(module) is None for module in ("automationbench", "httpx", "jinja2")):
    pytest.skip(
        "Install the automationbench and generation extras", allow_module_level=True
    )

from agent_world_studio.pipeline import generate_world
from agent_world_studio.runtime.domain_tools import (
    DomainToolRegistry,
    load_domain_tool_definitions,
)

CONFIGS = Path(__file__).resolve().parents[2] / "configs"


class FixedGenerator:
    def __init__(
        self,
        company: JsonObject,
        services: JsonObject,
        *,
        domain: JsonObject | None = None,
        tools: JsonObject | None = None,
    ) -> None:
        self.company = company
        self.services = services
        self.domain = domain
        self.tools = tools
        self.domain_prompt: str | None = None
        self.plans_requested = 0
        self.task_responses: dict[type[BaseModel], JsonObject] = {}

    async def generate[Response: BaseModel](
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[Response],
        settings: ModelSettings,
        validation_context: object | None = None,
    ) -> Response:
        if response_model in self.task_responses:
            return response_model.model_validate(
                self.task_responses[response_model], context=validation_context
            )
        if response_model is CompanyProfile:
            return response_model.model_validate(self.company)
        if issubclass(response_model, DomainModel):
            self.domain_prompt = user_prompt
            return response_model.model_validate(
                self.domain, context=validation_context
            )
        if isinstance(validation_context, DomainModel):
            return response_model.model_validate(self.tools, context=validation_context)
        self.plans_requested += 1
        assert self.company["name"] in user_prompt
        assert "gmail" in user_prompt and "slack" in user_prompt
        return response_model.model_validate(self.services, context=validation_context)


def write_world_config(
    path: Path,
    example: str,
    until: WorldGenerationCheckpoint,
    *,
    output: Path | None = None,
    **business_updates: JsonValue,
) -> Path:
    config = tomllib.loads(
        (CONFIGS / "examples/example.toml").read_text(encoding="utf-8")
    )
    if example == "retail":
        config["business"] = {
            "name": "harbor_retail",
            "industry": "retail",
            "description": (
                "A specialty retailer that tracks inventory and handles customer returns."
            ),
            "business_activities": ["inventory management", "returns processing"],
            "policies": [
                {
                    "id": "returns_deadline",
                    "text": "Accept standard returns within 30 days of delivery.",
                }
            ],
            "applications": {
                "required": ["email", "team_messaging"],
                "preferred": ["crm"],
            },
            "scale": {"customers": 40, "historical_days": 30},
        }
    config["business"].update(business_updates)
    config["generation"]["models"]["default"] = {
        "model": "fixed-response",
        "base_url": "https://model.example.test/v1",
        "api_key_env": "GENERATION_API_KEY",
        "temperature": 0.2,
    }
    config["run"] = {"until": until}
    if output is not None:
        config["run"]["output"] = str(output)
    path.write_text(tomli_w.dumps(config), encoding="utf-8")
    return path


def company_profile(name: str, department: str, process: str) -> JsonObject:
    return {
        "name": name,
        "departments": [
            {
                "id": department,
                "name": department.title(),
                "roles": ["coordinator"],
                "responsibilities": [process.replace("_", " ")],
            }
        ],
        "business_processes": [
            {
                "id": process,
                "departments": [department],
                "description": process.replace("_", " "),
            }
        ],
    }


def test_two_businesses_generate_distinct_service_plans(tmp_path: Path) -> None:
    cases = (
        (
            "atlas",
            "Atlas Logistics",
            "dispatch",
            "schedule_shipments",
            "spreadsheets",
            "google_sheets",
        ),
        ("retail", "Harbor Retail", "support", "process_returns", "crm", "hubspot"),
    )
    for example, name, department, process, category, expected_app in cases:
        config = write_world_config(
            tmp_path / f"{example}.toml", example, "services", output=tmp_path / example
        )
        world_settings = parse_world_config(config.read_bytes())
        business = world_settings.business
        generator = FixedGenerator(
            company_profile(name, department, process),
            {
                "services": [
                    {
                        "id": "customer_mail",
                        "category": "email",
                        "purpose": "Contact customers",
                    },
                    {
                        "id": "operations_chat",
                        "category": "team_messaging",
                        "purpose": "Coordinate work",
                    },
                    {
                        "id": process,
                        "category": category,
                        "purpose": process.replace("_", " "),
                    },
                ],
                "relationships": [
                    {
                        "source": "customer_mail",
                        "target": process,
                        "description": "Track requests",
                    }
                ],
            },
        )
        output = asyncio.run(generate_world(config=config, generator=generator))

        assert output == tmp_path / example
        company = CompanySpec.model_validate_json(
            (output / "company.json").read_bytes()
        )
        services = ServicesSpec.model_validate_json(
            (output / "services.json").read_bytes()
        )
        manifest_data = json.loads((output / "manifest.json").read_bytes())
        assert "seed" not in manifest_data["generation"]
        manifest = WorldManifest.model_validate(manifest_data)
        assert company.name == name
        assert company.policies == business.policies and company.scale == business.scale
        assert {service.app for service in services.services} == {
            "gmail",
            "slack",
            expected_app,
        }
        assert services.provider_seed_schema is not None
        assert set(services.provider_seed_schema["properties"]) == {
            "meta",
            "gmail",
            "slack",
            expected_app,
        }
        assert manifest.status == "unverified"
        assert manifest.input_hashes == {
            "world_config": digest_json(world_settings.model_dump(mode="json"))
        }
        assert set(manifest.prompt_versions) == {"company", "services"}
        run = RunStatus.model_validate_json((output / "run_status.json").read_bytes())
        assert run.state == "succeeded" and run.stage == "writing_artifacts"


def test_missing_required_app_stops_service_planning(tmp_path: Path) -> None:
    config = write_world_config(
        tmp_path / "world.toml",
        "atlas",
        "services",
        applications={"required": ["payroll"]},
    )
    output = tmp_path / "missing-app"
    generator = FixedGenerator(
        company_profile("Atlas", "dispatch", "schedule_shipments"), {}
    )
    with pytest.raises(
        ValueError, match=r"required application categories \(payroll\)"
    ):
        asyncio.run(
            generate_world(
                config=config,
                output_dir=output,
                generator=generator,
            )
        )

    report = ValidationReport.model_validate_json(
        (output / "validation_report.json").read_bytes()
    )
    assert report.status == "failed" and "payroll" in report.errors[0]
    run = RunStatus.model_validate_json((output / "run_status.json").read_bytes())
    assert run.state == "failed" and "payroll" in run.errors[0]
    assert generator.plans_requested == 0
    assert not (output / "company.json").exists()
    assert not (output / "manifest.json").exists()


def test_duplicate_app_rejected_in_service_proposals_and_saved_world(
    tmp_path, atlas_world_dir
):
    config = write_world_config(tmp_path / "world.toml", "atlas", "services")
    spec = ServicesSpec.model_validate_json(
        (atlas_world_dir / "services.json").read_bytes()
    )
    duplicate = spec.services[0].model_copy(update={"id": "second_mail"})
    with pytest.raises(ValueError, match="one service per world"):
        ServicesSpec(services=[*spec.services, duplicate])
    data = tomllib.loads(config.read_text())
    data["application_mapping"]["inbox"] = {
        "provider": "automationbench",
        "app": "gmail",
    }
    config.write_text(tomli_w.dumps(data))
    services = [
        {"id": name, "category": category, "purpose": name}
        for name, category in [
            ("support", "email"),
            ("billing", "inbox"),
            ("chat", "team_messaging"),
        ]
    ]
    generator = FixedGenerator(
        company_profile("Atlas", "dispatch", "schedule_shipments"),
        {"services": services},
    )
    with pytest.raises(ValueError, match="one service per resolved provider app"):
        asyncio.run(
            generate_world(
                config=config, output_dir=tmp_path / "out", generator=generator
            )
        )


def test_provider_selection_counts_distinct_usable_preferred_apps(tmp_path: Path):
    from agent_world_studio.app_providers import list_providers
    from agent_world_studio.generation.world.services import discover_services

    if not any(p.id == "env0" and p.available for p in list_providers()):
        pytest.skip("Install env0 to compare both real provider catalogs")
    path = write_world_config(tmp_path / "world.toml", "atlas", "services")
    config = tomllib.loads(path.read_text(encoding="utf-8"))
    config["providers"] = {"automationbench": {}, "env0": {}}
    config["business"]["applications"] = {
        "preferred": [
            "support_mail",
            "billing_mail",
            "dispatch_mail",
            "email",
            "team_messaging",
        ],
    }
    config["application_mapping"] = {
        category: {"provider": "automationbench", "app": "gmail"}
        for category in ("support_mail", "billing_mail", "dispatch_mail")
    }
    world = parse_world_config(tomli_w.dumps(config).encode())
    discovery = discover_services(world.business, world)
    assert discovery.provider.id == "env0"
    assert {app.app_id for app in discovery.apps_by_category.values()} == {
        "gmail",
        "slack",
    }


@pytest.mark.parametrize(
    ("example", "entities", "writable_fields"),
    [
        (
            "atlas",
            ("customers", "products", "orders", "order_lines"),
            {"orders": ["delivery_notes"]},
        ),
        ("retail", ("inventory", "returns"), {}),
    ],
)
def test_domain_checkpoint_writes_named_or_inferred_entities(
    tmp_path: Path,
    example: str,
    entities: tuple[str, ...],
    writable_fields: dict[str, list[str]],
) -> None:
    configured_output = tmp_path / "configured-output"
    config = write_world_config(
        tmp_path / f"{example}.toml", example, "domain-model", output=configured_output
    )
    business = parse_world_config(config.read_bytes()).business
    generator = FixedGenerator(
        company_profile(business.name, "operations", "track_requests"),
        {
            "services": [
                {"id": "mail", "category": "email", "purpose": "Contact customers"},
                {
                    "id": "chat",
                    "category": "team_messaging",
                    "purpose": "Coordinate requests",
                },
            ]
        },
        domain={
            "entities": {
                name: {
                    "fields": {
                        field: {"type": "string", "required": True}
                        for field in ["label", *writable_fields.get(name, [])]
                    }
                }
                for name in entities
            },
            "writable_fields": writable_fields,
        },
    )

    output = asyncio.run(
        generate_world(
            config=config,
            output_dir=tmp_path / example,
            generator=generator,
        )
    )

    assert output == tmp_path / example
    assert not configured_output.exists()
    domain_bytes = (output / "domain_model.json").read_bytes()
    domain = DomainModel.model_validate_json(domain_bytes)
    assert tuple(domain.entities) == entities
    assert domain.writable_fields == writable_fields
    if business.entities:
        assert generator.domain_prompt is not None
        for requirement in business.entities:
            if requirement.description:
                assert requirement.description in generator.domain_prompt
    manifest = WorldManifest.model_validate_json(
        (output / "manifest.json").read_bytes()
    )
    assert (
        manifest.artifact_hashes["domain_model.json"]
        == sha256(domain_bytes).hexdigest()
    )
    assert manifest.model_versions["domain_model"] == "fixed-response"
    assert "domain_model" in manifest.prompt_versions
    assert manifest.status == "unverified"


def test_domain_checkpoint_rejects_omitted_required_entity(tmp_path: Path) -> None:
    config = write_world_config(tmp_path / "world.toml", "atlas", "domain-model")
    output = tmp_path / "missing-entities"
    generator = FixedGenerator(
        company_profile("Atlas", "dispatch", "schedule_shipments"),
        {},
        domain={"entities": {"customers": {"fields": {}}}},
    )
    with pytest.raises(ValueError, match="Missing required entities.*orders"):
        asyncio.run(
            generate_world(
                config=config,
                output_dir=output,
                generator=generator,
            )
        )

    assert not (output / "domain_model.json").exists()
    assert not (output / "manifest.json").exists()


def test_domain_generation_rejects_writes_without_an_entity_description(
    tmp_path: Path,
) -> None:
    config = write_world_config(tmp_path / "world.toml", "retail", "domain-model")
    generator = FixedGenerator(
        company_profile("Harbor Retail", "support", "help_customers"),
        {},
        domain={
            "entities": {
                "returns": {"fields": {"note": {"type": "string", "required": False}}}
            },
            "writable_fields": {"returns": ["note"]},
        },
    )
    output = tmp_path / "invalid-permissions"
    with pytest.raises(
        ValueError, match="Writable fields require an entity description for.*returns"
    ):
        asyncio.run(
            generate_world(
                config=config,
                output_dir=output,
                generator=generator,
            )
        )
    assert not (output / "domain_model.json").exists()


def retail_returns_inputs(
    tmp_path: Path, checkpoint: WorldGenerationCheckpoint
) -> tuple[Path, FixedGenerator]:
    config = write_world_config(
        tmp_path / "world.toml",
        "retail",
        checkpoint,
        entities=[
            {"returns": "Staff may directly edit only the return handling note."}
        ],
    )
    generator = FixedGenerator(
        company_profile("Harbor Retail", "support", "help_customers"),
        {
            "services": [
                {"id": "mail", "category": "email", "purpose": "Contact customers"},
                {
                    "id": "chat",
                    "category": "team_messaging",
                    "purpose": "Coordinate requests",
                },
            ]
        },
        domain={
            "entities": {
                "returns": {
                    "fields": {
                        "handling_note": {"type": "string", "required": False},
                        "status": {
                            "type": "enum",
                            "values": ["received", "approved"],
                            "required": True,
                        },
                    }
                }
            },
            "writable_fields": {"returns": ["handling_note"]},
        },
        tools={
            "tools": [
                {
                    "id": "returns.get",
                    "operation": "get",
                    "entity": "returns",
                    "read_fields": ["status"],
                },
                {
                    "id": "returns.search",
                    "operation": "search",
                    "entity": "returns",
                    "read_fields": ["id"],
                    "filter_fields": ["status"],
                },
                {
                    "id": "returns.update_handling_note",
                    "operation": "update",
                    "entity": "returns",
                    "read_fields": ["id", "handling_note"],
                    "write_fields": ["handling_note"],
                },
            ]
        },
    )
    return config, generator


@pytest.mark.parametrize(
    ("checkpoint", "status"), [("domain-tools", "unverified"), ("runtime", "passed")]
)
def test_tools_checkpoint_writes_loadable_definitions(
    tmp_path: Path,
    checkpoint: WorldGenerationCheckpoint,
    status: str,
) -> None:
    config, generator = retail_returns_inputs(tmp_path, checkpoint)
    output = asyncio.run(
        generate_world(
            config=config,
            output_dir=tmp_path / "retail",
            generator=generator,
        )
    )

    definitions_file = output / "domain_tools.jsonl"
    domain = DomainModel.model_validate_json(
        (output / "domain_model.json").read_bytes()
    )
    assert domain.writable_fields == {"returns": ["handling_note"]}
    registry = DomainToolRegistry(
        domain, load_domain_tool_definitions(definitions_file)
    )
    assert [spec.id for spec in registry.tools()] == [
        "returns.get",
        "returns.search",
        "returns.update_handling_note",
    ]
    manifest = WorldManifest.model_validate_json(
        (output / "manifest.json").read_bytes()
    )
    assert (
        manifest.artifact_hashes[definitions_file.name]
        == sha256(definitions_file.read_bytes()).hexdigest()
    )
    assert manifest.model_versions["domain_tools"] == "fixed-response"
    assert "domain_tools" in manifest.prompt_versions
    assert manifest.status == status
    if checkpoint == "runtime":
        seed = {"returns": [{"id": "R1", "status": "received"}]}
        with load_world(output).open_session(domain_seed=seed) as session:
            ids = {tool.id for tool in session.tools()}
            assert {
                "returns.get",
                "returns.update_handling_note",
                "mail.gmail_get_email_by_id",
            } <= ids
            page = session.execute(
                "returns.search", {"filters": {"status": "received"}}
            )
            assert page.success and page.payload == {
                "records": [{"id": "R1"}],
                "next_after_id": None,
            }
            result = session.execute(
                "returns.update_handling_note",
                {
                    "id": "R1",
                    "changes": {"handling_note": "Package checked"},
                },
            )
            assert result.success
            assert session.state()["domain"]["returns"] == [
                {"id": "R1", "handling_note": "Package checked", "status": "received"}
            ]


def retail_task_replies() -> dict[type[BaseModel], JsonObject]:
    from agent_world_studio.generation.state import NegativeCase
    from agent_world_studio.generation.state.records import ScenarioContent
    from agent_world_studio.generation.tasks.generate import (
        FamilyProposals,
        ProposedPlan,
    )

    return {
        FamilyProposals: {
            "families": [
                {
                    "id": "return_notes",
                    "description": "Record handling instructions received by email.",
                    "business_process_id": "help_customers",
                    "required_entities": ["returns"],
                    "required_services": ["mail"],
                    "required_capabilities": ["read email", "update handling note"],
                    "reasoning_dimensions": ["cross_service_retrieval"],
                    "state_requirement_templates": ["return and customer email"],
                    "outcome_intents": ["handling note updated"],
                }
            ]
        },
        ProposedPlan: {
            "goal": "Record the customer's return handling instructions.",
            "action": "update_record_1.handling_note",
            "value_from": "gmail_1_primary.content",
        },
        ScenarioContent: {
            "records": {"record_1": {"status": "received", "handling_note": "Pending"}},
            "evidence": {"gmail_1_primary": "Keep original packaging."},
        },
        NegativeCase: {"wrong_value": "Discard original packaging."},
    }


def test_unified_bundle_publishes_and_revalidates_a_creation_and_slack_reply(tmp_path):
    from agent_world_studio import generate, load_bundle
    from agent_world_studio.generation.state.records import ScenarioContent
    from agent_world_studio.generation.tasks.generate import (
        FamilyProposals,
        ProposedPlan,
    )
    from agent_world_studio.runtime.revalidation import revalidate_scenarios

    config, author = retail_returns_inputs(tmp_path, "runtime")
    settings = tomllib.loads(config.read_text())
    settings["business"]["entities"] = [
        {
            "returns": "Staff may create returns with status and handling note and edit the handling note."
        }
    ]
    settings["tasks"] = {"families": 1, "plans_per_family": 1}
    settings["scenarios"] = {"variants_per_plan": 1}
    config.write_text(tomli_w.dumps(settings))
    author.domain["creatable_fields"] = {"returns": ["status", "handling_note"]}
    author.tools["tools"].append(
        {
            "id": "returns.create",
            "operation": "create",
            "entity": "returns",
            "write_fields": ["status", "handling_note"],
            "read_fields": ["id", "status", "handling_note"],
        }
    )
    responses = retail_task_replies()
    responses[FamilyProposals]["families"][0]["required_services"] = ["chat"]
    responses[ProposedPlan] = {
        "goal": "Open a follow-up return and confirm its status in the discussion.",
        "action": "create_returns.create.handling_note",
        "value_from": "slack_1_primary.content",
        "fields_from": {"status": "record_1.status"},
        "then": [{"action": "reply_slack_1_primary", "value_from": "record_1.status"}],
    }
    responses[ScenarioContent]["evidence"] = {
        "slack_1_primary": "Check the packing slip."
    }

    author.task_responses = responses

    def review(world_path, revision):
        world = load_world(world_path)
        assert world.domain.creatable_fields == {"returns": ["status", "handling_note"]}
        assert "returns.create" in {tool.id for tool in world.catalog.tools}
        return revision

    original = generate(
        config=config,
        output_dir=tmp_path / "published",
        generator=author,
        review_permissions=review,
    )
    offline = revalidate_scenarios(
        bundle_path=original, config=config, output_dir=tmp_path / "revalidated"
    )
    for path in [original, offline]:
        bundle = load_bundle(path)
        (key,) = bundle.manifest.scenario_ids
        item = bundle.scenario(key)
        assert [a.type for a in item.verifier.assertions[:2]] == [
            "new_record",
            "slack_message_added",
        ]
        assert [r.score for r in item.validation_report.replays] == [1, 0, 0, 0]


def test_generated_world_to_replayed_retail_return(tmp_path: Path) -> None:
    from agent_world_studio import (
        generate,
        generate_scenarios,
        generate_tasks,
        load_bundle,
    )
    from agent_world_studio.runtime.world import approve_world_permissions
    from agent_world_studio.verification import validate_replays

    config, author = retail_returns_inputs(tmp_path, "runtime")
    settings = tomllib.loads(config.read_text(encoding="utf-8"))
    settings["bundle"] = "unified"
    settings["evaluation"] = {
        "backend": "verifiers-v1",
        "model": "scripted",
        "base_url": "https://model.example.test/v1",
        "output_dir": "results",
    }
    settings["tasks"] = {"families": 1, "plans_per_family": 1}
    settings["scenarios"] = {"variants_per_plan": 1}
    config.write_text(tomli_w.dumps(settings))
    author.task_responses = retail_task_replies()

    world = asyncio.run(
        generate_world(config=config, output_dir=tmp_path / "world", generator=author)
    )
    plans = tmp_path / "plans"

    async def plan() -> Path:
        return await generate_tasks(
            config=config, world_path=world, output_dir=plans, generator=author
        )

    with pytest.raises(ValueError, match="reviewed for this exact revision"):
        asyncio.run(plan())
    assert not plans.exists()
    revision = load_world(world).manifest.world_revision
    approve_world_permissions(world, revision)
    asyncio.run(plan())
    published = asyncio.run(
        generate_scenarios(
            config=config,
            world_path=world,
            plans_path=plans,
            output_dir=tmp_path / "bundle",
            generator=author,
        )
    )
    bundle = load_bundle(published)
    assert bundle.manifest.world_revision == revision
    assert bundle.manifest.scenario_ids == ["return_notes_001-v001"]
    case = bundle.scenario("return_notes_001-v001")
    assert [action.tool_id for action in case.reference_solution.actions] == [
        "mail.gmail_get_email_by_id",
        "returns.update_handling_note",
    ]
    result = validate_replays(bundle.world, case)
    assert result == case.validation_report
    assert {r.case: r.score for r in result.replays} == {
        "reference": 1,
        "no_op": 0,
        "wrong_outcome": 0,
        "unrelated_mutation": 0,
    }

    settings["evaluation"]["backend"] = "inspect-ai"
    config.write_text(tomli_w.dumps(settings))
    original = config.read_bytes()

    def review(path: Path, presented: str) -> str:
        assert presented == revision
        assert (
            load_world(path).manifest.input_hashes
            == load_world(world).manifest.input_hashes
        )
        assert (path / "tools.json").read_bytes() == (world / "tools.json").read_bytes()
        assert (path / "domain_model.json").read_bytes() == (
            world / "domain_model.json"
        ).read_bytes()
        # Editing the original input during review must not change later stages.
        config.write_text('run = "invalid"\n')
        return presented

    unified = generate(
        config=config,
        review_permissions=review,
        generator=author,
    )
    assert unified == tmp_path / "unified"
    assert (tmp_path / "unified.run/config.toml").read_bytes() == original
    assert load_bundle(unified).manifest == bundle.manifest
    assert json.loads(
        (tmp_path / "unified.run/generation_status.json").read_bytes()
    ) == {
        "stage": "scenarios",
        "status": "succeeded",
    }


@pytest.mark.parametrize(
    ("configured_review", "flags", "should_prompt"),
    [
        (None, [], False),
        (True, [], True),
        (False, ["--review-permissions"], True),
        (True, ["--no-review-permissions"], False),
    ],
)
def test_generate_cli_permission_review(
    tmp_path, monkeypatch, capsys, configured_review, flags, should_prompt
):
    from agent_world_studio import load_bundle
    from agent_world_studio.cli import main
    from agent_world_studio.llm.client import OpenAICompatibleGenerator

    config, author = retail_returns_inputs(tmp_path, "runtime")
    settings = tomllib.loads(config.read_text())
    settings["bundle"] = "published"
    settings["tasks"] = {"families": 1, "plans_per_family": 1}
    settings["scenarios"] = {"variants_per_plan": 1}
    if configured_review is not None:
        settings["run"]["review_permissions"] = configured_review
    config.write_text(tomli_w.dumps(settings))
    author.task_responses = retail_task_replies()
    monkeypatch.setattr(OpenAICompatibleGenerator, "generate", author.generate)

    args = ["generate", "--config", str(config), *flags]
    if should_prompt:
        monkeypatch.setattr("sys.stdin", StringIO(""))
        with pytest.raises(SystemExit) as stopped:
            main(args)
        assert stopped.value.code == 1
        assert "Enter the reviewed revision" in capsys.readouterr().err
        run = tmp_path / "published.run"
        status = json.loads((run / "generation_status.json").read_bytes())
        assert status["status"] == "awaiting_review"
        assert load_world(run / "world").manifest.reviewed_permissions_revision is None
        assert not (tmp_path / "published").exists()
    else:
        main(args)
        out = capsys.readouterr()
        assert "Enter the reviewed revision" not in out.err
        bundle = load_bundle(json.loads(out.out)["output"])
        assert bundle.manifest.scenario_ids == ["return_notes_001-v001"]
        assert (
            bundle.world.manifest.reviewed_permissions_revision
            == bundle.manifest.world_revision
        )


@pytest.mark.parametrize(
    ("decision", "error_type", "state"),
    [
        (None, ValueError, "awaiting_review"),
        ("old revision", ValueError, "failed"),
        ("interrupt", KeyboardInterrupt, "failed"),
    ],
)
def test_unified_generation_preserves_world_when_review_stops(
    tmp_path, decision, error_type, state
):
    from agent_world_studio import generate

    config, author = retail_returns_inputs(tmp_path, "runtime")
    bundle = tmp_path / "bundle"
    run = tmp_path / "bundle.run"

    def review(world, revision):
        assert load_world(world).manifest.world_revision == revision
        if decision == "interrupt":
            raise KeyboardInterrupt
        return decision

    with pytest.raises(error_type):
        generate(
            config=config,
            output_dir=bundle,
            review_permissions=review,
            generator=author,
        )
    assert load_world(run / "world").manifest.reviewed_permissions_revision is None
    assert not (run / "task_plans").exists() and not bundle.exists()
    status = json.loads((run / "generation_status.json").read_bytes())
    assert (status["stage"], status["status"]) == ("permission_review", state)
    with pytest.raises(FileExistsError):
        generate(
            config=config,
            output_dir=bundle,
            review_permissions=review,
            generator=author,
        )


def test_cancelled_world_generation_records_terminal_state(tmp_path: Path) -> None:
    config = write_world_config(tmp_path / "world.toml", "atlas", "services")
    output = tmp_path / "cancelled"

    async def run() -> None:
        entered = asyncio.Event()

        class PausedGenerator:
            async def generate(self, **kwargs):
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(
            generate_world(
                config=config, output_dir=output, generator=PausedGenerator()
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    status = RunStatus.model_validate_json((output / "run_status.json").read_bytes())
    assert status.state == "failed"
    assert status.errors == ["World generation was cancelled"]
    assert not (output / "manifest.json").exists()
