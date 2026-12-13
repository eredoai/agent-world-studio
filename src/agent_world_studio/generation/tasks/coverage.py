"""Workflow identity, duplicate detection and coverage for accepted task plans."""

import json
from collections import Counter
from random import Random

from ...config import TaskSettings
from ...models import ProviderToolSpec
from ...task_plans import (
    FieldChanged,
    PlanRejection,
    RecordCreated,
    RecordPresent,
    SlackPosted,
    TaskPlan,
    TaskPlanReport,
    TaskPlans,
    WriteIntent,
)
from .capabilities import PlanningContracts


def behavior_slots(
    settings: TaskSettings, unsupported: dict[str, str], seed: int
) -> list[str]:
    """Complete rounds keep the configured order. Draw extra slots without replacement."""
    enabled = settings.behaviors or {}
    feasible = [name for name in enabled if name not in unsupported]
    if not feasible or not unsupported.keys() <= enabled.keys():
        raise ValueError("Behavior quotas require a feasible selection")
    rounds, extra = divmod(settings.families * settings.plans_per_family, len(feasible))
    return feasible * rounds + Random(seed).sample(sorted(feasible), extra)


def behavior_quotas(
    settings: TaskSettings,
    slots: list[str],
    plans: list[TaskPlan],
    rejections: list[PlanRejection],
) -> dict:
    assignments = {f"{name}_{index:03}": name for index, name in enumerate(slots, 1)}
    accepted = Counter()
    rejected = Counter()
    for plan in plans:
        if plan.id not in assignments or plan.behavior_id != assignments[plan.id]:
            raise ValueError(f"Plan {plan.id!r} disagrees with the behavior allocation")
        accepted[plan.behavior_id] += 1
    for item in rejections:
        if item.plan_id not in assignments:
            raise ValueError(f"Unknown rejected behavior slot {item.plan_id!r}")
        rejected[assignments[item.plan_id]] += 1
    requested = Counter(slots)
    return {
        name: {
            "requested": requested[name],
            "proposed": accepted[name] + rejected[name],
            "accepted": accepted[name],
            "shortfall": requested[name] - accepted[name],
        }
        for name in settings.behaviors
    }


def plan_identity(plan: TaskPlan) -> str:
    return json.dumps(plan.model_dump(exclude={"id"}), sort_keys=True)


def plan_structure(plan: TaskPlan) -> str:
    """Compare the reads, decisions and writes an agent must perform.

    Changing a field, test literal, wording, or unused contextual record alone
    does not add a workflow. Distinct roles in one store represent separate reads.
    """
    if plan.behavior_kind == "general":
        return json.dumps(
            {
                "behavior": plan.behavior_id,
                "tools": sorted(plan.required_tool_ids),
                "entities": sorted(
                    item.entity
                    for item in plan.initial_conditions
                    if isinstance(item, RecordPresent)
                ),
            },
            sort_keys=True,
        )
    requirements = {item.role: item for item in plan.initial_conditions}
    names: dict[str, str] = {}
    counts: Counter[str] = Counter()

    def role_name(role: str) -> str:
        if role not in names:
            item = requirements[role]
            store = item.entity if isinstance(item, RecordPresent) else item.service_id
            counts[store] += 1
            names[role] = f"{store}#{counts[store]}"
        return names[role]

    writes = []
    for action in plan.writes:
        if isinstance(action, FieldChanged):
            operation = {"write": "field_changed", "target": role_name(action.role)}
        elif isinstance(action, RecordCreated):
            operation = {
                "write": "create_record",
                "target": action.entity,
                "fields_read": sorted(
                    role_name(v.role) for v in action.fields_from.values()
                ),
            }
        elif isinstance(action, SlackPosted):
            operation = {
                "write": "slack_reply" if action.in_thread else "slack_post",
                "target": role_name(action.channel_role),
            }
        else:
            operation = {
                "write": "reply" if action.reply_to_role else "send",
                "target": action.service_id,
                "recipient_read": role_name(action.recipient.role),
            }
        operation["value_read"] = role_name(action.value_from.role)
        if calc := action.calculation:
            operation["calculation"] = calc.operation
            operation["operand_read"] = role_name(calc.operand.role)
        if action.condition:
            operation["branch_read"] = role_name(action.condition.source.role)
            operation["alternate_read"] = role_name(action.condition.otherwise.role)
        writes.append(operation)
    operation = writes[0] if len(writes) == 1 else {"writes": writes}
    return json.dumps(
        {"tools": sorted(plan.required_tool_ids), **operation}, sort_keys=True
    )


def check_new_workflow(
    plan: TaskPlan, previous_plans: list[TaskPlan], excluded_structures: set[str]
) -> None:
    if plan_structure(plan) in excluded_structures:
        raise ValueError(
            "Another family already has this observable workflow. Select a different evidence source, write operation, or a real conditional branch with a different fallback. Changing field names, context records or recipients alone is insufficient."
        )
    for previous in previous_plans:
        if previous.id == plan.id:
            raise ValueError(f"Duplicate plan ID {plan.id!r}")
        if previous.model_dump(exclude={"id"}) == plan.model_dump(exclude={"id"}):
            raise ValueError(f"Exact duplicate of plan {previous.id!r}")


def summarize(plans: TaskPlans) -> tuple[dict[str, str], list[list[str]], dict]:
    signatures = {}
    exact = {}
    groups: dict[str, list[str]] = {}
    all_plans = [plan for family in plans.families for plan in family.plans]
    for family in plans.families:
        for plan in family.plans:
            identity = plan_identity(plan)
            if identity in exact:
                raise ValueError(f"Exact duplicate of plan {exact[identity]!r}")
            exact[identity] = plan.id
            signature = plan_structure(plan)
            signatures[plan.id] = f"{family.id} | {signature}"
            groups.setdefault(signature, []).append(plan.id)
    near_duplicates = [ids for ids in groups.values() if len(ids) > 1]
    coverage = {
        "families": {f.id: len(f.plans) for f in plans.families},
        "tools": dict(Counter(t for p in all_plans for t in p.required_tool_ids)),
        "capabilities": dict(
            Counter(c for p in all_plans for c in p.target_capabilities)
        ),
        "distinct_structures": len(groups),
        "conditional_plans": sum(
            any(
                isinstance(effect, WriteIntent) and effect.condition is not None
                for effect in plan.outcome_intents
            )
            for plan in all_plans
        ),
    }
    if any(p.behavior_id for p in all_plans):
        coverage["behaviors"] = dict(
            Counter(p.behavior_id for p in all_plans if p.behavior_id)
        )
    return signatures, near_duplicates, coverage


def check_coverage(
    world: PlanningContracts,
    options: TaskSettings,
    services: dict,
    bundle: TaskPlans,
    report: TaskPlanReport,
) -> None:
    report.signatures, report.near_duplicates, coverage = summarize(bundle)
    report.coverage.update(coverage)
    used_services = {
        tool.service_id
        for tool in world.catalog.tools
        if isinstance(tool, ProviderToolSpec) and tool.id in report.coverage["tools"]
    }
    for service_id, operations in services.items():
        if service_id not in used_services:
            report.warnings.append(
                f"No accepted task plan uses service {service_id!r} ({operations['app']})."
            )
    if report.near_duplicates:
        report.warnings.append(
            "Review near-duplicate plans with matching tools, state and outcome structure."
        )
    if (
        options.behaviors is None
        and options.families >= 5
        and (
            not report.coverage["conditional_plans"]
            or report.coverage["distinct_structures"] < options.families
        )
    ):
        raise ValueError(
            "Task generation missed the structural coverage or conditional-reasoning target"
        )
