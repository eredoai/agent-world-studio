import asyncio
from pathlib import Path

import pytest
from scenario_fixtures import FixtureGenerator

from agent_world_studio.config import parse_world_config
from agent_world_studio.generation.state.cases import generate_case
from agent_world_studio.generation.state.records import ScenarioContent
from agent_world_studio.generation.tasks.capabilities import PlanningContracts
from agent_world_studio.generation.tasks.choices import FamilyMenu, PlanChoice
from agent_world_studio.generation.tasks.validation import check_plan
from agent_world_studio.models import ResolvedProviderConfig, ScalarField
from agent_world_studio.runtime.domain_tools import load_domain_tool_definitions
from agent_world_studio.runtime.session import WorldRuntime
from agent_world_studio.runtime.world import WorldDefinition, load_world
from agent_world_studio.scenarios import BundleValidationReport
from agent_world_studio.task_plans import TaskPlans
from agent_world_studio.verification import verify
from agent_world_studio.verification.replay import call


@pytest.mark.provider
def test_create_requires_permission_and_scores_one_new_referenced_record(
    reviewed_task_world, reviewed_task_plans
):
    from agent_world_studio.models import DomainToolDefinition
    from agent_world_studio.runtime.domain_tools import validate_tool_definitions

    base = load_world(reviewed_task_world)
    domain = base.domain
    create = DomainToolDefinition(
        id="orders.create",
        operation="create",
        entity="orders",
        read_fields=["id", "status", "customer_id", "note"],
        write_fields=["status", "customer_id", "note"],
    )
    with pytest.raises(ValueError, match="creation fields"):
        validate_tool_definitions(domain, [create])
    domain.creatable_fields = {"orders": create.write_fields}
    definitions = load_domain_tool_definitions(
        reviewed_task_world / "domain_tools.jsonl"
    )
    next(tool for tool in definitions if tool.operation == "get").read_fields.append(
        "customer_id"
    )
    runtime = WorldRuntime(
        domain,
        [*definitions, create],
        base.services,
        ResolvedProviderConfig.model_validate_json(
            (reviewed_task_world / "provider_config.json").read_bytes()
        ),
    )
    world = WorldDefinition(
        base.manifest, base.company, runtime, runtime.discover_catalog()
    )
    family = TaskPlans.model_validate_json(
        (reviewed_task_plans / "tasks.json").read_bytes()
    ).families[0]
    contracts = PlanningContracts.from_world(world)
    menu = FamilyMenu(contracts, family)
    choice = PlanChoice(
        goal="Create a follow-up order using the customer's request.",
        initial_state_checks=[],
        action="create_orders.create.note",
        value_from="gmail_1_primary.content",
        fields_from={
            "customer_id": "record_1.customer_id",
            "status": "record_1.status",
        },
    )
    plan = menu.compile(choice, "follow_up_order")
    check_plan(contracts, family, plan)
    config = parse_world_config(
        (Path(__file__).parents[2] / "configs/examples/example.toml").read_bytes()
    )
    report = BundleValidationReport(
        status="unverified",
        attempted=0,
        accepted=0,
        rejected=0,
        families=[],
        rejections={},
        seed=42,
        model_versions={},
        prompt_versions={},
    )
    item = asyncio.run(
        generate_case(world, family, plan, 1, config, FixtureGenerator(), report)
    )
    assert [r.score for r in item.validation_report.replays] == [1, 0, 0, 0]
    with world.open_session(
        domain_seed=item.domain_rows,
        provider_seed=item.provider_seed,
        allowed_tool_ids=item.task.allowed_tool_ids,
    ) as session:
        baseline = session.state()
        values = item.verifier.assertions[0].values
        assert values["status"] == "paid"
        assert values["customer_id"] == item.domain_rows["customers"][0]["id"]
        assert not session.execute(
            "orders.create", {"values": {**values, "customer_id": "missing"}}
        ).success
        assert session.state() == baseline
        first = call(session, item.reference_solution.actions[-1])
        assert first["id"] not in {row["id"] for row in baseline["domain"]["orders"]}
        assert verify(scenario=item, initial=baseline, final=session.state()).score == 1
        second = call(session, item.reference_solution.actions[-1])
        assert second["id"] != first["id"]
        assert verify(scenario=item, initial=baseline, final=session.state()).score == 0


