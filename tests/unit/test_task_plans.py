import tomllib
from pathlib import Path

import pytest
import tomli_w
from pydantic import ValidationError

from agent_world_studio.artifacts import hash_file
from agent_world_studio.generation.tasks.coverage import summarize
from agent_world_studio.generation.tasks.validation import check_plan
from agent_world_studio.models import (
    CompanySpec,
    DomainModel,
    PolicySpec,
    ServicesSpec,
    ToolCatalog,
)
from agent_world_studio.task_plans import RecordPresent, TaskPlan, TaskPlans

EXAMPLE_PLANS = (
    Path(__file__).parents[1] / "fixtures/task_plans/atlas_logistics/tasks.json"
)


@pytest.fixture
def task_plans() -> TaskPlans:
    return TaskPlans.model_validate_json(EXAMPLE_PLANS.read_bytes())


@pytest.fixture
def world_contracts(atlas_world_dir):
    from agent_world_studio.generation.tasks.capabilities import PlanningContracts

    services = ServicesSpec.model_validate_json(
        (atlas_world_dir / "services.json").read_bytes()
    )
    services.provider_seed_schema = {"properties": {"gmail": {"type": "object"}}}
    return PlanningContracts(
        company=CompanySpec.model_validate_json(
            (atlas_world_dir / "company.json").read_bytes()
        ),
        domain=DomainModel.model_validate_json(
            (atlas_world_dir / "domain_model.json").read_bytes()
        ),
        catalog=ToolCatalog.model_validate_json(
            (atlas_world_dir / "tools.json").read_bytes()
        ),
        services=services,
    )


def test_general_menu_exposes_projected_get_and_search_fields(world_contracts):
    from agent_world_studio.generation.tasks.behaviors import general_menu
    from agent_world_studio.models import DomainToolDefinition
    from agent_world_studio.runtime.domain_tools import DomainToolRegistry

    search = DomainToolDefinition(
        id="orders.search",
        entity="orders",
        operation="search",
        filter_fields=["customer_id"],
        read_fields=["id", "customer_id"],
    )
    world_contracts.catalog.tools.extend(
        DomainToolRegistry(world_contracts.domain, [search]).tools()
    )
    tools = general_menu(world_contracts)["tools"]
    assert tools["orders.search"]["read_fields"] == ["id", "customer_id"]
    assert tools["orders.get"]["read_fields"] == ["id", "status"]
    assert tools["orders.update_note"]["read_fields"] == []


@pytest.mark.parametrize("field", ["required_entities", "required_services"])
def test_family_rejects_repeated_requirements(task_plans, field):
    from agent_world_studio.task_plans import TaskFamilyDraft

    raw = task_plans.families[0].model_dump(exclude={"plans"})
    raw[field] *= 2
    with pytest.raises(ValidationError, match="requirements must be unique"):
        TaskFamilyDraft.model_validate(raw)


def test_multiple_records_require_an_explicit_evidence_subject(
    task_plans, world_contracts
):
    from agent_world_studio.generation.tasks.choices import FamilyMenu, PlanChoice
    from agent_world_studio.task_plans import EvidencePresent

    family = task_plans.families[0]
    family.required_entities = ["orders", "customers"]
    menu = FamilyMenu(world_contracts, family)
    choice = PlanChoice(
        goal="Update the dispatch note.",
        initial_state_checks=[],
        action="update_record_1.note",
        value_from="gmail_1_primary.content",
    )
    with pytest.raises(ValueError, match="evidence_subjects"):
        menu.compile(choice, "update")
    choice.evidence_subjects = {"gmail_1_primary": "record_2"}
    plan = menu.compile(choice, "update")
    check_plan(world_contracts, family, plan)
    evidence = next(
        item for item in plan.initial_conditions if isinstance(item, EvidencePresent)
    )
    assert evidence.subject_role == "record_2"


def test_plan_requires_only_readers_that_contribute(task_plans, world_contracts):
    from copy import deepcopy
    from agent_world_studio.generation.tasks.choices import FamilyMenu, PlanChoice

    original = next(t for t in world_contracts.catalog.tools if t.id == "orders.get")
    original.returns["properties"]["note"] = {"type": "string"}
    partial = deepcopy(original)
    partial.id = "orders.brief"
    partial.returns["properties"] = {"note": {"type": "string"}}
    world_contracts.catalog.tools.insert(0, partial)
    family = task_plans.families[0]
    menu = FamilyMenu(world_contracts, family)
    choice = PlanChoice(
        goal="Send dispatch instructions.",
        initial_state_checks=[],
        action="send_email_1",
        recipient_from="gmail_1_primary.sender",
        value_from="record_1.note",
        condition={
            "source": "record_1.status",
            "equals": "paid",
            "otherwise": "gmail_1_primary.content",
        },
    )
    plan = menu.compile(choice, "send")
    check_plan(world_contracts, family, plan)
    assert (
        "orders.get" in plan.required_tool_ids
        and "orders.brief" not in plan.required_tool_ids
    )
    plan.required_tool_ids.append("orders.brief")
    plan.allowed_tool_ids.append("orders.brief")
    with pytest.raises(ValueError, match="unnecessary"):
        check_plan(world_contracts, family, plan)


