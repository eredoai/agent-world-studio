"""Static task feasibility against one reviewed world revision."""

import json
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path

from ...artifacts import artifact_revision
from ...models import DomainField, EnumField, PolicySpec, ReferenceField, ScalarField
from ...runtime.world import WorldDefinition, load_world
from ...task_plans import (
    EvidencePresent,
    FieldChanged,
    RecordPresent,
    ResponseSent,
    TaskFamilyDraft,
    TaskPlan,
    TaskPlanManifest,
    TaskPlanReport,
    TaskPlans,
    Unchanged,
    ValueSource,
)
from .capabilities import ToolCapabilities

_PLACEHOLDER = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")


def require_review(world: WorldDefinition) -> None:
    manifest = world.manifest
    if (
        manifest.status != "passed"
        or manifest.reviewed_permissions_revision != manifest.world_revision
    ):
        raise ValueError(
            "Task planning requires a runtime-passed world with permissions reviewed for this exact revision"
        )


def _require_known(names: list[str], available: set[str], label: str) -> None:
    missing = sorted(set(names) - available)
    if missing:
        raise ValueError(f"Unknown {label}: {', '.join(missing)}")


def resolve_policies(world: WorldDefinition, plan: TaskPlan) -> list[PolicySpec]:
    policies = {p.id: p for p in world.company.policies}
    _require_known(plan.policy_ids, set(policies), "policies")
    selected = [policies[name] for name in plan.policy_ids]
    for policy in selected:
        if policy.enforcement != "reply_in_original_thread":
            raise ValueError(
                f"Policy {policy.id!r} has no supported deterministic enforcement"
            )
        if not any(
            isinstance(i, ResponseSent) and i.reply_to_role
            for i in plan.outcome_intents
        ):
            raise ValueError(
                f"Policy {policy.id!r} requires a response in the original email thread"
            )
    return selected


def check_family(world: WorldDefinition, family: TaskFamilyDraft) -> None:
    _require_known(
        [family.business_process_id],
        {p.id for p in world.company.business_processes},
        "business processes",
    )
    _require_known(family.required_entities, set(world.domain.entities), "entities")
    _require_known(
        family.required_services, {s.id for s in world.services.services}, "services"
    )