@pytest.mark.provider
@pytest.mark.parametrize(
    "provider_id",
    ["automationbench", pytest.param("env0", marks=pytest.mark.subprocess_provider)],
)
@pytest.mark.parametrize("action", ["post_slack", "reply_slack"])
def test_generated_slack_workflow_is_scoped_to_channel_and_thread(
    provider_id, action, reviewed_task_world, reviewed_task_plans
):
    from agent_world_studio.app_providers import get_provider
    from agent_world_studio.models import ServiceSpec, ServicesSpec

    provider = get_provider(provider_id)
    base = load_world(reviewed_task_world)
    services = ServicesSpec(
        services=[
            ServiceSpec(
                id="chat",
                app="slack",
                provider=provider_id,
                category="chat",
                purpose="Dispatch",
            )
        ],
        provider_seed_schema=provider.seed_schema(["slack"]),
    )
    runtime = WorldRuntime(
        base.domain,
        load_domain_tool_definitions(reviewed_task_world / "domain_tools.jsonl"),
        services,
        ResolvedProviderConfig(provider=provider.id, version=provider.version),
    )
    manifest = base.manifest.model_copy(
        update={"provider_versions": {provider_id: provider.version}}
    )
    world = WorldDefinition(manifest, base.company, runtime, runtime.discover_catalog())
    contracts = PlanningContracts.from_world(world)
    family = TaskPlans.model_validate_json(
        (reviewed_task_plans / "tasks.json").read_bytes()
    ).families[0]
    family.required_entities, family.required_services = ["orders"], ["chat"]
    menu = FamilyMenu(contracts, family)
    choice = PlanChoice(
        goal="Communicate the current order status.",
        initial_state_checks=[],
        action=f"{action}_1_primary",
        value_from="record_1.status",
    )
    plan = menu.compile(choice, "announce_status")
    check_plan(contracts, family, plan)
    config = parse_world_config(
        (Path(__file__).parents[2] / "configs/examples/example.toml").read_bytes()
    )
    report = BundleValidationReport(
        status="unverified",
        attempted=0,
        accepted=0,
        rejected=0,
        families=[],
        rejections={},
        seed=42,
        model_versions={},
        prompt_versions={},
    )
    item = asyncio.run(
        generate_case(world, family, plan, 1, config, FixtureGenerator(), report)
    )
    target = item.verifier.assertions[0]
    assert target.type == "slack_message_added" and target.text == "paid"
    assert bool(target.parent_ts) == (action == "reply_slack")
    assert [r.score for r in item.validation_report.replays] == [1, 0, 0, 0]
    with world.open_session(
        domain_seed=item.domain_rows,
        provider_seed=item.provider_seed,
        allowed_tool_ids=item.task.allowed_tool_ids,
    ) as session:
        baseline = session.state()
        for step in item.reference_solution.actions:
            call(session, step)
        call(session, item.reference_solution.actions[-1])
        duplicate = verify(scenario=item, initial=baseline, final=session.state())
        assert not duplicate.assertions[0].passed and duplicate.score == 0


