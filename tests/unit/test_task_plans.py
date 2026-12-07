from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_world_studio.artifacts import hash_file
from agent_world_studio.generation.tasks.capabilities import ToolCapabilities
from agent_world_studio.generation.tasks.validation import (
    check_plan,
    plan_structure,
    summarize,
)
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
    from types import SimpleNamespace

    services = ServicesSpec.model_validate_json(
        (atlas_world_dir / "services.json").read_bytes()
    )
    services.provider_seed_schema = {"properties": {"gmail": {"type": "object"}}}
    return SimpleNamespace(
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


def test_fixtures_have_distinct_feasible_workflows(task_plans, world_contracts):
    signatures = set()
    for family in task_plans.families:
        for plan in family.plans:
            check_plan(world_contracts, family, plan)
            signatures.add(plan_structure(plan))
    assert len(signatures) == 2
    allowed = ToolCapabilities(world_contracts.catalog.tools)
    assert allowed.update_field("orders", "note") == ["orders.update_note"]
    assert not allowed.update_field("orders", "status")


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
def test_generated_plans_reload_and_pin_reviewed_world(
    tmp_path, reviewed_task_world, atlas_world_dir, task_plans
):
    import asyncio
    import json
    import yaml
    from agent_world_studio.generation.tasks import generate_tasks, validate_tasks
    from agent_world_studio.task_plans import TaskPlanReport
    from agent_world_studio.llm.client import InvalidModelResponse

    cfg = yaml.safe_load(
        (Path(__file__).parents[2] / "configs/examples/logistics.yaml").read_text()
    )
    cfg["tasks"] = {"families": 2, "plans_per_family": 1}
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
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
                    "goal": "Return the current order status to the customer.",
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

    with pytest.raises(ValueError, match="reviewed"):
        generate(atlas_world_dir, out, FixedGenerator())
    before = hash_file(reviewed_task_world / "manifest.json")
    assert generate(reviewed_task_world, out, FixedGenerator()) == out
    reloaded = validate_tasks(world_path=reviewed_task_world, plans_path=out)
    assert {f.id for f in reloaded.families} == {f.id for f in task_plans.families}
    reply = next(f.plans[0] for f in reloaded.families if f.id == "dispatch_status")
    assert reply.policy_ids == ["thread_continuity"]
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