def check_plan(world: WorldDefinition, family: TaskFamilyDraft, plan: TaskPlan) -> None:
    domain = world.domain
    services = {s.id: s for s in world.services.services}
    catalog = {tool.id: tool for tool in world.catalog.tools}
    _require_known(plan.allowed_tool_ids, set(catalog), "allowed tools")
    resolve_policies(world, plan)
    tools = ToolCapabilities([catalog[name] for name in plan.required_tool_ids])
    used_tools: set[str] = set()
    used_evidence: set[str] = set()
    records = {
        c.role: c for c in plan.initial_conditions if isinstance(c, RecordPresent)
    }
    evidence = {
        c.role: c for c in plan.initial_conditions if isinstance(c, EvidencePresent)
    }
    _require_known(
        [r.entity for r in records.values()], set(domain.entities), "entities"
    )
    _require_known(
        family.required_entities,
        {r.entity for r in records.values()},
        "required family entities in plan",
    )

    bindings = set(_PLACEHOLDER.findall(plan.instruction_template))
    plain = _PLACEHOLDER.sub("", plan.instruction_template)
    if any(token in plain for token in ("{{", "}}", "{%", "{#")):
        raise ValueError(
            "Task instructions only support simple {{ role_id }} placeholders"
        )
    if bindings != set(plan.bindings_required):
        raise ValueError(
            "bindings_required must match the placeholders used in instruction_template"
        )
    _require_known(
        plan.bindings_required,
        {f"{r}_id" for r in records.keys() | evidence.keys()},
        "public role bindings",
    )

    for r in records.values():
        for name, role in r.references.items():
            field = domain.entities[r.entity].fields.get(name)
            target = records.get(role)
            if (
                not isinstance(field, ReferenceField)
                or target is None
                or field.target != target.entity
            ):
                raise ValueError(f"Invalid reference {r.role}.{name} to role {role!r}")

    def require_service(service_id: str, apps: set[str]) -> str:
        service = services.get(service_id)
        if service is None or service.app not in apps:
            raise ValueError(f"No supported application for service {service_id!r}")
        seed_schema = world.services.provider_seed_schema or {}
        properties = seed_schema.get("properties", {})
        if not service.seed_schema and (
            not isinstance(properties, dict) or service.app not in properties
        ):
            raise ValueError(f"Missing provider seeding contract for {service_id!r}")
        return service.app

    used_services = {e.service_id for e in evidence.values()}
    for item in evidence.values():
        require_service(item.service_id, {"gmail", "slack"})
        _require_known([item.subject_role], set(records), "evidence subject roles")
        if not tools.read_evidence(item.service_id):
            raise ValueError(
                f"Missing required evidence read tool for {item.service_id!r}"
            )

    def source_field(source: ValueSource) -> DomainField:
        if (record := records.get(source.role)) is not None:
            field = domain.entities[record.entity].fields.get(source.field)
            choices = tools.read_field(record.entity, source.field)
            if field is None or not choices:
                raise ValueError(
                    f"Missing readable field or required get tool for {record.entity}.{source.field}"
                )
            used_tools.update(choices)
            return field
        if (item := evidence.get(source.role)) is not None:
            supported = (
                {"content", "sender"}
                if services[item.service_id].app == "gmail"
                else {"content"}
            )
            _require_known([source.field], supported, "evidence fields")
            used_tools.update(tools.read_evidence(item.service_id))
            used_evidence.add(item.role)
            return ScalarField(type="string", required=True)
        raise ValueError(f"Unknown value source role {source.role!r}")

    def require_text(source: ValueSource) -> None:
        if source_field(source).type not in {"string", "enum"}:
            raise ValueError(f"Expected a text value at {source.role}.{source.field}")

    actions = [i for i in plan.outcome_intents if not isinstance(i, Unchanged)]
    if len(actions) != 1:
        raise ValueError(
            "Each plan requires one field_changed or response_sent outcome"
        )
    action = actions[0]
    require_text(action.value_from)
    if action.condition:
        condition = action.condition
        if condition.source.role not in records:
            raise ValueError("A branch condition must read a business record field")
        field = source_field(condition.source)
        valid = (
            (
                isinstance(field, EnumField)
                and condition.equals in field.values
                and len(field.values) >= 2
            )
            or (field.type == "string" and isinstance(condition.equals, str))
            or (field.type == "integer" and type(condition.equals) is int)
            or (field.type == "boolean" and type(condition.equals) is bool)
        )
        if not valid:
            raise ValueError("Branch test value is incompatible with its source field")
        if action.value_from == condition.otherwise:
            raise ValueError("Both conditional branches select the same source")
        require_text(condition.otherwise)
    if isinstance(action, FieldChanged):
        target = records.get(action.role)
        if target is None or action.field not in domain.writable_fields.get(
            target.entity, []
        ):
            raise ValueError(f"Unsupported writable field {action.role}.{action.field}")
        choices = tools.update_field(target.entity, action.field)
        if not choices:
            raise ValueError(
                f"Missing required single-field update tool for {target.entity}.{action.field}"
            )
        used_tools.update(choices)
        dest = ValueSource(role=action.role, field=action.field)
        if dest == action.value_from or (
            action.condition and dest == action.condition.otherwise
        ):
            raise ValueError("Copying a field to itself cannot produce a state change")
    else:
        require_service(action.service_id, {"gmail"})
        used_services.add(action.service_id)
        if action.reply_to_role is not None:
            source = evidence.get(action.reply_to_role)
            if source is None or source.service_id != action.service_id:
                raise ValueError(
                    "A reply must reference an email seeded in the same service"
                )
            if action.recipient != ValueSource(role=source.role, field="sender"):
                raise ValueError(
                    "The reply recipient must be the original email sender"
                )
            choices = tools.reply_email(action.service_id)
            operation = "reply"
        else:
            choices = tools.send_email(action.service_id)
            operation = "send"
        if not choices:
            raise ValueError(
                f"Missing required email {operation} tool for {action.service_id!r}"
            )
        used_tools.update(choices)
        require_text(action.recipient)
        if action.recipient.role in evidence and action.recipient.field != "sender":
            raise ValueError("An evidence recipient must use the email sender")
        if (
            action.recipient.role in records
            and source_field(action.recipient).type != "string"
        ):
            raise ValueError("An email recipient must use a string field")
    _require_known(
        family.required_services, used_services, "required family services in plan"
    )
    if extra := evidence.keys() - used_evidence:
        raise ValueError(
            f"Evidence roles do not contribute to the outcome: {sorted(extra)}"
        )
    if extra := set(plan.required_tool_ids) - used_tools:
        raise ValueError(
            f"Tools are marked required but unnecessary for this outcome: {sorted(extra)}"
        )


