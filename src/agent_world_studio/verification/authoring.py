"""Authoring controls tie a grader to the public task and exercise alternate attempts."""

from typing import Literal

from pydantic import Field, PositiveInt

from ..artifacts import digest_json
from ..models import (
    ContractModel,
    FieldName,
    NonBlankText,
    NonNegativeCount,
    Sha256Digest,
    Slug,
)
from ..runtime.world import WorldDefinition
from ..scenarios import InfeasibleScenario, ScenarioArtifacts, ToolCall
from .judge import RubricDecision, RubricInput, RubricJudge
from .replay import probe_outcomes, validate_equivalent_actions


class Omission(ContractModel):
    actions: list[ToolCall]
    final_answer: str


class Prose(ContractModel):
    """A text field exercised in both the reference and equivalent delivery or write."""

    action: NonNegativeCount
    path: list[FieldName] = Field(min_length=1)

    def text(self, actions: list[ToolCall]) -> str:
        if self.action >= len(actions):
            raise InfeasibleScenario("Missing prose action in the positive control")
        value = actions[self.action].arguments
        for part in self.path:
            if not isinstance(value, dict) or part not in value:
                raise InfeasibleScenario(f"Missing prose argument {self.path}")
            value = value[part]
        if not isinstance(value, str) or not value.strip():
            raise InfeasibleScenario("Use concrete text for the prose control")
        return value.strip()


class Obligation(ContractModel):
    kind: Literal["effect", "process", "delivery", "final_answer"]
    clause: NonBlankText
    omission: Omission | None = None
    prose: Prose | None = None
    any_one: list[NonBlankText] | None = Field(default=None, min_length=2)