def test_plan_capacity_check_uses_both_roles_and_accepts_an_exact_fit(
    task_plans, world_contracts
):
    from agent_world_studio.initial_state import (
        check_initial_state,
        validate_initial_state_checks,
    )
    from agent_world_studio.models import ScalarField
    from agent_world_studio.scenarios import InfeasibleScenario
    from agent_world_studio.task_plans import InitialStateCheck

    plan = task_plans.families[0].plans[0]
    plan.initial_conditions.append(
        RecordPresent(type="record_present", role="other_order", entity="orders")
    )
    domain = world_contracts.domain
    domain.entities["orders"].fields["weight_kg"] = ScalarField(
        type="number", required=True
    )
    check = InitialStateCheck.model_validate(
        {
            "reason": "The replacement must weigh no more than the original order",
            "left": {"role": "other_order", "field": "weight_kg"},
            "op": "le",
            "right": {"role": "order", "field": "weight_kg"},
        }
    )
    plan.initial_state_checks = [check]
    validate_initial_state_checks(plan, domain)
    facts = {"order": {"weight_kg": 12}, "other_order": {"weight_kg": 12}}
    check_initial_state(plan.initial_state_checks, facts, None)
    facts["other_order"]["weight_kg"] = 12.5
    with pytest.raises(InfeasibleScenario, match="replacement must weigh"):
        check_initial_state(plan.initial_state_checks, facts, None)
    check.right.field = "status"
    with pytest.raises(ValueError, match="Incompatible initial state"):
        validate_initial_state_checks(plan, domain)
    check.right.field = "invented_field"
    with pytest.raises(ValueError, match="order.invented_field"):
        validate_initial_state_checks(plan, domain)


def test_conditional_coverage_errors_can_be_repaired_in_the_proposal(
    task_plans, world_contracts
):
    from agent_world_studio.generation.tasks.choices import FamilyMenu
    from agent_world_studio.generation.tasks.proposals import (
        FamilyProposals,
        FamilyRequest,
        PlanRequest,
        ProposedPlan,
    )
    from agent_world_studio.models import ScalarField
    from agent_world_studio.task_plans import TaskPlanReport

    family = task_plans.families[0]
    families = [
        family.model_dump(exclude={"plans"}) | {"id": f"family_{i}"} for i in range(5)
    ]
    request = FamilyRequest(world_contracts, 5, {"company_email"})
    with pytest.raises(ValidationError, match="conditional_family_id"):
        FamilyProposals.model_validate({"families": families}, context=request)
    draft = FamilyProposals.model_validate(
        {"families": families, "conditional_family_id": "family_0"}, context=request
    )
    family = draft.families[0]
    report = TaskPlanReport(world_id="atlas", world_revision="0" * 64, status="running")
    slot = PlanRequest(
        world_contracts,
        family,
        [],
        report,
        FamilyMenu(world_contracts, family),
        "case_1",
        set(),
        True,
    )
    choice = {
        "goal": "Update the note.",
        "initial_state_checks": [],
        "action": "update_record_1.note",
        "value_from": "gmail_1_primary.content",
    }
    with pytest.raises(ValidationError, match="must include a condition"):
        ProposedPlan.model_validate(choice, context=slot)
    choice["condition"] = {
        "source": "record_1.status",
        "equals": "paid",
        "otherwise": "gmail_1_alternate.content",
    }
    assert (
        ProposedPlan.model_validate(choice, context=slot)
        ._plan.outcome_intents[0]
        .condition
    )
    assert report.attempted == 2 and report.rejected == 1

    world_contracts.domain.entities["orders"].fields["status"].values = ["paid"]
    getter = next(
        tool for tool in world_contracts.catalog.tools if tool.id == "orders.get"
    )
    getter.returns["properties"] = {"status": {"type": "string"}}
    with pytest.raises(ValidationError, match="readable branch field"):
        FamilyProposals.model_validate(
            {"families": families, "conditional_family_id": "family_0"}, context=request
        )

    world_contracts.domain.entities["orders"].fields["status"] = ScalarField(
        type="integer", required=True
    )
    slot.menu = FamilyMenu(world_contracts, family)
    choice["condition"]["equals"] = 2**63
    with pytest.raises(ValidationError, match="incompatible"):
        ProposedPlan.model_validate(choice, context=slot)


