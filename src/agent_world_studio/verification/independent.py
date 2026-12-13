"""Two-stage scenario review. Neither stage runs during generation or replay."""

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from ..artifacts import digest_json, write_json
from ..models import (
    ContractModel,
    JsonObject,
    NonBlankText,
    PolicySpec,
    Sha256Digest,
    Slug,
    ToolSchema,
    WriteGrant,
)
from ..runtime.session import WorldState
from ..runtime.world import WorldDefinition
from ..scenarios import (
    InfeasibleScenario,
    ReferenceSolution,
    ScenarioArtifacts,
    VerifierSpec,
)


class Reviewer(ContractModel):
    kind: Literal["human", "model", "script"]
    name: NonBlankText
    revision: NonBlankText | None = None
    prompt_revision: NonBlankText | None = None


class ToolContract(ToolSchema):
    returns: JsonObject | None


class ReviewerOnly(ContractModel):
    initial_state: WorldState
    policies: list[PolicySpec]
    grants: list[WriteGrant]


class ReviewInput(ContractModel):
    instruction: NonBlankText
    tools: list[ToolContract]
    reviewer_only: ReviewerOnly


class Finding(ContractModel):
    clause: NonBlankText
    evidence: NonBlankText
    tool_path: list[NonBlankText]
    missing_facts: list[NonBlankText]
    missing_permissions: list[NonBlankText]


class Assessment(ContractModel):
    verdict: Literal["supported", "ambiguous", "blocked", "uncertain"]
    obligations: list[Finding] = Field(min_length=1)
    repair: NonBlankText | None

    def check(self, context: ReviewInput) -> None:
        tools = {tool.id for tool in context.tools}
        for finding in self.obligations:
            if finding.clause not in context.instruction:
                raise ValueError("Quote the obligation from the solver's instruction")
            if unknown := set(finding.tool_path) - tools:
                raise ValueError(f"Review cites unavailable tools {sorted(unknown)}")
            gaps = finding.missing_facts or finding.missing_permissions
            if not finding.tool_path and not gaps:
                raise ValueError("Provide a tool path or explain what is missing")
            if self.verdict == "supported" and gaps:
                raise ValueError("A supported verdict cannot have unresolved gaps")
        if self.verdict != "supported" and self.repair is None:
            raise ValueError("Recommend a repair or a check to resolve the uncertainty")


class ComparisonInput(ContractModel):
    context: ReviewInput
    assessment: Assessment
    reference: ReferenceSolution
    verifier: VerifierSpec


class Comparison(ContractModel):
    rationale: NonBlankText
    conflicts: list[NonBlankText]


class AssessmentRecord(ContractModel):
    scenario_id: Slug
    world_revision: Sha256Digest
    context_digest: Sha256Digest
    assessor: Reviewer
    assessment: Assessment


type ReviewRoute = Literal["clear", "repair", "human_review"]


class IndependentReview(AssessmentRecord):
    solution_digest: Sha256Digest
    comparator: Reviewer
    comparison: Comparison
    next_step: ReviewRoute


def _route(assessment: Assessment, comparison: Comparison) -> ReviewRoute:
    if comparison.conflicts or assessment.verdict == "uncertain":
        return "human_review"
    return "clear" if assessment.verdict == "supported" else "repair"


def _solution_digest(item: ScenarioArtifacts) -> str:
    return digest_json(
        {
            "reference": item.reference_solution.model_dump(mode="json"),
            "verifier": item.verifier.model_dump(mode="json"),
        }
    )


def _review_input(world: WorldDefinition, item: ScenarioArtifacts) -> ReviewInput:
    permissions = world.domain.write_permissions
    with world.open_session(
        domain_seed=item.domain_rows,
        provider_seed=item.provider_seed,
        allowed_tool_ids=item.task.allowed_tool_ids,
    ) as session:
        return ReviewInput(
            instruction=item.task.instruction,
            tools=[
                ToolContract(
                    id=t.id,
                    description=t.description,
                    parameters=t.parameters,
                    returns=t.returns,
                )
                for t in session.tools()
            ],
            reviewer_only=ReviewerOnly(
                initial_state=session.state(),
                policies=world.company.policies,
                grants=[
                    g for g in permissions.grants if g.role == permissions.default_role
                ]
                if permissions
                else [],
            ),
        )


def review_scenario(
    world: WorldDefinition,
    item: ScenarioArtifacts,
    *,
    assess: Callable[[ReviewInput], Assessment],
    assessor: Reviewer,
    compare: Callable[[ComparisonInput], Comparison],
    comparator: Reviewer,
    output_dir: Path,
) -> IndependentReview:
    """Save a private assessment before exposing the solution for comparison."""
    if item.scenario.world_revision != world.manifest.world_revision:
        raise ValueError("Scenario and review world revisions differ")
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    context = _review_input(world, item)
    # Keep the authoritative context independent of any edits in a callback.
    assessment = Assessment.model_validate_json(
        assess(context.model_copy(deep=True)).model_dump_json()
    )
    assessment.check(context)
    record = AssessmentRecord(
        scenario_id=item.scenario.id,
        world_revision=item.scenario.world_revision,
        context_digest=digest_json(context.model_dump(mode="json")),
        assessor=assessor,
        assessment=assessment,
    )
    write_json(output_dir / "assessment.json", record)

    revealed = ComparisonInput(
        context=context,
        assessment=assessment.model_copy(deep=True),
        reference=item.reference_solution.model_copy(deep=True),
        verifier=item.verifier.model_copy(deep=True),
    )
    solution_digest = _solution_digest(item)
    comparison = Comparison.model_validate_json(compare(revealed).model_dump_json())
    result = IndependentReview(
        **record.model_dump(),
        solution_digest=solution_digest,
        comparator=comparator,
        comparison=comparison,
        next_step=_route(assessment, comparison),
    )
    write_json(output_dir / "review.json", result)
    return result


def require_clear_review(
    world: WorldDefinition, item: ScenarioArtifacts, reviews: Path
) -> str:
    """Bind both private records to this exact case. Return only a digest for publication."""
    key = item.scenario.id
    folder = reviews / key
    first = folder / "assessment.json"
    final = folder / "review.json"
    if any(p.is_symlink() for p in (folder, first, final)):
        raise InfeasibleScenario("Independent review records must be local files")
    if not first.is_file() or not final.is_file():
        raise InfeasibleScenario("Missing complete independent review")
    try:
        record = AssessmentRecord.model_validate_json(first.read_bytes())
        review = IndependentReview.model_validate_json(final.read_bytes())
    except ValidationError as error:
        raise InfeasibleScenario("Invalid independent review record") from error
    if record.model_dump() != review.model_dump(
        include=set(AssessmentRecord.model_fields)
    ):
        raise InfeasibleScenario(
            "Independent review differs from the initial assessment"
        )
    context = _review_input(world, item)
    if (
        review.scenario_id != key
        or review.world_revision != world.manifest.world_revision
        or review.context_digest != digest_json(context.model_dump(mode="json"))
        or review.solution_digest != _solution_digest(item)
    ):
        raise InfeasibleScenario("Independent review inputs differ from the scenario")
    try:
        review.assessment.check(context)
    except ValueError as error:
        raise InfeasibleScenario("Invalid independent assessment") from error
    route = _route(review.assessment, review.comparison)
    if route != review.next_step:
        raise InfeasibleScenario("Inconsistent independent review decision")
    if route != "clear":
        raise InfeasibleScenario(f"Independent review requires {route}")
    return digest_json(review.model_dump(mode="json"))
