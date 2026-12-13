"""Bind general and specialized behavior proposals to task families."""

from dataclasses import dataclass
from typing import Annotated, Self

from pydantic import Field, PrivateAttr, ValidationInfo, model_validator

from ...adjustments import DuplicateAdjustmentPolicy
from ...models import (
    ContractModel,
    DomainToolSpec,
    EntityName,
    FieldName,
    NonBlankText,
    ProviderToolSpec,
    ReferenceField,
)
from ...task_plans import (
    ArithmeticOperation,
    Calculation,
    EvidencePresent,
    InitialStateCheck,
    RecordPresent,
    ResponseSent,
    TaskFamilySpec,
    TaskPlan,
    Unchanged,
    ValueSource,
)
from .behaviors import Behavior, Operations
from .capabilities import (
    PlanningContracts,
    ToolCapabilities,
    essential_readers,
    readable_fields,
)
from .choices import public_instruction
from .validation import check_family, check_plan


@dataclass(frozen=True)
class BehaviorRequest:
    world: PlanningContracts
    operations: Operations
    behavior: Behavior
    plan_id: str
    family_id: str
    process_id: str | None
    previous: list[TaskPlan]


class BusinessProposal(ContractModel):
    goal: NonBlankText
    public_clues: NonBlankText
    starting_facts: NonBlankText
    success_condition: NonBlankText
    business_process_id: NonBlankText
    _family: TaskFamilySpec = PrivateAttr()

    @model_validator(mode="after")
    def check_goal(self, info: ValidationInfo) -> Self:
        req: BehaviorRequest = info.context
        if req.process_id and self.business_process_id != req.process_id:
            raise ValueError(
                f"Choose this family's business_process_id {req.process_id!r}"
            )
        if "{" in self.goal or "}" in self.goal:
            raise ValueError("Write the goal in plain language without placeholders")
        if any(
            self.goal == p.instruction_template.splitlines()[0] for p in req.previous
        ):
            raise ValueError("This business goal already appears in the family")
        return self

    def bind_family(
        self,
        req: BehaviorRequest,
        plan: TaskPlan,
        entities: list[str],
        services: list[str],
    ) -> None:
        family = TaskFamilySpec(
            id=req.family_id,
            description=self.goal,
            business_process_id=self.business_process_id,
            required_services=services,
            required_entities=entities,
            required_capabilities=plan.target_capabilities,
            reasoning_dimensions=[req.behavior.id],
            state_requirement_templates=[self.starting_facts],
            outcome_intents=[self.success_condition],
            plans=[plan],
        )
        check_family(req.world, family)
        check_plan(req.world, family, plan)
        self._family = family


class GeneralBehaviorProposal(BusinessProposal):
    policy_ids: list[NonBlankText] = Field(default_factory=list)
    initial_state_checks: list[InitialStateCheck] = Field(default_factory=list)
    required_read_fields: dict[
        EntityName, Annotated[list[FieldName], Field(min_length=1)]
    ]
    records: dict[FieldName, EntityName] = Field(default_factory=dict)
    public_record_roles: list[FieldName] = Field(default_factory=list)
    required_tool_ids: Annotated[list[NonBlankText], Field(min_length=1)]
    additional_tool_ids: list[NonBlankText] = Field(default_factory=list)

    @model_validator(mode="after")
    def bind(self, info: ValidationInfo) -> Self:
        req: BehaviorRequest = info.context
        tools = {tool.id: tool for tool in req.world.catalog.tools}
        selected = [*self.required_tool_ids, *self.additional_tool_ids]
        if unknown := set(selected) - tools.keys():
            raise ValueError(
                f"Choose tool IDs from the approved catalog. Unknown: {sorted(unknown)}"
            )
        scoped = [tools[name] for name in selected]
        required = ToolCapabilities([tools[name] for name in self.required_tool_ids])
        if required.creation_schemas("adjustment_requests"):
            policy = DuplicateAdjustmentPolicy.bind(
                req.world.company.policies, req.world.domain
            )
            if policy is not None:
                if policy.id not in self.policy_ids:
                    raise ValueError(
                        "Adjustment creation requires the duplicate_adjustments policy"
                    )
                if not any(
                    self.records.get(check.left.role) == "trips"
                    for check in self.initial_state_checks
                ):
                    raise ValueError(
                        "Adjustment creation requires a starting condition on the trip"
                    )
        visible = {
            (tool.entity, field)
            for tool in scoped
            if isinstance(tool, DomainToolSpec)
            for field in readable_fields(tool)
        }
        missing = sorted(
            f"{entity}.{field}"
            for entity, fields in self.required_read_fields.items()
            for field in fields
            if (entity, field) not in visible
        )
        if missing:
            raise ValueError(
                f"The selected tools cannot read these required fields: {missing}"
            )
        entities = sorted(
            {
                *self.records.values(),
                *(tool.entity for tool in scoped if isinstance(tool, DomainToolSpec)),
            }
        )
        services = sorted(
            {tool.service_id for tool in scoped if isinstance(tool, ProviderToolSpec)}
        )
        plan = TaskPlan(
            id=req.plan_id,
            behavior_id=req.behavior.id,
            behavior_kind="general",
            behavior_guidance=req.behavior.guidance,
            public_record_roles=self.public_record_roles,
            policy_ids=self.policy_ids,
            initial_state_checks=self.initial_state_checks,
            public_clues=self.public_clues,
            starting_facts=self.starting_facts,
            success_condition=self.success_condition,
            instruction_template=self.goal,
            bindings_required=[],
            target_capabilities=[req.behavior.id],
            difficulty_target="easy",
            initial_conditions=[
                RecordPresent(type="record_present", role=role, entity=entity)
                for role, entity in self.records.items()
            ],
            required_tool_ids=self.required_tool_ids,
            allowed_tool_ids=selected,
            outcome_intents=[],
        )
        self.bind_family(req, plan, entities, services)
        return self