@pytest.mark.provider
def test_calculated_note_and_email_require_both_writes(
    reviewed_task_world, reviewed_task_plans
):
    base = load_world(reviewed_task_world)
    domain = base.domain
    fields = domain.entities["orders"].fields
    fields["quantity"] = ScalarField(type="integer", required=True)
    fields["unit_price"] = ScalarField(type="number", required=True)
    definitions = load_domain_tool_definitions(
        reviewed_task_world / "domain_tools.jsonl"
    )
    next(tool for tool in definitions if tool.operation == "get").read_fields.extend(
        ["quantity", "unit_price"]
    )
    runtime = WorldRuntime(
        domain,
        definitions,
        base.services,
        ResolvedProviderConfig.model_validate_json(
            (reviewed_task_world / "provider_config.json").read_bytes()
        ),
    )
    world = WorldDefinition(
        base.manifest, base.company, runtime, runtime.discover_catalog()
    )
    contracts = PlanningContracts.from_world(world)
    family = TaskPlans.model_validate_json(
        (reviewed_task_plans / "tasks.json").read_bytes()
    ).families[0]
    family.required_entities = ["orders"]
    family.required_services = ["company_email"]
    menu = FamilyMenu(contracts, family)
    calculation = {"operation": "multiply", "operand": "record_1.quantity"}
    choice = PlanChoice.model_validate(
        {
            "goal": "Record the total and send it to the customer.",
            "initial_state_checks": [],
            "action": "update_record_1.note",
            "value_from": "record_1.unit_price",
            "calculation": calculation,
            "then": [
                {
                    "action": "reply_email_1",
                    "recipient_from": "gmail_1_primary.sender",
                    "value_from": "record_1.unit_price",
                    "calculation": calculation,
                }
            ],
        }
    )
    plan = menu.compile(choice, "total_and_notify")
    check_plan(contracts, family, plan)
    assert "multiplied by" in plan.instruction_template
    assert {"arithmetic", "multiple_writes"} <= set(plan.target_capabilities)

    class Generator(FixtureGenerator):
        async def generate(self, *, response_model, validation_context, **settings):
            if response_model is ScenarioContent:
                return ScenarioContent.model_validate(
                    {
                        "records": {
                            "_related_customers": {"name": "Nora Campos"},
                            "record_1": {"status": "paid", "note": "Awaiting total"},
                        },
                        "evidence": {
                            "gmail_1_primary": "Please send the invoice total."
                        },
                        "sampling": [
                            {
                                "type": "integer",
                                "name": "quantity",
                                "minimum": 3,
                                "maximum": 3,
                                "bindings": [{"role": "record_1", "field": "quantity"}],
                            },
                            {
                                "type": "amount",
                                "name": "price",
                                "minimum": 115,
                                "maximum": 115,
                                "decimal_places": 2,
                                "bindings": [
                                    {
                                        "role": "record_1",
                                        "field": "unit_price",
                                        "unit": "major",
                                    }
                                ],
                            },
                        ],
                    },
                    context=validation_context,
                )
            return await super().generate(
                response_model=response_model,
                validation_context=validation_context,
                **settings,
            )

    config = parse_world_config(
        (Path(__file__).parents[2] / "configs/examples/example.toml").read_bytes()
    )
    report = BundleValidationReport(
        status="unverified",
        attempted=0,
        accepted=0,
        rejected=0,
        families=[],
        rejections={},
        seed=42,
        model_versions={},
        prompt_versions={},
    )
    item = asyncio.run(
        generate_case(world, family, plan, 1, config, Generator(), report)
    )
    assert [r.score for r in item.validation_report.replays] == [1, 0, 0, 0]
    note, reply = item.verifier.assertions[:2]
    assert note.expected == reply.body == "3.45"
    for skip in (-2, -1):
        actions = list(item.reference_solution.actions)
        del actions[skip]
        with world.open_session(
            domain_seed=item.domain_rows,
            provider_seed=item.provider_seed,
            allowed_tool_ids=item.task.allowed_tool_ids,
        ) as session:
            initial = session.state()
            for action in actions:
                call(session, action)
            score = verify(scenario=item, initial=initial, final=session.state())
            assert score.score == 0
            assert [a.id for a in score.assertions if not a.passed] == [
                note.id if skip == -2 else reply.id
            ]