def test_plan_requires_real_tools_and_policy(task_plans, world_contracts):
    family = task_plans.families[0]
    plan = family.plans[0].model_copy(deep=True)
    plan.policy_ids.append("absent")
    with pytest.raises(ValueError, match="Unknown policies"):
        check_plan(world_contracts, family, plan)
    plan.policy_ids.clear()
    plan.allowed_tool_ids.append("unknown")
    with pytest.raises(ValueError, match="Unknown allowed tools"):
        check_plan(world_contracts, family, plan)
    plan.allowed_tool_ids.pop()
    plan.required_tool_ids.remove("company_email.get")
    with pytest.raises(ValueError, match="Missing required evidence read"):
        check_plan(world_contracts, family, plan)


def test_plan_rejects_incompatible_branch_reference_and_bindings(
    task_plans, world_contracts
):
    family = task_plans.families[0]
    plan = family.plans[0].model_copy(deep=True)
    plan.outcome_intents[0].condition.equals = "missing"
    with pytest.raises(ValueError, match="incompatible"):
        check_plan(world_contracts, family, plan)
    plan.outcome_intents[0].condition.equals = "shipped"
    plan.initial_conditions[0].references = {"customer_id": "order"}
    with pytest.raises(ValueError, match="Invalid reference"):
        check_plan(world_contracts, family, plan)
    plan.initial_conditions[0].references.clear()
    plan.instruction_template = "Review {{ order_id.upper() }}."
    with pytest.raises(ValueError, match="simple"):
        check_plan(world_contracts, family, plan)


def test_plan_contract_rejects_out_of_scope_required_tool_and_unknown_condition(
    task_plans,
):
    payload = task_plans.families[0].plans[0].model_dump()
    payload["allowed_tool_ids"] = ["orders.get"]
    with pytest.raises(ValidationError, match="required tools"):
        TaskPlan.model_validate(payload)
    payload["allowed_tool_ids"] = payload["required_tool_ids"]
    payload["initial_conditions"][0]["type"] = "invented"
    with pytest.raises(ValidationError, match="invented"):
        TaskPlan.model_validate(payload)


def test_duplicate_plan_ids_fail_across_families(task_plans):
    data = task_plans.model_dump()
    first, second = data["families"]
    second["plans"][0]["id"] = first["plans"][0]["id"]
    with pytest.raises(ValidationError, match="Duplicate plan IDs"):
        TaskPlans.model_validate(data)


def test_reports_near_duplicates_and_counts_only_distinct_structures(task_plans):
    first = task_plans.families[0].plans[0]
    copy = first.model_copy(deep=True)
    copy.id = "dispatch_note_002"
    task_plans.families[0].plans.append(copy)
    with pytest.raises(ValueError, match="Exact duplicate"):
        summarize(task_plans)
    copy.instruction_template = (
        "Please complete the dispatch handoff. " + copy.instruction_template
    )
    copy.outcome_intents[0].condition.equals = "paid"
    copy.initial_conditions.append(
        RecordPresent(type="record_present", entity="customers", role="context_record")
    )
    signatures, near_duplicates, coverage = summarize(task_plans)
    assert near_duplicates == [[first.id, copy.id]]
    assert signatures[first.id] == signatures[copy.id]
    assert coverage["distinct_structures"] == 2
    assert coverage["families"] == {"dispatch_notes": 2, "dispatch_status": 1}
    assert coverage["conditional_plans"] == 2


def test_missing_seed_contract_and_inaccessible_fields_are_rejected(
    task_plans, world_contracts
):
    family = task_plans.families[1]
    plan = family.plans[0]
    plan.outcome_intents[0].value_from.field = "note"
    with pytest.raises(ValueError, match="readable field"):
        check_plan(world_contracts, family, plan)
    world_contracts.services.provider_seed_schema = {}
    with pytest.raises(ValueError, match="seeding contract"):
        check_plan(world_contracts, family, plan)


