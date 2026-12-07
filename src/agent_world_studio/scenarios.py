"""Versioned scenario, agent task and private verifier contracts."""

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, ConfigDict, Field, JsonValue, model_validator

from .chronology import ChronologyRule, ChronologyObservation

from .models import (
    ContractModel,
    EntityName,
    FieldName,
    JsonObject,
    NonBlankText,
    Sha256Digest,
    Slug,
    ValidationReport,
)
from .runtime.domain_store import DomainRows
from .task_plans import FieldChanged, ResponseSent, ValueSource


class RealizedBranch(ContractModel):
    model_config = ConfigDict(strict=True)
    source: ValueSource
    equals: str | bool | int
    observed: str | bool | int | None
    matches: bool
    selected_source: ValueSource

    @classmethod
    def from_effect(
        cls, effect: FieldChanged | ResponseSent, observed: JsonValue
    ) -> Self:
        condition = effect.condition
        if condition is None:
            raise ValueError("A realized branch requires a conditional outcome")
        matches = (
            type(observed) is type(condition.equals) and observed == condition.equals
        )
        return cls(
            source=condition.source,
            equals=condition.equals,
            observed=observed,
            matches=matches,
            selected_source=effect.value_from if matches else condition.otherwise,
        )


class ScenarioSpec(ContractModel):
    id: Slug
    world_revision: Sha256Digest
    task_plan_id: Slug
    family_id: Slug
    state_revision: Sha256Digest
    verifier_revision: Sha256Digest
    parameters: JsonObject = Field(default_factory=dict)
    clock: AwareDatetime | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    chronology: list[ChronologyRule] = Field(
        default_factory=list, exclude_if=lambda rules: not rules
    )
    branch: RealizedBranch | None = Field(
        default=None, exclude_if=lambda branch: branch is None
    )
    sampling: list[JsonObject] = Field(
        default_factory=list, exclude_if=lambda groups: not groups
    )


class TaskSpec(ContractModel):
    scenario_id: Slug
    task_plan_id: Slug
    family_id: Slug
    instruction: NonBlankText
    required_tool_ids: list[NonBlankText]
    allowed_tool_ids: list[NonBlankText]
    difficulty: NonBlankText

    @model_validator(mode="after")
    def check_scope(self) -> Self:
        if not set(self.required_tool_ids) <= set(self.allowed_tool_ids):
            raise ValueError("Required tools must be included in the task scope")
        if len(set(self.allowed_tool_ids)) != len(self.allowed_tool_ids):
            raise ValueError("Duplicate task-scoped tool ID")
        return self


class RecordLocator(ContractModel):
    entity: EntityName
    record_id: NonBlankText


class FieldLocator(RecordLocator):
    field: FieldName


class FieldEquals(FieldLocator):
    id: Slug
    type: Literal["field_equals"] = "field_equals"
    expected: JsonValue
    require_change: bool = True


class RecordExists(RecordLocator):
    id: Slug
    type: Literal["record_exists"] = "record_exists"


class RecordCount(ContractModel):
    id: Slug
    type: Literal["record_count"] = "record_count"
    entity: EntityName
    expected: Annotated[int, Field(ge=0, strict=True)]


class RecordReference(FieldLocator):
    id: Slug
    type: Literal["record_reference"] = "record_reference"
    target: RecordLocator


class OrderedValues(ContractModel):
    id: Slug
    type: Literal["ordered_values"] = "ordered_values"
    earlier: FieldLocator
    later: FieldLocator
    comparison: Literal["numeric", "timestamp"]


class EmailSent(ContractModel):
    id: Slug
    type: Literal["email_sent"] = "email_sent"
    recipient: NonBlankText
    body: NonBlankText
    reply_to_message_id: NonBlankText | None = None


class PreserveUnrelated(ContractModel):
    id: Slug
    type: Literal["unchanged"] = "unchanged"


Assertion = Annotated[
    FieldEquals
    | EmailSent
    | PreserveUnrelated
    | RecordExists
    | RecordCount
    | RecordReference
    | OrderedValues,
    Field(discriminator="type"),
]


class VerifierSpec(ContractModel):
    format_version: Literal[1] = 1
    provider: NonBlankText
    scoring: Literal["all_required"] = "all_required"
    assertions: Annotated[list[Assertion], Field(min_length=1)]
    policy_assertions: dict[NonBlankText, Slug] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def check_assertions(self) -> Self:
        if len({item.id for item in self.assertions}) != len(self.assertions):
            raise ValueError("Duplicate verifier assertion ID")
        if not any(
            isinstance(item, EmailSent)
            or isinstance(item, FieldEquals)
            and item.require_change
            for item in self.assertions
        ):
            raise ValueError("Action tasks require an observable outcome")
        if sum(isinstance(item, PreserveUnrelated) for item in self.assertions) != 1:
            raise ValueError("Action tasks require one unrelated-state assertion")
        reply_assertions = {
            a.id
            for a in self.assertions
            if isinstance(a, EmailSent) and a.reply_to_message_id is not None
        }
        if not set(self.policy_assertions.values()) <= reply_assertions:
            raise ValueError(
                "Thread policy must bind an assertion checking the original message"
            )
        return self


class AssertionResult(ContractModel):
    id: Slug
    passed: bool
    evidence: str
    expected: JsonValue
    observed: JsonValue


class VerificationResult(ContractModel):
    score: Literal[0, 1]
    assertions: list[AssertionResult]


class ToolCall(ContractModel):
    tool_id: NonBlankText
    arguments: JsonObject


class ReferenceSolution(ContractModel):
    actions: Annotated[list[ToolCall], Field(min_length=1)]
    wrong_actions: Annotated[list[ToolCall], Field(min_length=1)]
    side_effect_actions: Annotated[list[ToolCall], Field(min_length=1)]


class ReplayResult(VerificationResult):
    case: Literal["reference", "no_op", "wrong_outcome", "unrelated_mutation"]


class ScenarioValidationReport(ValidationReport):
    chronology: list[ChronologyObservation] = Field(
        default_factory=list, exclude_if=lambda items: not items
    )
    replays: list[ReplayResult] = Field(default_factory=list)


class BundleValidationReport(ValidationReport):
    kind: Literal["scenario_bundle_validation"] = "scenario_bundle_validation"
    attempted: int
    accepted: int
    rejected: int
    families: list[str]
    rejections: dict[str, str]
    model_versions: dict[str, str]
    prompt_versions: dict[str, str]
    seed: int
    chronology: list[ChronologyRule] = Field(
        default_factory=list, exclude_if=lambda rules: not rules
    )
    source_bundle_revision: Sha256Digest | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    generation: JsonObject = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )


class ScenarioArtifacts(ContractModel):
    scenario: ScenarioSpec
    task: TaskSpec
    domain_rows: DomainRows
    provider_seed: JsonObject
    references: JsonObject
    verifier: VerifierSpec
    reference_solution: ReferenceSolution
    validation_report: ScenarioValidationReport


class InfeasibleScenario(ValueError):
    """A concrete task, its seed or its proposed solution failed validation."""