class AuthoringControls(ContractModel):
    obligations: dict[Slug, Obligation]
    rubric_justification: NonBlankText | None = None
    final_answer_clause: NonBlankText | None
    equivalent_actions: list[ToolCall] | None
    equivalent_answer: NonBlankText | None = None

    def check_clauses(self, instruction: str) -> None:
        final = [o for o in self.obligations.values() if o.kind == "final_answer"]
        if self.final_answer_clause is None:
            if final:
                raise InfeasibleScenario("Identify the requested final_answer_clause")
        elif self.final_answer_clause not in instruction or not any(
            self.final_answer_clause in o.clause for o in final
        ):
            raise InfeasibleScenario(
                "The requested final_answer_clause needs a matching final_answer check"
            )
        for key, obligation in self.obligations.items():
            if obligation.clause not in instruction:
                raise InfeasibleScenario(
                    f"{key} needs a verbatim public task or policy clause"
                )
            if obligation.omission is None and (
                obligation.kind != "final_answer" or len(final) > 1
            ):
                raise InfeasibleScenario(f"Provide an omission control for {key}")
            if obligation.any_one:
                choices = {option.casefold() for option in obligation.any_one}
                if len(choices) != len(obligation.any_one) or any(
                    choice not in obligation.clause.casefold() for choice in choices
                ):
                    raise InfeasibleScenario(f"{key} needs distinct public options")

    def _check_wording(self, item: ScenarioArtifacts) -> None:
        solution = item.reference_solution
        for key, obligation in self.obligations.items():
            if obligation.kind == "final_answer":
                alternate = self.equivalent_answer
                if (
                    alternate is None
                    and not obligation.any_one
                    and solution.final_answer.strip()
                    and solution.final_answer.strip() in obligation.clause
                ):
                    # A publicly prescribed literal has no equivalent paraphrase.
                    continue
                if not alternate or alternate.strip() == solution.final_answer.strip():
                    raise InfeasibleScenario(
                        f"Provide an equivalent final answer for {key}"
                    )
            elif text := obligation.prose:
                alternate = text.text(self.equivalent_actions or [])
                if alternate == text.text(solution.actions):
                    raise InfeasibleScenario(f"Rephrase the graded text for {key}")
                if (
                    self.equivalent_actions[text.action].tool_id
                    != solution.actions[text.action].tool_id
                ):
                    raise InfeasibleScenario(f"Rephrase {key} on the same write tool")
            elif obligation.any_one:
                raise InfeasibleScenario(f"Identify the graded prose field for {key}")
            else:
                continue
            if (
                obligation.any_one
                and sum(
                    option.casefold() in alternate.casefold()
                    for option in obligation.any_one
                )
                != 1
            ):
                raise InfeasibleScenario(
                    f"Demonstrate exactly one eligible option for {key}"
                )

    def validate_controls(
        self,
        world: WorldDefinition,
        item: ScenarioArtifacts,
        judge: RubricJudge | None,
    ) -> None:
        solution = item.reference_solution
        report = item.validation_report
        self._check_wording(item)
        for replay in report.replays:
            if replay.case == "no_op":
                for check in replay.assertions:
                    if check.id in self.obligations and check.passed:
                        raise InfeasibleScenario(
                            f"{check.id} passes without any action or answer. "
                            "Move starting conditions out of outcome checks."
                        )
        if self.equivalent_actions is not None or self.equivalent_answer is not None:
            validate_equivalent_actions(
                world,
                item,
                self.equivalent_actions or solution.actions,
                answer=self.equivalent_answer,
                judge=judge,
            )
            report.evidence.append(
                "Equivalent actions or answer satisfied all checks in an independent session."
            )
        final_checks = {
            key
            for key, obligation in self.obligations.items()
            if obligation.kind == "final_answer"
        }
        if final_checks:
            failed = probe_outcomes(
                world,
                item,
                solution.actions,
                answer="",
                case="withheld_answer",
                judge=judge,
            )
            if set(failed) != final_checks:
                raise InfeasibleScenario(
                    f"Withholding only the final answer must fail {sorted(final_checks)}, failed {failed}"
                )
            report.evidence.append(f"Withholding the final answer failed {failed}.")
        for key, obligation in self.obligations.items():
            if omission := obligation.omission:
                if (
                    obligation.kind == "final_answer"
                    and omission.actions != solution.actions
                ):
                    raise InfeasibleScenario(
                        f"Omitting {key} must retain the reference actions"
                    )
                if (
                    final_checks
                    and obligation.kind != "final_answer"
                    and omission.final_answer != solution.final_answer
                ):
                    raise InfeasibleScenario(
                        f"Omitting {key} must retain the final answer"
                    )
                failed = probe_outcomes(
                    world,
                    item,
                    omission.actions,
                    answer=omission.final_answer,
                    case=f"without_{key}",
                    judge=judge,
                )
                # Withholding a whole delivery also withholds the rubric's text.
                rubric = self.obligations.get("answer_rubric")
                coupled = (
                    key != "answer_rubric"
                    and rubric is not None
                    and rubric.prose is not None
                    and obligation.kind == rubric.kind == "delivery"
                    and obligation.clause == rubric.clause
                    and set(failed) == {key, "answer_rubric"}
                )
                if coupled:
                    delivery = solution.actions[rubric.prose.action].tool_id
                    coupled = sum(
                        a.tool_id == delivery for a in omission.actions
                    ) < sum(a.tool_id == delivery for a in solution.actions)
                if failed != [key] and not coupled:
                    raise InfeasibleScenario(
                        f"Omitting {key} must fail only that check, failed {failed}"
                    )
                report.evidence.append(f"Omitting {key} failed {failed}.")


class SavedControls(AuthoringControls):
    """Keep auxiliary judge decisions out of the model's proposal schema."""

    final_answer_clause: NonBlankText | None = None
    equivalent_actions: list[ToolCall] | None = None
    expected_evidence_rows: PositiveInt | None = None
    decisions: dict[Sha256Digest, RubricDecision] = Field(default_factory=dict)

    def validate_controls(
        self,
        world: WorldDefinition,
        item: ScenarioArtifacts,
        judge: RubricJudge | None,
    ) -> None:
        def decide(request: RubricInput) -> RubricDecision:
            key = digest_json(request.model_dump(mode="json"))
            if key not in self.decisions:
                if judge is None:
                    raise InfeasibleScenario(
                        "No saved authoring decision for this exact rubric input"
                    )
                self.decisions[key] = judge(request)
            else:
                item.validation_report.evidence.append(
                    f"Matched saved authoring decision for input digest {key}."
                )
            return self.decisions[key]

        super().validate_controls(world, item, decide)