def test_reply_requires_scoped_native_reply_and_matching_original_sender(
    task_plans, world_contracts
):
    family = task_plans.families[1]
    plan = family.plans[0].model_copy(deep=True)
    action = plan.outcome_intents[0]
    action.reply_to_role = "request"
    with pytest.raises(ValueError, match="email reply tool"):
        check_plan(world_contracts, family, plan)
    reply = next(
        t for t in world_contracts.catalog.tools if t.id == "company_email.send"
    ).model_copy(
        update={
            "id": "company_email.reply",
            "native_name": "gmail_reply_to_email",
            "parameters": {"properties": {"message_id": {}, "body": {}}},
        }
    )
    world_contracts.catalog.tools.append(reply)
    plan.required_tool_ids.remove("company_email.send")
    plan.required_tool_ids.append(reply.id)
    plan.allowed_tool_ids = list(plan.required_tool_ids)
    check_plan(world_contracts, family, plan)
    plan.policy_ids = ["refund_approval"]
    with pytest.raises(ValueError, match="no supported deterministic enforcement"):
        check_plan(world_contracts, family, plan)
    world_contracts.company.policies.append(
        PolicySpec(
            id="continuity",
            text="Use the original thread.",
            enforcement="reply_in_original_thread",
        )
    )
    plan.policy_ids = ["continuity"]
    check_plan(world_contracts, family, plan)
    action.reply_to_role = None
    with pytest.raises(ValueError, match="requires a response in the original"):
        check_plan(world_contracts, family, plan)
    action.reply_to_role = "order"
    with pytest.raises(ValueError, match="seeded"):
        check_plan(world_contracts, family, plan)


@pytest.mark.provider
def test_concurrent_task_proposals_repair_a_workflow_collision(
    tmp_path, reviewed_task_world, task_plans
):
    import asyncio
    from io import StringIO
    from agent_world_studio.generation.progress import console_progress
    from agent_world_studio.generation.tasks import generate_tasks, validate_tasks
    from agent_world_studio.generation.tasks.proposals import FamilyProposals
    from agent_world_studio.task_plans import TaskPlanReport

    config = tomllib.loads(
        (Path(__file__).parents[2] / "configs/examples/example.toml").read_text(
            encoding="utf-8"
        )
    )
    config["tasks"] = {"families": 2, "plans_per_family": 1, "max_concurrency": 2}
    path = tmp_path / "task-config.toml"
    path.write_text(tomli_w.dumps(config))
    first_family = task_plans.families[0].model_dump(exclude={"plans"})

    class Generator:
        def __init__(self):
            self.first_proposals = []
            self.both_started = asyncio.Event()
            self.second_validated = asyncio.Event()

        async def generate(self, *, response_model, validation_context, **kwargs):
            if response_model is FamilyProposals:
                return response_model.model_validate(
                    {"families": [first_family | {"id": name} for name in ("a", "b")]},
                    context=validation_context,
                )
            family_id = validation_context.family.id
            if family_id in self.first_proposals:
                assert validation_context.excluded_structures
                choice = {
                    "goal": "Send the order status.",
                    "initial_state_checks": [],
                    "action": "send_email_1",
                    "recipient_from": "gmail_1_primary.sender",
                    "value_from": "record_1.status",
                }
            else:
                self.first_proposals.append(family_id)
                if len(self.first_proposals) == 2:
                    self.both_started.set()
                await asyncio.wait_for(self.both_started.wait(), 2)
                if family_id == self.first_proposals[0]:
                    await asyncio.wait_for(self.second_validated.wait(), 2)
                choice = {
                    "goal": "Update the order note.",
                    "initial_state_checks": [],
                    "action": "update_record_1.note",
                    "value_from": "gmail_1_primary.content",
                }
            result = response_model.model_validate(choice, context=validation_context)
            self.second_validated.set()
            return result

    generator = Generator()
    logs = StringIO()
    with console_progress(logs) as progress:
        output = asyncio.run(
            generate_tasks(
                world_path=reviewed_task_world,
                config=path,
                output_dir=tmp_path / "plans",
                generator=generator,
                progress=progress,
            )
        )
    assert logs.getvalue().count("Started retrying task plan ") == 1
    assert "Task plans: 2 | Families: 2 | Rejected proposals: 1" in logs.getvalue()
    assert (
        f"Finished retrying task plan {generator.first_proposals[1]}_001"
        in logs.getvalue()
    )
    saved = validate_tasks(world_path=reviewed_task_world, plans_path=output)
    assert [family.id for family in saved.families] == generator.first_proposals
    assert [family.plans[0].outcome_intents[0].type for family in saved.families] == [
        "field_changed",
        "response_sent",
    ]
    report = TaskPlanReport.model_validate_json(
        (output / "validation_report.json").read_bytes()
    )
    assert (report.attempted, report.accepted, report.rejected) == (3, 2, 1)
    assert [r.family_id for r in report.rejections] == generator.first_proposals[1:]
    assert report.coverage["distinct_structures"] == 2


