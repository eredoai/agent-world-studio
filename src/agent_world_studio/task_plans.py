"""Portable task-family and task-plan contracts. No generation or provider imports."""

from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from .models import (
    ContractModel,
    EntityName,
    FieldName,
    NonBlankText,
    Sha256Digest,
    Slug,
)


class RecordPresent(ContractModel):
    type: Literal["record_present"]
    role: FieldName
    entity: EntityName
    references: dict[FieldName, FieldName] = Field(default_factory=dict)


class EvidencePresent(ContractModel):
    type: Literal["evidence_present"]
    role: FieldName
    service_id: NonBlankText
    subject_role: FieldName
    description: NonBlankText


Condition = Annotated[RecordPresent | EvidencePresent, Field(discriminator="type")]


class ValueSource(ContractModel):
    role: FieldName
    field: FieldName


Scalar = StrictStr | StrictInt | StrictFloat | StrictBool


class ScenarioDate(ContractModel):
    type: Literal["scenario_date"]
    format: Literal["date", "datetime"] = "date"


class FieldMatch(ContractModel):
    source: ValueSource
    equals: Scalar


class InitialStateCheck(ContractModel):
    reason: NonBlankText
    when: FieldMatch | None = None
    left: ValueSource
    op: Literal["eq", "lt", "le", "gt", "ge"]
    right: ValueSource | ScenarioDate | Scalar


class ValueCondition(ContractModel):
    source: ValueSource
    equals: str | bool | int
    otherwise: ValueSource


ArithmeticOperation = Literal["add", "subtract", "multiply"]


class Calculation(ContractModel):
    operation: ArithmeticOperation
    operand: ValueSource


class FieldChanged(ContractModel):
    type: Literal["field_changed"]
    role: FieldName
    field: FieldName
    value_from: ValueSource
    calculation: Calculation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    condition: ValueCondition | None = None


EmailBodyMatch = Literal["exact", "standalone"]


class ResponseSent(ContractModel):
    type: Literal["response_sent"]
    service_id: NonBlankText
    reply_to_role: FieldName | None = None
    recipient: ValueSource
    value_from: ValueSource
    calculation: Calculation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    body_match: EmailBodyMatch = Field(
        default="exact", exclude_if=lambda value: value == "exact"
    )
    condition: ValueCondition | None = None


class Unchanged(ContractModel):
    type: Literal["unchanged"]
    scope: Literal["unrelated_records"]


class SlackPosted(ContractModel):
    type: Literal["slack_posted"]
    service_id: NonBlankText
    channel_role: FieldName
    in_thread: bool
    value_from: ValueSource
    calculation: Calculation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    condition: ValueCondition | None = None


class RecordCreated(ContractModel):
    type: Literal["record_created"]
    entity: EntityName
    field: FieldName
    value_from: ValueSource
    fields_from: dict[FieldName, ValueSource] = Field(default_factory=dict)
    calculation: Calculation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    condition: ValueCondition | None = None


WriteIntent = FieldChanged | ResponseSent | SlackPosted | RecordCreated


Outcome = Annotated[WriteIntent | Unchanged, Field(discriminator="type")]


class TaskPlan(ContractModel):
    id: Slug
    instruction_template: NonBlankText
    bindings_required: list[FieldName]
    policy_ids: list[NonBlankText] = Field(default_factory=list)
    target_capabilities: Annotated[list[NonBlankText], Field(min_length=1)]
    difficulty_target: Literal["easy", "medium", "hard"]
    initial_conditions: Annotated[list[Condition], Field(min_length=1)]
    initial_state_checks: list[InitialStateCheck] = Field(default_factory=list)
    required_tool_ids: Annotated[list[NonBlankText], Field(min_length=1)]
    allowed_tool_ids: Annotated[list[NonBlankText], Field(min_length=1)]
    outcome_intents: Annotated[list[Outcome], Field(min_length=1)]
    status: Literal["planned"] = "planned"

    @property
    def writes(self) -> list[WriteIntent]:
        return [
            item for item in self.outcome_intents if not isinstance(item, Unchanged)
        ]

    @model_validator(mode="after")
    def check_ids(self) -> Self:
        for names in (
            self.bindings_required,
            self.policy_ids,
            self.required_tool_ids,
            self.allowed_tool_ids,
            [item.role for item in self.initial_conditions],
        ):
            if len(set(names)) != len(names):
                raise ValueError(f"Duplicate identifiers in {names!r}")
        if not set(self.required_tool_ids) <= set(self.allowed_tool_ids):
            raise ValueError("All required tools must be included in allowed_tool_ids")
        return self


class CategoryParameter(ContractModel):
    type: Literal["category"]
    name: FieldName
    values: Annotated[list[NonBlankText], Field(min_length=1)]


class IntegerParameter(ContractModel):
    type: Literal["integer"]
    name: FieldName
    min: int
    max: int

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.min > self.max:
            raise ValueError("Parameter minimum exceeds maximum")
        return self


Parameter = Annotated[CategoryParameter | IntegerParameter, Field(discriminator="type")]


class TaskFamilyDraft(ContractModel):
    id: Slug
    description: NonBlankText
    business_process_id: NonBlankText
    required_services: list[NonBlankText]
    required_entities: Annotated[list[EntityName], Field(min_length=1)]
    required_capabilities: Annotated[list[NonBlankText], Field(min_length=1)]
    reasoning_dimensions: Annotated[list[NonBlankText], Field(min_length=1)]
    parameter_definitions: list[Parameter] = Field(default_factory=list)
    state_requirement_templates: list[NonBlankText]
    outcome_intents: list[NonBlankText]

    @field_validator("required_entities", "required_services")
    @classmethod
    def unique_requirements(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)):
            raise ValueError("Family requirements must be unique")
        return values

    @field_validator("parameter_definitions")
    @classmethod
    def unique_parameters(cls, values: list[Parameter]) -> list[Parameter]:
        if len({value.name for value in values}) != len(values):
            raise ValueError("Duplicate family parameter names")
        return values


class TaskFamilySpec(TaskFamilyDraft):
    plans: Annotated[list[TaskPlan], Field(min_length=1)]


class TaskPlans(ContractModel):
    families: Annotated[list[TaskFamilySpec], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_ids(self) -> Self:
        if len({family.id for family in self.families}) != len(self.families):
            raise ValueError("Duplicate family IDs")
        ids = [p.id for f in self.families for p in f.plans]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate plan IDs")
        return self


class PlanRejection(ContractModel):
    family_id: str
    plan_id: str | None = None
    reason: NonBlankText


class TaskPlanReport(ContractModel):
    kind: Literal["task_plan_validation"] = "task_plan_validation"
    world_id: Slug
    world_revision: Sha256Digest
    status: Literal["running", "passed", "failed"]
    attempted: int = 0
    accepted: int = 0
    rejected: int = 0
    rejections: list[PlanRejection] = Field(default_factory=list)
    signatures: dict[str, str] = Field(default_factory=dict)
    near_duplicates: list[list[str]] = Field(default_factory=list)
    coverage: dict[str, JsonValue] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class TaskPlanManifest(ContractModel):
    kind: Literal["task_plans"] = "task_plans"
    format_version: Literal[1] = 1
    world_id: Slug
    world_revision: Sha256Digest
    task_plans_revision: Sha256Digest
    artifact_hashes: dict[str, Sha256Digest]
    model_versions: dict[str, str]
    prompt_versions: dict[str, str]
    generation: dict[str, JsonValue]
    status: Literal["passed"]
