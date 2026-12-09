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
                "provider": "automationbench",
                "email": {"app": "gmail"},
                "team_messaging": {"required": True},
                "crm": {"required": False},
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
    config["output_dir"] = str(output) if output is not None else "outputs"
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
            {"provider": "automationbench"},
        ),
        (
            "retail",
            "Harbor Retail",
            "support",
            "process_returns",
            "crm",
            "hubspot",
            {
                "provider": "automationbench",
                "email": {"app": "gmail"},
                "team_messaging": {},
                "crm": {"required": False},
                "spreadsheets": {"app": "google_sheets", "required": False},
            },
        ),
    )
    for (
        example,
        name,
        department,
        process,
        category,
        expected_app,
        applications,
    ) in cases:
        config = write_world_config(
            tmp_path / f"{example}.toml",
            example,
            entities=["orders"],
            output=tmp_path / example,
            applications=applications,
        )
        world_settings = parse_world_config(config.read_bytes())
        business = world_settings.business
        generator = FixedGenerator(
            company_profile(name, department, process),
            {
                "services": [
                    {
                        "id": "customer_mail",
                        "app": "gmail",
                        "category": "email",
                        "purpose": "Contact customers",
                    },
                    {
                        "id": "operations_chat",
                        "app": "slack",
                        "category": "team_messaging",
                        "purpose": "Coordinate work",
                    },
                    {
                        "id": process,
                        "app": expected_app,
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
            domain={"entities": {"orders": {"fields": {}}}},
            tools={
                "tools": [
                    {
                        "id": "orders.get",
                        "operation": "get",
                        "entity": "orders",
                        "read_fields": ["id"],
                    }
                ]
            },
        )
        output = asyncio.run(generate_world(config=config, generator=generator))

        assert output == tmp_path / example / "world"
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
        report = ValidationReport.model_validate_json(
            (output / "validation_report.json").read_bytes()
        )
        assert report.warnings == (
            ["Optional application category 'spreadsheets' was not selected."]
            if example == "retail"
            else []
        )
        assert set(services.provider_seed_schema["properties"]) == {
            "meta",
            "gmail",
            "slack",
            expected_app,
        }
        assert manifest.status == "passed"
        assert manifest.input_hashes == {
            "world_config": digest_json(world_settings.model_dump(mode="json"))
        }
        assert set(manifest.prompt_versions) == {
            "company",
            "services",
            "domain_model",
            "domain_tools",
        }
        run = RunStatus.model_validate_json((output / "run_status.json").read_bytes())
        assert run.state == "succeeded" and run.stage == "writing_artifacts"


def test_unavailable_pinned_app_stops_service_planning(tmp_path: Path) -> None:
    config = write_world_config(
        tmp_path / "world.toml",
        "atlas",
        applications={"provider": "automationbench", "payroll": {"app": "missing_app"}},
    )
    output = tmp_path / "missing-app"
    generator = FixedGenerator(
        company_profile("Atlas", "dispatch", "schedule_shipments"), {}
    )
    with pytest.raises(ValueError, match="payroll.*unavailable app 'missing_app'"):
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
    config = write_world_config(tmp_path / "world.toml", "atlas", entities=["orders"])
    spec = ServicesSpec.model_validate_json(
        (atlas_world_dir / "services.json").read_bytes()
    )
    duplicate = spec.services[0].model_copy(update={"id": "second_mail"})
    with pytest.raises(ValueError, match="one service per world"):
        ServicesSpec(services=[*spec.services, duplicate])
    data = tomllib.loads(config.read_text())
    data["business"]["applications"]["inbox"] = {"app": "gmail", "required": False}
    config.write_text(tomli_w.dumps(data))
    services = [
        {"id": name, "app": app, "category": category, "purpose": name}
        for name, category, app in [
            ("support", "email", "gmail"),
            ("billing", "inbox", "gmail"),
            ("chat", "team_messaging", "slack"),
        ]
    ]
    generator = FixedGenerator(
        company_profile("Atlas", "dispatch", "schedule_shipments"),
        {"services": services},
        domain={"entities": {"orders": {"fields": {}}}},
        tools={
            "tools": [
                {
                    "id": "orders.get",
                    "operation": "get",
                    "entity": "orders",
                    "read_fields": ["id"],
                }
            ]
        },
    )
    with pytest.raises(ValueError, match="one service per resolved provider app"):
        asyncio.run(
            generate_world(
                config=config, output_dir=tmp_path / "out", generator=generator
            )
        )


@pytest.mark.parametrize("provider", ["automationbench", "env0"])
def test_discovery_sends_app_ids_and_descriptions_only_when_needed(
    tmp_path: Path, provider: str
):
    from agent_world_studio.app_providers import get_provider, list_providers
    from agent_world_studio.generation.world.services import discover_services

    if not any(p.id == provider and p.available for p in list_providers()):
        pytest.skip(f"Install {provider} to test its catalog")
    path = write_world_config(tmp_path / "world.toml", "atlas")
    config = tomllib.loads(path.read_text())
    catalog = {
        app.app_id: app.description for app in get_provider(provider).list_apps()
    }
    for pins in ({}, {"email": "gmail"}, {"email": "gmail", "team_messaging": "slack"}):
        config["business"]["applications"] = {
            "provider": provider,
            **{
                category: {"app": pins[category]} if category in pins else {}
                for category in ("email", "team_messaging")
            },
        }
        world = parse_world_config(tomli_w.dumps(config).encode())
        discovery = discover_services(world.business.applications)
        assert discovery.app_mapping == pins
        assert discovery.required == {"email", "team_messaging"}
        assert discovery.available_apps == ({} if len(pins) == 2 else catalog)


@pytest.mark.parametrize(
    ("email_app", "chat_app", "error"),
    [
        ("slack", "gmail", "Category 'email' is pinned to 'gmail'"),
        ("gmail", "made_up", "App 'made_up' is unavailable"),
        ("gmail", None, "Missing required application categories.*team_messaging"),
    ],
)
def test_planner_validates_pins_catalog_and_required_categories(
    tmp_path, email_app, chat_app, error
):
    config, author = retail_returns_inputs(tmp_path)
    mail, chat = author.services["services"]
    mail["app"] = email_app
    if chat_app is None:
        author.services["services"] = [mail]
    else:
        chat["app"] = chat_app
    with pytest.raises(ValueError, match=error):
        asyncio.run(generate_world(config=config, generator=author))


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
def test_world_writes_named_or_inferred_entities(
    tmp_path: Path,
    example: str,
    entities: tuple[str, ...],
    writable_fields: dict[str, list[str]],
) -> None:
    configured_output = tmp_path / "configured-output"
    config = write_world_config(
        tmp_path / f"{example}.toml", example, output=configured_output
    )
    business = parse_world_config(config.read_bytes()).business
    generator = FixedGenerator(
        company_profile(business.name, "operations", "track_requests"),
        {
            "services": [
                {
                    "id": "mail",
                    "category": "email",
                    "app": "gmail",
                    "purpose": "Contact customers",
                },
                {
                    "id": "chat",
                    "app": "slack",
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
        tools={
            "tools": [
                {
                    "id": f"{entities[0]}.get",
                    "operation": "get",
                    "entity": entities[0],
                    "read_fields": ["id"],
                },
                *[
                    {
                        "id": f"{entity}.update",
                        "operation": "update",
                        "entity": entity,
                        "write_fields": fields,
                        "read_fields": ["id"],
                    }
                    for entity, fields in writable_fields.items()
                ],
            ]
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
    assert manifest.status == "passed"


def test_world_rejects_omitted_required_entity(tmp_path: Path) -> None:
    config = write_world_config(tmp_path / "world.toml", "atlas")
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
    config = write_world_config(tmp_path / "world.toml", "retail")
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


def retail_returns_inputs(tmp_path: Path) -> tuple[Path, FixedGenerator]:
    config = write_world_config(
        tmp_path / "world.toml",
        "retail",
        entities=[
            {"returns": "Staff may directly edit only the return handling note."}
        ],
    )
    generator = FixedGenerator(
        company_profile("Harbor Retail", "support", "help_customers"),
        {
            "services": [
                {
                    "id": "mail",
                    "category": "email",
                    "app": "gmail",
                    "purpose": "Contact customers",
                },
                {
                    "id": "chat",
                    "app": "slack",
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


def test_world_writes_runtime_validated_tools(tmp_path: Path) -> None:
    config, generator = retail_returns_inputs(tmp_path)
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
    assert manifest.status == "passed"
    seed = {"returns": [{"id": "R1", "status": "received"}]}
    with load_world(output).open_session(domain_seed=seed) as session:
        ids = {tool.id for tool in session.tools()}
        assert {
            "returns.get",
            "returns.update_handling_note",
            "mail.gmail_get_email_by_id",
        } <= ids
        page = session.execute("returns.search", {"filters": {"status": "received"}})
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
            "initial_state_checks": [],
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

    config, author = retail_returns_inputs(tmp_path)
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
        "initial_state_checks": [],
        "action": "create_returns.create.handling_note",
        "value_from": "slack_1_primary.content",
        "fields_from": {"status": "record_1.status"},
        "then": [{"action": "reply_slack_1_primary", "value_from": "record_1.status"}],
    }
    responses[ScenarioContent]["evidence"] = {
        "slack_1_primary": "Check the packing slip."
    }

    author.task_responses = responses

    original = generate(
        config=config,
        output_dir=tmp_path / "published",
        generator=author,
    )
    offline = revalidate_scenarios(
        bundle_path=original, config=config, output_dir=tmp_path / "revalidated"
    )
    for path in [original, offline]:
        bundle = load_bundle(path)
        assert bundle.world.domain.creatable_fields == {
            "returns": ["status", "handling_note"]
        }
        assert "returns.create" in {tool.id for tool in bundle.world.catalog.tools}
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
    from agent_world_studio.verification import validate_replays
    from agent_world_studio.evaluation.config import EvaluationConfig

    config, author = retail_returns_inputs(tmp_path)
    settings = tomllib.loads(config.read_text(encoding="utf-8"))
    settings["output_dir"] = "staged"
    settings["evaluation"] = {
        "backend": "verifiers-v1",
        "model": "scripted",
        "base_url": "https://model.example.test/v1",
    }
    settings["tasks"] = {"families": 1, "plans_per_family": 1}
    settings["scenarios"] = {"variants_per_plan": 1}
    config.write_text(tomli_w.dumps(settings))
    author.task_responses = retail_task_replies()

    world = asyncio.run(generate_world(config=config, generator=author))
    assert world == tmp_path / "staged/world"
    revision = load_world(world).manifest.world_revision
    plans = asyncio.run(generate_tasks(config=config, generator=author))
    assert plans == tmp_path / "staged/task_plans"
    published = asyncio.run(generate_scenarios(config=config, generator=author))
    assert published == tmp_path / "staged/bundles/default"
    assert EvaluationConfig.load(config, {}).bundle == published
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

    settings["scenarios"]["variants_per_plan"] = 2
    config.write_text(tomli_w.dumps(settings))
    second = asyncio.run(
        generate_scenarios(config=config, bundle_name="experiment", generator=author)
    )
    assert second == tmp_path / "staged/bundles/experiment"
    other = load_bundle(second)
    assert other.manifest.scenario_ids == [
        "return_notes_001-v001",
        "return_notes_001-v002",
    ]
    assert other.manifest.world_revision == revision
    assert other.manifest.task_plans_revision == bundle.manifest.task_plans_revision
    assert load_bundle(published).manifest == bundle.manifest
    with pytest.raises(ValueError, match="Multiple bundles.*--bundle"):
        EvaluationConfig.load(config, {})
    selected = EvaluationConfig.load(config, {"bundle": second})
    assert selected.bundle == second and selected.output_dir == tmp_path / "staged/eval"
    with pytest.raises(FileExistsError):
        asyncio.run(
            generate_scenarios(
                config=config, bundle_name="experiment", generator=author
            )
        )

    settings["scenarios"]["variants_per_plan"] = 1
    settings["output_dir"] = "unified"
    settings["evaluation"]["backend"] = "inspect-ai"
    config.write_text(tomli_w.dumps(settings))
    original = config.read_bytes()

    unified = generate(config=config, generator=author)
    generated = load_bundle(unified)
    assert (
        generated.world.manifest.input_hashes == load_world(world).manifest.input_hashes
    )
    for name in ("tools.json", "domain_model.json"):
        assert (tmp_path / "unified/world" / name).read_bytes() == (
            world / name
        ).read_bytes()
    assert unified == tmp_path / "unified/bundles/default"
    assert (tmp_path / "unified/generation/config.toml").read_bytes() == original
    assert generated.manifest == bundle.manifest
    assert json.loads(
        (tmp_path / "unified/generation/generation_status.json").read_bytes()
    ) == {
        "stage": "scenarios",
        "status": "succeeded",
    }


@pytest.mark.parametrize(
    "commands",
    [("generate",), ("generate-world", "generate-tasks", "generate-scenarios")],
    ids=["full", "standalone"],
)
def test_generation_cli_reports_stages_and_publishes_bundle(
    tmp_path, monkeypatch, capsys, commands
):
    from agent_world_studio import load_bundle
    from agent_world_studio.cli import main
    from agent_world_studio.llm.client import OpenAICompatibleGenerator

    config, author = retail_returns_inputs(tmp_path)
    settings = tomllib.loads(config.read_text())
    settings["output_dir"] = "published"
    settings["tasks"] = {"families": 1, "plans_per_family": 1}
    settings["scenarios"] = {"variants_per_plan": 1}
    config.write_text(tomli_w.dumps(settings))
    author.task_responses = retail_task_replies()

    async def generate_response(**kwargs):
        # Later stages must still use the snapshot if the input changes during generation.
        if "generate" in commands and kwargs["response_model"] is CompanyProfile:
            config.write_text('run = "invalid"\n')
        return await author.generate(**kwargs)

    monkeypatch.setattr(
        OpenAICompatibleGenerator, "generate", staticmethod(generate_response)
    )
    progress_log = ""
    for command in commands:
        main([command, "--config", str(config)])
        captured = capsys.readouterr()
        output = json.loads(captured.out)["output"]
        progress_log += captured.err
    bundle = load_bundle(output)
    assert bundle.manifest.scenario_ids == ["return_notes_001-v001"]
    assert bundle.world.manifest.world_revision == bundle.manifest.world_revision
    for action in (
        "generating the world",
        "discovering provider apps",
        "generating the company profile",
        "generating the domain model",
        "generating domain tools",
        "planning services",
        "verifying the runtime tool catalog",
        "writing world artifacts",
        "generating task plans",
        "proposing task families",
        "proposing task plan return_notes_001",
        "checking task plan coverage",
        "writing task plan artifacts",
        "generating scenarios",
        "preparing the scenario bundle",
        "building the shared scenario background",
        "generating initial state for return_notes_001-v001",
        "building the verifier for return_notes_001-v001",
        "building the reference solution for return_notes_001-v001",
        "replaying scenario return_notes_001-v001",
        "writing scenario return_notes_001-v001",
        "publishing the scenario bundle",
    ):
        assert progress_log.count(f"Started {action}\n") == 1
        assert progress_log.index(f"Started {action}") < progress_log.index(
            f"Finished {action}"
        )
    assert progress_log.index(
        "Finished generating the domain model"
    ) < progress_log.index("Started generating domain tools")
    tools = bundle.world.catalog.tools
    expected_summaries = {
        "generating the world": (
            f"Entities: {len(bundle.world.domain.entities)} | "
            f"Services: {len(bundle.world.services.services)} | Tools: {len(tools)} | "
            f"Domain tools: {sum(t.source == 'domain' for t in tools)} | "
            f"Provider tools: {sum(t.source == 'provider' for t in tools)}"
        ),
        "generating task plans": "Task plans: 1 | Families: 1 | Rejected proposals: 0",
        "generating scenarios": "Published scenarios: 1 | Rejected variants: 0 | Passed replays: 4",
    }
    for action, expected in expected_summaries.items():
        finish = progress_log.index(f"Finished {action}")
        assert progress_log[finish:].splitlines()[1].strip() == expected
    assert "\x1b" not in progress_log


def test_unified_generation_preserves_world_when_task_planning_fails(tmp_path):
    from agent_world_studio import generate
    from agent_world_studio.generation.tasks.generate import FamilyProposals

    config, author = retail_returns_inputs(tmp_path)
    author.task_responses[FamilyProposals] = {"families": []}
    run = tmp_path / "workflow"
    bundle = run / "bundles/default"
    with pytest.raises(ValueError, match="Propose exactly"):
        generate(config=config, output_dir=run, generator=author)

    manifest = load_world(run / "world").manifest
    assert manifest.status == "passed"
    assert not bundle.exists()
    status = json.loads((run / "generation/generation_status.json").read_bytes())
    assert (status["stage"], status["status"]) == ("task_plans", "failed")
    with pytest.raises(FileExistsError):
        generate(config=config, output_dir=run, generator=author)


def test_cancelled_world_generation_records_terminal_state(tmp_path: Path) -> None:
    from agent_world_studio.generation.progress import console_progress

    config = write_world_config(tmp_path / "world.toml", "atlas")
    output = tmp_path / "cancelled"

    async def run() -> None:
        both_calls_started = asyncio.Barrier(3)

        class PausedGenerator:
            async def generate(self, **kwargs):
                await both_calls_started.wait()
                await asyncio.Event().wait()

        logs = StringIO()
        with console_progress(logs) as progress:
            task = asyncio.create_task(
                generate_world(
                    config=config,
                    output_dir=output,
                    generator=PausedGenerator(),
                    progress=progress,
                )
            )
            await asyncio.wait_for(both_calls_started.wait(), timeout=5)
            assert "Started generating the company profile" in logs.getvalue()
            assert "Started generating the domain model" in logs.getvalue()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert "Cancelled while generating the world" in logs.getvalue()
        assert "Started generating domain tools" not in logs.getvalue()

    asyncio.run(run())
    status = RunStatus.model_validate_json((output / "run_status.json").read_bytes())
    assert status.state == "failed"
    assert status.errors == ["World generation was cancelled"]
    assert not (output / "manifest.json").exists()