@pytest.mark.provider
def test_repair_unusable_family_service_and_report_unused_apps(
    reviewed_task_world, task_plans, tmp_path, monkeypatch
):
    import asyncio
    import json
    import httpx
    from agent_world_studio.generation.tasks import generate_tasks, validate_tasks
    from agent_world_studio.llm.client import OpenAICompatibleGenerator
    from agent_world_studio.task_plans import TaskPlanReport

    config = tomllib.loads(
        (Path(__file__).parents[2] / "configs/examples/example.toml").read_text(
            encoding="utf-8"
        )
    )
    config["tasks"] = {"families": 1, "plans_per_family": 1}
    config_file = tmp_path / "config.toml"
    config_file.write_text(tomli_w.dumps(config))
    monkeypatch.setenv(
        config["generation"]["models"]["default"]["api_key_env"], "fixture"
    )
    family = task_plans.families[0].model_dump(exclude={"plans"})
    replies = iter(
        (
            {"families": [family | {"required_services": ["company_chat"]}]},
            {"families": [family | {"required_services": []}]},
            {
                "goal": "Record the order status.",
                "initial_state_checks": [],
                "action": "update_record_1.note",
                "value_from": "record_1.status",
            },
        )
    )
    requests = []

    def complete(request):
        requests.append(json.loads(request.content)["messages"])
        content = json.dumps(next(replies))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(complete)) as client:
            return await generate_tasks(
                world_path=reviewed_task_world,
                config=config_file,
                output_dir=tmp_path / "plans",
                generator=OpenAICompatibleGenerator(client),
            )

    output = asyncio.run(run())
    _, repair, _ = requests
    assert (
        "without supported task-generation operations: ['company_chat']"
        in repair[-1]["content"]
    )
    plans = validate_tasks(world_path=reviewed_task_world, plans_path=output)
    assert plans.families[0].required_services == []
    report = TaskPlanReport.model_validate_json(
        (output / "validation_report.json").read_bytes()
    )
    assert (
        "Service 'company_chat' (slack) has no supported task-generation operations."
        in report.warnings
    )
    assert (
        "No accepted task plan uses service 'company_email' (gmail)." in report.warnings
    )


@pytest.mark.provider
def test_generated_plans_reload_and_pin_world_revision(
    tmp_path, reviewed_task_world, atlas_world_dir, task_plans
):
    import asyncio
    import json
    from agent_world_studio.generation.tasks import generate_tasks, validate_tasks
    from agent_world_studio.task_plans import TaskPlanReport
    from agent_world_studio.llm.client import InvalidModelResponse

    cfg = tomllib.loads(
        (Path(__file__).parents[2] / "configs/examples/example.toml").read_text()
    )
    cfg["tasks"] = {"families": 2, "plans_per_family": 1}
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(tomli_w.dumps(cfg))
    out = tmp_path / "plans"

    class FixedGenerator:
        def __init__(self, fail_update=False):
            self.fail_update = fail_update

        async def generate(self, *, response_model, validation_context, **kwargs):
            if response_model.__name__ == "FamilyProposals":
                raw = {
                    "families": [
                        f.model_dump(exclude={"plans"}) for f in task_plans.families
                    ]
                }
            elif validation_context.family.id == "dispatch_notes":
                raw = {
                    "goal": "Set the dispatch note using the customer's request.",
                    "initial_state_checks": [],
                    "action": "update_record_1.note",
                    "value_from": "gmail_1_primary.content",
                }
                if self.fail_update:
                    raw["value_from"] = "unknown_field"
                    try:
                        response_model.model_validate(raw, context=validation_context)
                    except ValidationError as exc:
                        raise InvalidModelResponse(str(exc)) from exc
            else:
                raw = {
                    "goal": "Confirm the customer's order has shipped.",
                    "initial_state_checks": [
                        {
                            "reason": "A shipping confirmation requires a shipped order",
                            "left": {"role": "record_1", "field": "status"},
                            "op": "eq",
                            "right": "shipped",
                        }
                    ],
                    "action": "reply_email_1",
                    "policy_ids": ["thread_continuity"],
                    "recipient_from": "gmail_1_primary.sender",
                    "value_from": "record_1.status",
                }
            return response_model.model_validate(raw, context=validation_context)

    def generate(source, destination, generator):
        return asyncio.run(
            generate_tasks(
                world_path=source,
                config=cfg_path,
                output_dir=destination,
                generator=generator,
            )
        )

    with pytest.raises(ValueError, match="passed runtime validation"):
        generate(atlas_world_dir, out, FixedGenerator())
    before = hash_file(reviewed_task_world / "manifest.json")
    assert generate(reviewed_task_world, out, FixedGenerator()) == out
    reloaded = validate_tasks(world_path=reviewed_task_world, plans_path=out)
    assert {f.id for f in reloaded.families} == {f.id for f in task_plans.families}
    reply = next(f.plans[0] for f in reloaded.families if f.id == "dispatch_status")
    assert reply.policy_ids == ["thread_continuity"]
    assert reply.initial_state_checks[0].right == "shipped"
    assert reply.initial_state_checks[0].reason not in reply.instruction_template
    assert "existing thread" in reply.instruction_template
    assert set(reply.allowed_tool_ids) == {
        "orders.get",
        "company_email.get",
        "company_email.reply",
    }
    assert hash_file(reviewed_task_world / "manifest.json") == before
    saved = TaskPlanReport.model_validate_json(
        (out / "validation_report.json").read_bytes()
    )
    assert (saved.attempted, saved.accepted, saved.rejected) == (2, 2, 0)
    assert any("company_chat" in w and "no supported" in w for w in saved.warnings)
    plan_manifest = out / "manifest.json"
    original = plan_manifest.read_bytes()
    changed = json.loads(original)
    changed["world_revision"] = "0" * 64
    plan_manifest.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="different world revision"):
        validate_tasks(world_path=reviewed_task_world, plans_path=out)
    plan_manifest.write_bytes(original)
    (out / "tasks.json").write_text("{}")
    with pytest.raises(ValueError, match="hash mismatch"):
        validate_tasks(world_path=reviewed_task_world, plans_path=out)

    partial = tmp_path / "partial"
    with pytest.raises(ValueError, match="exhausted"):
        generate(reviewed_task_world, partial, FixedGenerator(fail_update=True))
    failed = TaskPlanReport.model_validate_json(
        (partial / "validation_report.json").read_bytes()
    )
    assert (failed.attempted, failed.accepted, failed.rejected) == (3, 1, 2)
    assert [r.family_id for r in failed.rejections] == [
        "dispatch_notes",
        "dispatch_notes",
    ]
    assert all("unknown_field" in r.reason for r in failed.rejections)
    assert not (partial / "manifest.json").exists()
    kept = TaskPlans.model_validate_json((partial / "tasks.json").read_bytes())
    assert [f.id for f in kept.families] == ["dispatch_status"]


