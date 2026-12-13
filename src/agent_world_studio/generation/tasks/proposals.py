"""Bind family and workflow proposals to the selected world contracts."""

from dataclasses import dataclass
from typing import Self

from pydantic import (
    ModelWrapValidatorHandler,
    PrivateAttr,
    ValidationError,
    ValidationInfo,
    model_validator,
)

from ...models import ContractModel
from ...task_plans import PlanRejection, TaskFamilyDraft, TaskPlan, TaskPlanReport
from .capabilities import PlanningContracts
from .choices import FamilyMenu, PlanChoice
from .coverage import check_new_workflow
from .validation import can_branch_on, check_family, check_plan


@dataclass
class FamilyRequest:
    world: PlanningContracts
    count: int
    available_services: set[str]


class FamilyProposals(ContractModel):
    families: list[TaskFamilyDraft]
    conditional_family_id: str | None = None

    @model_validator(mode="after")
    def check_proposals(self, info: ValidationInfo) -> Self:
        request: FamilyRequest = info.context
        if (
            len(self.families) != request.count
            or len({f.id for f in self.families}) != request.count
        ):
            raise ValueError(
                f"Propose exactly {request.count} families with unique IDs"
            )
        for family in self.families:
            check_family(request.world, family)
            if (
                unavailable := set(family.required_services)
                - request.available_services
            ):
                raise ValueError(
                    f"Family {family.id!r} requires services without supported "
                    f"task-generation operations: {sorted(unavailable)}. "
                    f"Available services: {sorted(request.available_services)}."
                )
            menu = FamilyMenu(request.world, family)
            if family.id == self.conditional_family_id:
                if (
                    not any(
                        r.domain_field is not None and can_branch_on(r.domain_field)
                        for r in menu.reads.values()
                    )
                    or sum(r.kind in {"string", "enum"} for r in menu.reads.values())
                    < 2
                ):
                    raise ValueError(
                        "The conditional family needs a readable branch field and two text sources"
                    )
        family_ids = {f.id for f in self.families}
        if (
            request.count >= 5 or self.conditional_family_id is not None
        ) and self.conditional_family_id not in family_ids:
            raise ValueError("Choose conditional_family_id from the proposed families")
        return self


@dataclass
class PlanRequest:
    world: PlanningContracts
    family: TaskFamilyDraft
    plans: list[TaskPlan]
    report: TaskPlanReport
    menu: FamilyMenu
    plan_id: str
    excluded_structures: set[str]
    require_condition: bool
    validation_attempts: int = 0
    previous_failure: str | None = None

    def reject(self, reason: str) -> None:
        self.report.rejected += 1
        self.report.rejections.append(
            PlanRejection(family_id=self.family.id, plan_id=self.plan_id, reason=reason)
        )


class ProposedPlan(PlanChoice):
    _plan: TaskPlan = PrivateAttr()

    @model_validator(mode="wrap")
    @classmethod
    def check_proposal(
        cls, raw: object, handler: ModelWrapValidatorHandler[Self], info: ValidationInfo
    ) -> Self:
        request: PlanRequest = info.context
        request.validation_attempts += 1
        request.report.attempted += 1
        try:
            choice = handler(raw)
            if request.require_condition and not any(
                write.condition for write in (choice, *choice.then)
            ):
                raise ValueError(
                    "The designated conditional plan must include a condition"
                )
            plan = request.menu.compile(choice, request.plan_id)
            check_plan(request.world, request.family, plan)
            check_new_workflow(plan, request.plans, request.excluded_structures)
            choice._plan = plan
            return choice
        except ValueError as error:
            if isinstance(error, ValidationError):
                reason = "; ".join(
                    f"{'.'.join(map(str, issue['loc']))}: {issue['msg']}"
                    for issue in error.errors(include_input=False)
                )
            else:
                reason = str(error)
            request.reject(reason)
            raise