def plan_structure(plan: TaskPlan) -> str:
    """Compare the reads, decisions and writes an agent must perform.

    Changing a field, test literal, wording, or unused contextual record alone
    does not add a workflow. Distinct roles in one store represent separate reads.
    """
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

    action = next(i for i in plan.outcome_intents if not isinstance(i, Unchanged))
    if isinstance(action, FieldChanged):
        operation = {"write": "field_changed", "target": role_name(action.role)}
    else:
        operation = {
            "write": "reply" if action.reply_to_role else "send",
            "target": action.service_id,
            "recipient_read": role_name(action.recipient.role),
        }
    operation["value_read"] = role_name(action.value_from.role)
    if action.condition:
        operation["branch_read"] = role_name(action.condition.source.role)
        operation["alternate_read"] = role_name(action.condition.otherwise.role)
    return json.dumps(
        {"tools": sorted(plan.required_tool_ids), **operation}, sort_keys=True
    )


def summarize(plans: TaskPlans) -> tuple[dict[str, str], list[list[str]], dict]:
    signatures = {}
    exact = {}
    groups: dict[str, list[str]] = {}
    all_plans = [plan for family in plans.families for plan in family.plans]
    for family in plans.families:
        for plan in family.plans:
            identity = json.dumps(plan.model_dump(exclude={"id"}), sort_keys=True)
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
                isinstance(effect, (FieldChanged, ResponseSent))
                and effect.condition is not None
                for effect in plan.outcome_intents
            )
            for plan in all_plans
        ),
    }
    return signatures, near_duplicates, coverage


def validate_tasks(*, world_path: str | Path, plans_path: str | Path) -> TaskPlans:
    world = load_world(world_path)
    require_review(world)
    root = Path(plans_path).resolve()
    manifest = TaskPlanManifest.model_validate_json(
        (root / "manifest.json").read_bytes()
    )
    if (manifest.world_id, manifest.world_revision) != (
        world.manifest.world_id,
        world.manifest.world_revision,
    ):
        raise ValueError("Task plans reference a different world revision")
    if set(manifest.artifact_hashes) != {"tasks.json", "validation_report.json"}:
        raise ValueError(
            "Task plan manifest must hash tasks.json and validation_report.json"
        )
    assets = {}
    for name, digest in manifest.artifact_hashes.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Task-plan artifact outside its bundle: {name}")
        data = path.read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError(f"Task plan artifact hash mismatch for {name}")
        assets[name] = data
    if artifact_revision(manifest.artifact_hashes) != manifest.task_plans_revision:
        raise ValueError("Task plan revision mismatch")
    plans = TaskPlans.model_validate_json(assets["tasks.json"])
    report = TaskPlanReport.model_validate_json(assets["validation_report.json"])
    total = sum(len(f.plans) for f in plans.families)
    if (
        report.status != "passed"
        or (report.world_id, report.world_revision)
        != (manifest.world_id, manifest.world_revision)
        or report.accepted != total
        or report.rejected != len(report.rejections)
        or report.attempted != total + report.rejected
    ):
        raise ValueError("Task plan validation report disagrees with bundle contents")
    for family in plans.families:
        check_family(world, family)
        for plan in family.plans:
            check_plan(world, family, plan)
    if summarize(plans) != (report.signatures, report.near_duplicates, report.coverage):
        raise ValueError(
            "Task plan report signatures or coverage disagree with accepted plans"
        )
    return plans