@pytest.mark.parametrize("reject_last", [True, False])
def test_behavior_coverage_and_custom_guidance(world_contracts, reject_last):
    import asyncio
    from contextlib import nullcontext

    from agent_world_studio.config import TaskSettings, parse_world_config
    from agent_world_studio.generation.tasks.generate_behaviors import (
        generate_behavior_plans,
    )
    from agent_world_studio.llm.client import InvalidModelResponse
    from agent_world_studio.models import ScalarField
    from agent_world_studio.task_plans import TaskPlanReport

    # The source must be both declared by the schema and visible on an approved reader.
    order = world_contracts.domain.entities["orders"]
    if reject_last:
        world_contracts.company.scale.historical_days = 0
    order.fields["email"] = ScalarField(type="string", required=True)
    order.fields["seats"] = ScalarField(type="integer", required=True)
    reader = next(t for t in world_contracts.catalog.tools if t.id == "orders.get")
    reader.returns["properties"] = {
        "id": {"type": "string"},
        "email": {"type": "string"},
        "seats": {"type": "integer"},
    }
    world_contracts.catalog.tools = [
        tool
        for tool in world_contracts.catalog.tools
        if tool.source == "provider" or tool.id == reader.id
    ]
    settings = TaskSettings(
        families=2,
        plans_per_family=2,
        behaviors={
            "search": {},
            "direct_lookup": True,
            "order_confirmation": {
                "kind": "direct_lookup",
                "guidance": "Confirm the order's seat count by email.",
            },
            "calculate": {},
        },
    )
    settings_path = Path(__file__).parents[2] / "configs/examples/example.toml"
    model = parse_world_config(settings_path.read_bytes()).generation.model_for("tasks")
    report = TaskPlanReport(world_id="atlas", world_revision="a" * 64, status="running")
    attempted = []

    class Generator:
        async def generate(
            self, *, response_model, user_prompt, validation_context, **kwargs
        ):
            behavior = validation_context.behavior.id
            attempted.append(behavior)
            assert "Read and report a specific fact" in user_prompt
            assert "What delivery date is currently on order 4812?" in user_prompt
            if behavior == "order_confirmation":
                assert "Confirm the order's seat count by email." in user_prompt
            if reject_last and validation_context.plan_id == "order_confirmation_004":
                raise InvalidModelResponse("No readable field in proposal")
            raw = {
                "goal": f"Confirm the seat count for dispatch request {len(attempted)}.",
                "public_clues": "Give the known order identifier.",
                "starting_facts": "An order has a seat count and customer email.",
                "success_condition": "Send the count on its own line to the order recipient.",
                "business_process_id": "shipment_coordination",
                "service_id": "company_email",
                "value_field": "orders.seats",
                "recipient_field": "orders.email",
            }
            return response_model.model_validate(raw, context=validation_context)

    plans, versions, required_reads = asyncio.run(
        generate_behavior_plans(
            world_contracts, settings, model, Generator(), report, nullcontext, 42
        )
    )
    assert required_reads == {}
    assert attempted[:4] == ["direct_lookup", "order_confirmation"] * 2
    assert len(plans.families) == 2
    assert [len(family.plans) for family in plans.families] == [
        2,
        1 if reject_last else 2,
    ]
    assert summarize(plans)[2]["behaviors"] == {
        "direct_lookup": 2,
        "order_confirmation": 1 if reject_last else 2,
    }
    assert set(report.unsupported_behaviors) == {"search", "calculate"}
    assert report.coverage["behavior_quotas"]["order_confirmation"] == {
        "requested": 2,
        "proposed": 3 if reject_last else 2,
        "accepted": 1 if reject_last else 2,
        "shortfall": 1 if reject_last else 0,
    }
    assert report.coverage["behavior_quotas"]["search"]["requested"] == 0
    if reject_last:
        assert "history window" in report.unsupported_behaviors["search"]
    assert report.accepted == (3 if reject_last else 4)
    assert report.rejected == (2 if reject_last else 0)
    assert report.attempted == report.accepted + report.rejected == len(attempted)
    assert versions["behaviors"]
    for family in plans.families:
        for plan in family.plans:
            check_plan(world_contracts, family, plan)
            assert plan.behavior_kind == "direct_lookup"
            assert set(plan.required_tool_ids) == {"company_email.send", "orders.get"}


