"""Request behavior plans, retry rejected proposals and collect them in slot order."""

from itertools import batched
from pathlib import Path

from ...config import TaskSettings
from ...llm.client import InvalidModelResponse, StructuredGenerator
from ...llm.rendering import render_prompt
from ...models import ModelSettings
from ...task_plans import PlanRejection, TaskPlanReport, TaskPlans
from .. import gather_batch
from ..progress import StageProgress
from .behavior_choices import (
    BehaviorProposal,
    BehaviorRequest,
    GeneralBehaviorProposal,
    merge_family,
)
from .behaviors import Operations, enabled_behaviors, general_menu, select_behaviors
from .capabilities import PlanningContracts
from .coverage import behavior_quotas, behavior_slots, plan_identity


async def generate_behavior_plans(
    world: PlanningContracts,
    settings: TaskSettings,
    model: ModelSettings,
    generator: StructuredGenerator,
    report: TaskPlanReport,
    progress: StageProgress,
    seed: int,
    *,
    config_dir: Path = Path("."),
) -> tuple[TaskPlans, dict[str, str], dict[str, dict[str, list[str]]]]:
    catalog_path = (
        config_dir / settings.behavior_catalog if settings.behavior_catalog else None
    )
    behaviors = enabled_behaviors(settings.behaviors, catalog_path)
    ops = Operations.from_world(world)
    feasible, unsupported = select_behaviors(world, ops, behaviors)
    report.unsupported_behaviors.update(unsupported)
    general = (
        general_menu(world) if any(b.kind == "general" for b in feasible) else None
    )
    if not feasible:
        raise ValueError(
            f"No feasible enabled behaviors: {report.unsupported_behaviors}"
        )
    versions = {}
    families = {}
    required_reads = {}
    selection = {b.id: b for b in feasible}
    slots = behavior_slots(settings, unsupported, seed)
    reserved = {}

    def request_for(family_index: int, slot: int) -> BehaviorRequest:
        behavior = selection[slots[slot]]
        family = families.get(family_index)
        return BehaviorRequest(
            world,
            ops,
            behavior,
            f"{behavior.id}_{slot + 1:03}",
            f"family_{family_index + 1:03}",
            family.business_process_id if family else None,
            family.plans if family else [],
        )

    async def propose(
        request: BehaviorRequest, slot: int, previous_failure: str | None = None
    ) -> BehaviorProposal | GeneralBehaviorProposal | str:
        behavior = request.behavior
        general_plan = behavior.kind == "general"
        response_model = GeneralBehaviorProposal if general_plan else BehaviorProposal
        prompt = render_prompt(
            __package__,
            "behavior.jinja2",
            response_model=response_model,
            context={
                "company": world.company.model_dump(mode="json"),
                "behavior_id": behavior.id,
                "behavior_kind": behavior.kind,
                "guidance": behavior.guidance,
                "selection": {b.id: b.description for b in feasible},
                "menu": general if general_plan else ops.menu(behavior.kind),
                "target_workflows": settings.target_workflows,
                "target_capabilities": settings.target_capabilities,
                "previous": [
                    p.instruction_template.splitlines()[0] for p in request.previous
                ],
                "process_id": request.process_id,
                "seed": seed,
                "slot": slot + 1,
            },
        )
        versions["behaviors"] = prompt.revision
        with progress(f"planning {request.plan_id}"):
            user_prompt = prompt.user
            if previous_failure:
                user_prompt += f"\nPropose a different task. Previous rejection: {previous_failure}"
            report.attempted += 1
            try:
                return await generator.generate(
                    system_prompt=prompt.system,
                    user_prompt=user_prompt,
                    response_model=response_model,
                    settings=model,
                    validation_context=request,
                )
            except InvalidModelResponse as error:
                return str(error)

    def reserve(
        index: int, proposal: BehaviorProposal | GeneralBehaviorProposal | str
    ) -> str | None:
        if isinstance(proposal, str):
            return proposal
        addition = proposal._family
        (plan,) = addition.plans
        identity = plan_identity(plan)
        if identity in reserved:
            return f"Exact duplicate of plan {reserved[identity]!r}"
        reserved[identity] = plan.id
        if isinstance(proposal, GeneralBehaviorProposal):
            required_reads[plan.id] = proposal.required_read_fields
        if index in families:
            merge_family(families[index], addition)
        else:
            families[index] = addition
        report.accepted += 1
        return None

    for plan_index in range(settings.plans_per_family):
        offset = plan_index * settings.families
        for group in batched(range(settings.families), settings.max_concurrency):
            pending = {i: request_for(i, offset + i) for i in group}
            failures = {}
            for _ in range(2):
                results = await gather_batch(
                    [
                        propose(request, offset + i, failures.get(i))
                        for i, request in pending.items()
                    ]
                )
                retry = {}
                # Reserve in slot order, independent of model response order.
                for index, proposal in zip(pending, results, strict=True):
                    request = pending[index]
                    if failure := reserve(index, proposal):
                        report.rejected += 1
                        report.rejections.append(
                            PlanRejection(
                                family_id=request.family_id,
                                plan_id=request.plan_id,
                                reason=failure,
                            )
                        )
                        failures[index] = failure
                        retry[index] = request
                pending = retry
                if not pending:
                    break
            for request in pending.values():
                report.warnings.append(
                    f"No valid proposal for behavior slot {request.plan_id}"
                )
    report.coverage["behavior_quotas"] = behavior_quotas(
        settings,
        slots,
        [p for f in families.values() for p in f.plans],
        report.rejections,
    )
    if not families:
        raise ValueError(
            f"No behavior plan passed validation. First rejection: {report.rejections[0].reason}"
        )
    plans = TaskPlans(families=[families[index] for index in sorted(families)])
    return plans, versions, required_reads
