"""Request, retry and publish structured plans against a validated tool catalog."""

import asyncio
from contextlib import nullcontext
from itertools import batched
from pathlib import Path
from random import Random

from ...artifacts import check_new_output, write_json
from ...config import TaskSettings, WorldConfig, parse_workflow_config
from ...llm.budget import model_client
from ...llm.client import (
    InvalidModelResponse,
    OpenAICompatibleGenerator,
    StructuredGenerator,
)
from ...llm.rendering import render_prompt
from ...models import ModelSettings
from ...runtime.world import load_world
from ...task_plans import TaskFamilySpec, TaskPlan, TaskPlanReport, TaskPlans
from .. import gather_batch
from ..progress import StageProgress, generation_stage
from .capabilities import PlanningContracts, family_capabilities
from .choices import FamilyMenu
from .coverage import check_coverage, check_new_workflow, plan_structure, summarize
from .generate_behaviors import generate_behavior_plans
from .proposals import FamilyProposals, FamilyRequest, PlanRequest, ProposedPlan
from .storage import publish_plans, require_runtime_validation


async def _generate_family_plans(
    world: PlanningContracts,
    options: TaskSettings,
    output: Path,
    model: ModelSettings,
    generator: StructuredGenerator,
    report: TaskPlanReport,
    progress: StageProgress,
    seed: int,
    context: dict,
) -> tuple[TaskPlans, dict[str, str]]:
    company = world.company
    family_prompt = render_prompt(
        __package__,
        "families.jinja2",
        context={
            "company": company.name,
            "processes": [p.model_dump() for p in company.business_processes],
            "capabilities": context,
            "settings": options.model_dump(
                mode="json", exclude_none=True, exclude={"behavior_catalog"}
            ),
            "seed": seed,
        },
        response_model=FamilyProposals,
    )
    with progress("proposing task families"):
        drafts = await generator.generate(
            system_prompt=family_prompt.system,
            user_prompt=family_prompt.user,
            response_model=FamilyProposals,
            settings=model,
            validation_context=FamilyRequest(
                world, options.families, set(context["services"])
            ),
        )
    order = list(drafts.families)
    Random(seed).shuffle(order)
    by_family: dict[str, list[TaskPlan]] = {family.id: [] for family in order}
    all_plans: list[TaskPlan] = []
    failed_slots: list[str] = []
    prompt_versions = {"families": family_prompt.revision}

    def saved_plans() -> TaskPlans:
        return TaskPlans(
            families=[
                TaskFamilySpec(**family.model_dump(), plans=by_family[family.id])
                for family in order
                if by_family[family.id]
            ]
        )

    async def propose(request: PlanRequest) -> TaskPlan | str:
        family = request.family
        plans = by_family[family.id]
        request.excluded_structures = (
            set() if plans else {plan_structure(p) for p in all_plans}
        )
        prompt = render_prompt(
            __package__,
            "plans.jinja2",
            response_model=ProposedPlan,
            context={
                "family": family.description,
                "required_services": family.required_services,
                "choices": request.menu.describe(),
                "seed": seed,
                "previous_plans": [
                    p.instruction_template.splitlines()[:2] for p in plans
                ],
                "conditional": request.require_condition,
                "previous_failure": request.previous_failure,
                "other_workflows": sorted(request.excluded_structures),
            },
        )
        prompt_versions["plans"] = prompt.revision
        before = request.validation_attempts
        action = "retrying" if request.previous_failure is not None else "proposing"
        try:
            with progress(f"{action} task plan {request.plan_id}"):
                proposal = await generator.generate(
                    system_prompt=prompt.system,
                    user_prompt=prompt.user,
                    response_model=ProposedPlan,
                    settings=model,
                    validation_context=request,
                )
        except InvalidModelResponse as error:
            if request.validation_attempts == before:
                # Invalid JSON never reaches the model validator.
                report.attempted += 1
                request.reject(str(error))
            return str(error)
        return proposal._plan

    for group in batched(order, options.max_concurrency):
        menus = {family.id: FamilyMenu(world, family) for family in group}
        for index in range(options.plans_per_family):
            pending = [
                PlanRequest(
                    world,
                    family,
                    all_plans,
                    report,
                    menus[family.id],
                    f"{family.id}_{index + 1:03}",
                    set(),
                    family.id == drafts.conditional_family_id and index == 0,
                )
                for family in group
            ]
            for _ in range(2):
                candidates = await gather_batch(
                    [propose(request) for request in pending]
                )
                retry = []
                accepted: list[TaskPlan] = []
                for request, candidate in zip(pending, candidates, strict=True):
                    plans = by_family[request.family.id]
                    if accepted and isinstance(candidate, TaskPlan):
                        # Sibling proposals saw the same snapshot. Resolve conflicts in
                        # submission order before making either plan visible on disk.
                        try:
                            check_new_workflow(
                                candidate,
                                accepted,
                                set()
                                if plans
                                else {plan_structure(p) for p in accepted},
                            )
                        except ValueError as error:
                            candidate = str(error)
                            request.reject(candidate)
                    if isinstance(candidate, str):
                        request.previous_failure = candidate
                        retry.append(request)
                    else:
                        plans.append(candidate)
                        accepted.append(candidate)
                        report.accepted += 1
                if accepted:
                    all_plans.extend(accepted)
                    partial = saved_plans()
                    report.signatures, report.near_duplicates, report.coverage = (
                        summarize(partial)
                    )
                    write_json(output / "tasks.json", partial)
                write_json(output / "validation_report.json", report)
                pending = retry
                if not pending:
                    break
            failed_slots.extend(request.plan_id for request in pending)
    if failed_slots:
        raise ValueError(
            f"Plan slots exhausted their bounded proposals: {', '.join(failed_slots)}"
        )
    return saved_plans(), prompt_versions