def test_behavior_settings_require_known_or_defined_behavior():
    from agent_world_studio.config import TaskSettings
    from agent_world_studio.generation.tasks.behaviors import enabled_behaviors

    assert TaskSettings().behaviors is None
    with pytest.raises(ValidationError):
        TaskSettings(behaviors={})
    settings = TaskSettings(behaviors={"lookup_typo": {}})
    with pytest.raises(ValueError, match="Unknown behavior"):
        enabled_behaviors(settings.behaviors)


def test_seeded_remainder_is_independent_of_configuration_order():
    from collections import Counter

    from agent_world_studio.config import TaskSettings
    from agent_world_studio.generation.tasks.coverage import behavior_slots

    names = [f"behavior_{i}" for i in range(12)]

    def allocate(order, seed):
        settings = TaskSettings(
            families=10,
            plans_per_family=5,
            behaviors={name: {"guidance": name} for name in order},
        )
        return behavior_slots(settings, {}, seed)

    schedule = allocate(names, 42)
    assert schedule == allocate(names, 42)
    assert Counter(schedule) == Counter(allocate(reversed(names), 42))
    assert Counter(schedule) != Counter(allocate(names, 43))
    assert sorted(Counter(schedule).values()) == [4] * 10 + [5] * 2


@pytest.mark.parametrize("concurrency", [1, 3])
def test_exact_conflict_retries_only_the_later_behavior_slot(
    world_contracts, concurrency
):
    import asyncio
    from collections import Counter
    from contextlib import nullcontext

    from agent_world_studio.config import TaskSettings, parse_world_config
    from agent_world_studio.generation.tasks.generate_behaviors import (
        generate_behavior_plans,
    )
    from agent_world_studio.task_plans import TaskPlanReport

    settings = TaskSettings(
        families=3,
        plans_per_family=1,
        max_concurrency=concurrency,
        behaviors={"summarize": {}},
    )
    workflow = Path(__file__).parents[2] / "configs/examples/example.toml"
    model = parse_world_config(workflow.read_bytes()).generation.model_for("tasks")
    report = TaskPlanReport(world_id="atlas", world_revision="a" * 64, status="running")
    counts = Counter()

    class Generator:
        async def generate(
            self, *, response_model, user_prompt, validation_context, **kwargs
        ):
            key = validation_context.plan_id
            counts[key] += 1
            goal = "Explain the current order status."
            if key == "summarize_001":
                await asyncio.sleep(0)
            elif key == "summarize_003":
                goal = "Summarize the status to sales."
            elif counts[key] == 2:
                assert "Exact duplicate of plan 'summarize_001'" in user_prompt
                goal = "Summarize the status to the warehouse."
            return response_model.model_validate(
                {
                    "goal": goal,
                    "public_clues": "The customer's order number.",
                    "starting_facts": "The order has a known status.",
                    "success_condition": "The final reply states the current status.",
                    "business_process_id": "shipment_coordination",
                    "records": {"order": "orders"},
                    "public_record_roles": ["order"],
                    "required_read_fields": {"orders": ["status"]},
                    "required_tool_ids": ["orders.get"],
                },
                context=validation_context,
            )

    plans, _, _ = asyncio.run(
        generate_behavior_plans(
            world_contracts, settings, model, Generator(), report, nullcontext, 42
        )
    )
    assert counts == {"summarize_001": 1, "summarize_002": 2, "summarize_003": 1}
    assert [r.plan_id for r in report.rejections] == ["summarize_002"]
    assert report.coverage["behavior_quotas"] == {
        "summarize": {"requested": 3, "proposed": 4, "accepted": 3, "shortfall": 0}
    }
    assert summarize(plans)[1] == [["summarize_001", "summarize_002", "summarize_003"]]


