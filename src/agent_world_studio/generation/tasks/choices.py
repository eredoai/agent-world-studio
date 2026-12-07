"""Compile model-selected operations and source fields into a pinned plan."""

from dataclasses import dataclass

from pydantic import Field

from ...models import (
    ContractModel,
    DomainField,
    DomainToolSpec,
    NonBlankText,
    ProviderToolSpec,
    ReferenceField,
)
from ...runtime.world import WorldDefinition
from ...task_plans import (
    EvidencePresent,
    FieldChanged,
    RecordPresent,
    ResponseSent,
    TaskFamilyDraft,
    TaskPlan,
    Unchanged,
    ValueCondition,
    ValueSource,
)
from .capabilities import ToolCapabilities


class BranchChoice(ContractModel):
    source: str
    equals: str | int | bool
    otherwise: str


class PlanChoice(ContractModel):
    goal: NonBlankText
    action: str
    value_from: str
    recipient_from: str | None = None
    condition: BranchChoice | None = None
    additional_tool_ids: list[str] = Field(default_factory=list)
    policy_ids: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class ReadChoice:
    source: ValueSource
    tool: str
    kind: str
    domain_field: DomainField | None = None


@dataclass(frozen=True)
class ActionChoice:
    kind: str
    target: str
    field: str | None
    tool: str


def public_instruction(
    goal: str,
    effect: FieldChanged | ResponseSent,
    initial: list[RecordPresent | EvidencePresent],
    evidence_apps: dict[str, str],
) -> str:
    labels = {}
    locators = []
    for item in initial:
        if isinstance(item, RecordPresent):
            label = f"{item.entity.replace('_', ' ')} record"
            locator = f"{label.capitalize()} ID"
        else:
            app = evidence_apps[item.role]
            which = "Alternate" if item.role.endswith("_alternate") else "Primary"
            label = f"{which.lower()} {'Gmail message' if app == 'gmail' else 'Slack message'}"
            locator = f"{label[0].upper() + label[1:]} {'ID' if app == 'gmail' else 'channel ID'}"
        labels[item.role] = label
        locators.append(f"{locator}: {{{{ {item.role}_id }}}}")

    def source_name(source: ValueSource) -> str:
        field = source.field.replace("_", " ")
        if source.role in evidence_apps:
            field = {"sender": "sender address", "content": "message text"}[
                source.field
            ]
        return f"the {field} of the {labels[source.role]}"

    if isinstance(effect, FieldChanged):
        destination = source_name(ValueSource(role=effect.role, field=effect.field))
        instruction = f"Set {destination} to"
    elif effect.reply_to_role:
        instruction = f"Reply in the existing thread of the {labels[effect.reply_to_role]}. Set the entire reply body to"
    else:
        instruction = f"Send an email to {source_name(effect.recipient)}. Set the entire message body to"
    instruction += f" the exact value of {source_name(effect.value_from)}"
    if branch := effect.condition:
        instruction += f" when {source_name(branch.source)} equals {branch.equals!r}. Otherwise use {source_name(branch.otherwise)}"
    return "\n".join([goal, instruction + ". Preserve unrelated records.", *locators])