async def _generate(
    world: PlanningContracts,
    config: WorldConfig,
    output: Path,
    model: ModelSettings,
    generator: StructuredGenerator,
    report: TaskPlanReport,
    progress: StageProgress,
    config_dir: Path,
) -> dict[str, int]:
    options = config.tasks
    seed = options.seed if options.seed is not None else config.generation.seed
    context = family_capabilities(world)
    for service in world.services.services:
        if options.behaviors is None and service.id not in context["services"]:
            report.warnings.append(
                f"Service {service.id!r} ({service.app}) has no supported task-generation operations."
            )
    if options.behaviors is not None:
        bundle, prompt_versions, required_reads = await generate_behavior_plans(
            world,
            options,
            model,
            generator,
            report,
            progress,
            seed,
            config_dir=config_dir,
        )
    else:
        required_reads = {}
        bundle, prompt_versions = await _generate_family_plans(
            world, options, output, model, generator, report, progress, seed, context
        )
    with progress("checking task plan coverage"):
        check_coverage(world, options, context["services"], bundle, report)
    with progress("writing task plan artifacts"):
        publish_plans(
            output,
            bundle,
            report,
            options=options,
            model=model,
            seed=seed,
            prompt_versions=prompt_versions,
            required_reads=required_reads,
        )

    return {
        "Task plans": report.accepted,
        "Families": len(bundle.families),
        "Rejected proposals": report.rejected,
    }


async def generate_tasks(
    *,
    world_path: str | Path | None = None,
    config: str | Path,
    output_dir: str | Path | None = None,
    generator: StructuredGenerator | None = None,
    progress: StageProgress = nullcontext,
) -> Path:
    with generation_stage(progress, "generating task plans") as summary:
        config_path = Path(config)
        workflow = parse_workflow_config(config_path.read_bytes())
        settings = workflow.world_config()
        if generator is not None and settings.generation.budget_file:
            raise ValueError("Cannot enforce a spending budget with a custom generator")
        layout = workflow.layout(config_path)
        source = Path(world_path) if world_path is not None else layout.world
        with progress("loading the world for task planning"):
            world = load_world(source)
            require_runtime_validation(world)
        model = settings.generation.model_for("tasks")
        output = check_new_output(
            Path(output_dir) if output_dir is not None else layout.task_plans, [source]
        )
        report = TaskPlanReport(
            world_id=world.manifest.world_id,
            world_revision=world.manifest.world_revision,
            status="running",
            warnings=[
                "Static feasibility only. Stage 03 verifies solvability and scoring through replay."
            ],
        )
        try:
            write_json(output / "validation_report.json", report)
            contracts = PlanningContracts.from_world(world)
            if generator is None:
                async with model_client(
                    settings.generation.budget_file, "generation"
                ) as client:
                    summary.counts = await _generate(
                        contracts,
                        settings,
                        output,
                        model,
                        OpenAICompatibleGenerator(client),
                        report,
                        progress,
                        config_path.parent,
                    )
            else:
                summary.counts = await _generate(
                    contracts,
                    settings,
                    output,
                    model,
                    generator,
                    report,
                    progress,
                    config_path.parent,
                )
        except (Exception, asyncio.CancelledError) as error:
            report.status = "failed"
            report.errors.append(str(error) or type(error).__name__)
            write_json(output / "validation_report.json", report)
            raise
        return output