def test_general_behaviors_use_catalog_and_read_only_tools(world_contracts, tmp_path):
    import asyncio
    from contextlib import nullcontext

    from agent_world_studio.config import TaskSettings, parse_world_config
    from agent_world_studio.generation.tasks.generate_behaviors import (
        generate_behavior_plans,
    )
    from agent_world_studio.task_plans import TaskPlanReport

    custom = "Investigate a delayed order using its real status."
    catalog_file = tmp_path / "catalog.md"
    catalog_file.write_text(
        f"## delivery_inquiry\n\n{custom}\n\n**Examples**\n- Why is my order delayed?\n"
    )
    settings = TaskSettings(
        families=4,
        plans_per_family=1,
        behavior_catalog=catalog_file.name,
        behaviors={
            "summarize": {},
            "delivery_inquiry": {},
            "direct_lookup": {"kind": "general"},
            "brief_customer": {
                "guidance": "Brief a customer on the status of one order."
            },
        },
    )
    workflow_path = Path(__file__).parents[2] / "configs/examples/example.toml"
    model = parse_world_config(workflow_path.read_bytes()).generation.model_for("tasks")
    report = TaskPlanReport(world_id="atlas", world_revision="a" * 64, status="running")
    world_contracts.catalog.tools = [
        t for t in world_contracts.catalog.tools if t.id == "orders.get"
    ]

    class Generator:
        async def generate(
            self, *, response_model, user_prompt, validation_context, **kwargs
        ):
            assert response_model.__name__ == "GeneralBehaviorProposal"
            assert validation_context.behavior.kind == "general"
            assert "orders.get" in user_prompt
            if validation_context.behavior.id == "delivery_inquiry":
                assert "Why is my order delayed?" in user_prompt
            raw = {
                "goal": "Answer the customer's question using the current order status.",
                "public_clues": "The ID of the customer's order.",
                "starting_facts": "An order has a known status and an associated customer.",
                "success_condition": "The final reply states the current status.",
                "business_process_id": "shipment_coordination",
                "records": {"order": "orders"},
                "public_record_roles": ["order"],
                "required_read_fields": {"orders": ["status"]},
                "required_tool_ids": ["orders.get"],
            }
            for invalid in (
                {"required_tool_ids": ["orders.invented"]},
                {"required_read_fields": {"orders": ["note"]}},
                {"required_read_fields": {"customers": ["name"]}},
                {"public_record_roles": ["missing"]},
                {"public_record_roles": []},
                {"records": {"order": "absent_entity"}},
            ):
                with pytest.raises(ValidationError):
                    response_model.model_validate(
                        raw | invalid, context=validation_context
                    )
            return response_model.model_validate(raw, context=validation_context)

    plans, _, required_reads = asyncio.run(
        generate_behavior_plans(
            world_contracts,
            settings,
            model,
            Generator(),
            report,
            nullcontext,
            1,
            config_dir=tmp_path,
        )
    )
    assert report.accepted == 4
    assert required_reads == {
        family.plans[0].id: {"orders": ["status"]} for family in plans.families
    }
    assert not report.unsupported_behaviors
    assert summarize(plans)[2]["behaviors"] == dict.fromkeys(settings.behaviors, 1)
    for family in plans.families:
        (plan,) = family.plans
        assert plan.behavior_kind == "general"
        assert plan.writes == []
        assert plan.public_record_roles == ["order"]
        assert plan.required_tool_ids == plan.allowed_tool_ids == ["orders.get"]
        check_plan(world_contracts, family, plan)
        if plan.behavior_id == "delivery_inquiry":
            assert custom in plan.behavior_guidance