class BehaviorProposal(BusinessProposal):
    service_id: NonBlankText
    recipient_field: str | None = None
    value_field: str | None = None
    operation: ArithmeticOperation | None = None
    operand_field: str | None = None
    subject_entity: str | None = None
    reply_text: NonBlankText | None = None

    @model_validator(mode="after")
    def bind(self, info: ValidationInfo) -> Self:
        req: BehaviorRequest = info.context
        behavior, ops = req.behavior, req.operations
        menu = ops.menu(behavior.kind)
        for name, options in menu.items():
            if getattr(self, name) not in options:
                raise ValueError(f"Choose {name} from {options}")
        evidence = []
        search = behavior.kind == "search"
        if search:
            if not self.reply_text or any(
                (
                    self.value_field,
                    self.operation,
                    self.operand_field,
                    self.recipient_field,
                )
            ):
                raise ValueError(
                    "For search choose a reply_text and subject_entity, with no value or recipient fields or calculation"
                )
            if self.reply_text.casefold() in self.goal.casefold():
                raise ValueError(
                    "Keep the acknowledgement out of the draft search goal; it is rendered separately"
                )
            entities = [self.subject_entity]
            email_role = "request_email"
            evidence.append(
                EvidencePresent(
                    type="evidence_present",
                    role=email_role,
                    service_id=self.service_id,
                    subject_role=self.subject_entity,
                    description=self.public_clues,
                )
            )
            response = ResponseSent(
                type="response_sent",
                service_id=self.service_id,
                reply_to_role=email_role,
                recipient=ValueSource(role=email_role, field="sender"),
                value_from=ValueSource(role=email_role, field="content"),
                reply_text=self.reply_text,
            )
            tools = ops.search_services[self.service_id]
        else:
            calculation = behavior.kind == "calculate"
            if (self.operation is not None) != calculation or (
                self.operand_field is not None
            ) != calculation:
                raise ValueError(
                    "Specify an operation and operand_field only for calculate"
                )
            if self.subject_entity or self.reply_text:
                raise ValueError("Only search takes a subject_entity and reply_text")
            if self.value_field in (self.recipient_field, self.operand_field):
                raise ValueError(
                    "Choose distinct fields for the reported fact, recipient and second operand"
                )
            fields = [self.value_field, self.recipient_field]
            if calculation:
                fields.append(self.operand_field)
            sources = {}
            for key in fields:
                entity, name = key.split(".")
                sources[key] = ValueSource(role=entity, field=name)
            entities = list(dict.fromkeys(source.role for source in sources.values()))
            response = ResponseSent(
                type="response_sent",
                service_id=self.service_id,
                value_from=sources[self.value_field],
                recipient=sources[self.recipient_field],
                calculation=Calculation(
                    operation=self.operation, operand=sources[self.operand_field]
                )
                if calculation
                else None,
                body_match="standalone",
            )
            readers = [set(ops.readers[key]) for key in fields]
            tools = [ops.sends[self.service_id], *essential_readers(readers)]
        records = [
            RecordPresent(
                type="record_present",
                role=entity,
                entity=entity,
                references={
                    key: field.target
                    for key, field in req.world.domain.entities[entity].fields.items()
                    if isinstance(field, ReferenceField)
                    and field.target in entities
                    and field.target != entity
                },
            )
            for entity in entities
        ]
        initial = [*records, *evidence]
        plan = TaskPlan(
            id=req.plan_id,
            behavior_id=behavior.id,
            behavior_kind=behavior.kind,
            public_clues=self.public_clues,
            starting_facts=self.starting_facts,
            success_condition=self.success_condition,
            instruction_template=self.goal
            if search
            else public_instruction(self.goal, response, records, {}),
            bindings_required=[]
            if search
            else [f"{record.role}_id" for record in records],
            target_capabilities=[
                behavior.kind,
                "reply_in_original_thread" if search else "send_new_email",
            ],
            difficulty_target="easy",
            initial_conditions=initial,
            required_tool_ids=sorted(tools),
            allowed_tool_ids=sorted(tools),
            outcome_intents=[
                response,
                Unchanged(type="unchanged", scope="unrelated_records"),
            ],
        )
        self.bind_family(req, plan, entities, [self.service_id])
        return self


def merge_family(family: TaskFamilySpec, addition: TaskFamilySpec) -> None:
    for name in (
        "required_entities",
        "required_services",
        "required_capabilities",
        "reasoning_dimensions",
        "state_requirement_templates",
        "outcome_intents",
    ):
        setattr(
            family,
            name,
            list(dict.fromkeys([*getattr(family, name), *getattr(addition, name)])),
        )
    family.plans.extend(addition.plans)