class FamilyMenu:
    def __init__(self, world: WorldDefinition, family: TaskFamilyDraft) -> None:
        self.records: list[RecordPresent] = []
        self.evidence: dict[str, EvidencePresent] = {}
        self.evidence_apps: dict[str, str] = {}
        self.policies = [p for p in world.company.policies if p.enforcement is not None]
        self.reads: dict[str, ReadChoice] = {}
        self.actions: dict[str, ActionChoice] = {}
        catalog = world.catalog.tools
        tools = ToolCapabilities(catalog)
        entities = world.domain.entities
        labels = {
            name: f"record_{i}"
            for i, name in enumerate(family.required_entities, start=1)
        }
        for name, role in labels.items():
            fields = entities[name].fields
            refs = {
                key: labels[f.target]
                for key, f in fields.items()
                if isinstance(f, ReferenceField)
                and f.target in labels
                and f.target != name
            }
            self.records.append(
                RecordPresent(
                    type="record_present", role=role, entity=name, references=refs
                )
            )
            for key, field in fields.items():
                if ids := tools.read_field(name, key):
                    self.reads[f"{role}.{key}"] = ReadChoice(
                        ValueSource(role=role, field=key), ids[0], field.type, field
                    )
                if ids := tools.update_field(name, key):
                    self.actions[f"update_{role}.{key}"] = ActionChoice(
                        "update", role, key, ids[0]
                    )

        service_map = {service.id: service for service in world.services.services}
        for n, service_id in enumerate(family.required_services, start=1):
            service = service_map[service_id]
            evidence_reads = tools.read_evidence(service_id)
            if service.app in {"gmail", "slack"} and evidence_reads:
                for suffix in ("primary", "alternate"):
                    role = f"{service.app}_{n}_{suffix}"
                    self.evidence[role] = EvidencePresent(
                        type="evidence_present",
                        role=role,
                        service_id=service_id,
                        subject_role=self.records[0].role,
                        description=f"{suffix.capitalize()} {service.app} evidence for {family.description}",
                    )
                    self.evidence_apps[role] = service.app
                    fields = (
                        ["content", "sender"] if service.app == "gmail" else ["content"]
                    )
                    for key in fields:
                        self.reads[f"{role}.{key}"] = ReadChoice(
                            ValueSource(role=role, field=key),
                            evidence_reads[0],
                            "string",
                        )
            if ids := tools.send_email(service_id):
                self.actions[f"send_email_{n}"] = ActionChoice(
                    "send", service_id, None, ids[0]
                )
            if ids := tools.reply_email(service_id):
                self.actions[f"reply_email_{n}"] = ActionChoice(
                    "reply", service_id, None, ids[0]
                )
        if not self.actions:
            raise ValueError(
                f"Family {family.id!r} has no supported write action on its required services/entities"
            )
        if not any(r.kind in {"string", "enum"} for r in self.reads.values()):
            raise ValueError(f"Family {family.id!r} has no observable text source")
        self.optional_tools = {
            t.id
            for t in catalog
            if (
                isinstance(t, DomainToolSpec)
                and t.entity in family.required_entities
                and "changes" not in t.parameters.get("properties", {})
            )
            or (
                isinstance(t, ProviderToolSpec)
                and t.service_id in family.required_services
                and t.native_name
                in {
                    "gmail_get_email_by_id",
                    "gmail_list_emails",
                    "gmail_find_email",
                    "slack_get_channel_messages",
                    "slack_list_channel_messages",
                    "slack_find_message",
                    "slack_get_message",
                }
            )
        }

    def describe(self) -> dict:
        return {
            "records": {r.role: r.entity for r in self.records},
            "evidence": {r: item.service_id for r, item in self.evidence.items()},
            "actions": {
                key: {"kind": a.kind, "target": a.target, "field": a.field}
                for key, a in self.actions.items()
            },
            "sources": {
                key: r.domain_field.model_dump(exclude_none=True)
                if r.domain_field
                else {"type": r.kind}
                for key, r in self.reads.items()
            },
            "optional_tools": sorted(self.optional_tools),
            "policies": [p.model_dump() for p in self.policies],
        }

    def compile(self, choice: PlanChoice, plan_id: str) -> TaskPlan:
        if choice.action not in self.actions:
            raise ValueError(f"Choose action from {list(self.actions)}")
        if "{{" in choice.goal or "{%" in choice.goal:
            raise ValueError(
                "Write a short business goal without placeholders; locators are supplied automatically"
            )
        action = self.actions[choice.action]
        required = {action.tool}
        used_evidence = set()
        read_stores: set[str] = set()

        def read(key: str) -> ValueSource:
            if key not in self.reads:
                raise ValueError(
                    f"Unknown source {key!r}. Choose one exact key from {list(self.reads)}"
                )
            item = self.reads[key]
            required.add(item.tool)
            if item.source.role in self.evidence:
                used_evidence.add(item.source.role)
                read_stores.add(self.evidence[item.source.role].service_id)
            else:
                read_stores.add("business_records")
            return item.source

        value = read(choice.value_from)
        condition = None
        if branch := choice.condition:
            source = read(branch.source)
            condition = ValueCondition(
                source=source, equals=branch.equals, otherwise=read(branch.otherwise)
            )
        if action.kind == "update":
            if choice.recipient_from is not None:
                raise ValueError("An update has no recipient_from")
            effect = FieldChanged(
                type="field_changed",
                role=action.target,
                field=action.field,
                value_from=value,
                condition=condition,
            )
        else:
            if not choice.recipient_from:
                raise ValueError(
                    "Email requires recipient_from, such as a seeded Gmail sender"
                )
            recipient = read(choice.recipient_from)
            effect = ResponseSent(
                type="response_sent",
                service_id=action.target,
                recipient=recipient,
                reply_to_role=recipient.role if action.kind == "reply" else None,
                value_from=value,
                condition=condition,
            )
        if unexpected := set(choice.additional_tool_ids) - self.optional_tools:
            raise ValueError(f"Unknown additional tools {sorted(unexpected)}")
        initial = [*self.records, *(self.evidence[r] for r in sorted(used_evidence))]
        capabilities = {
            "update": "update_business_field",
            "send": "send_new_email",
            "reply": "reply_in_original_thread",
        }
        targets = [capabilities[action.kind]]
        if "business_records" in read_stores:
            targets.append("read_business_fields")
        if used_evidence:
            targets.append("read_provider_evidence")
        if len(read_stores) > 1:
            targets.append("cross_service_retrieval")
        if condition:
            targets.append("conditional_reasoning")
        return TaskPlan(
            id=plan_id,
            instruction_template=public_instruction(
                choice.goal, effect, initial, self.evidence_apps
            ),
            bindings_required=[f"{r.role}_id" for r in initial],
            policy_ids=choice.policy_ids,
            target_capabilities=targets,
            difficulty_target="medium" if condition or used_evidence else "easy",
            initial_conditions=initial,
            required_tool_ids=sorted(required),
            allowed_tool_ids=sorted(required | set(choice.additional_tool_ids)),
            outcome_intents=[
                effect,
                Unchanged(type="unchanged", scope="unrelated_records"),
            ],
        )
