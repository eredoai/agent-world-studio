"""Generate structured families and plans against a reviewed tool catalog."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from random import Random
from typing import Self

import httpx
from pydantic import (
    ModelWrapValidatorHandler,
    PrivateAttr,
    ValidationError,
    ValidationInfo,
    model_validator,
)

from ...artifacts import artifact_revision, check_new_output, hash_file, write_json
from ...config import WorldConfig, parse_world_config
from ...llm.client import (
    InvalidModelResponse,
    OpenAICompatibleGenerator,
    StructuredGenerator,
)
from ...llm.rendering import render_prompt
from ...models import ContractModel, DomainToolSpec, ModelSettings
from ...runtime.world import WorldDefinition, load_world
from ...task_plans import (
    FieldChanged,
    PlanRejection,
    ResponseSent,
    TaskFamilyDraft,
    TaskFamilySpec,
    TaskPlan,
    TaskPlanManifest,
    TaskPlanReport,
    TaskPlans,
)
from .capabilities import ToolCapabilities
from .choices import FamilyMenu, PlanChoice
from .validation import (
    check_family,
    check_plan,
    plan_structure,
    require_review,
    summarize,
)


@dataclass
class FamilyRequest:
    world: WorldDefinition
    count: int


class FamilyProposals(ContractModel):
    families: list[TaskFamilyDraft]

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
            FamilyMenu(request.world, family)
        return self


@dataclass
class PlanRequest:
    world: WorldDefinition
    family: TaskFamilyDraft
    plans: list[TaskPlan]
    report: TaskPlanReport
    menu: FamilyMenu
    plan_id: str
    excluded_structures: set[str]


class ProposedPlan(PlanChoice):
    _plan: TaskPlan = PrivateAttr()

    @model_validator(mode="wrap")
    @classmethod
    def check_proposal(
        cls, raw: object, handler: ModelWrapValidatorHandler[Self], info: ValidationInfo
    ) -> Self:
        request: PlanRequest = info.context
        request.report.attempted += 1
        try:
            choice = handler(raw)
            plan = request.menu.compile(choice, request.plan_id)
            check_plan(request.world, request.family, plan)
            if plan_structure(plan) in request.excluded_structures:
                raise ValueError(
                    "Another family already has this observable workflow. Select a different evidence source, write operation, or a real conditional branch with a different fallback. Changing field names, context records or recipients alone is insufficient."
                )
            for previous in request.plans:
                if previous.id == plan.id:
                    raise ValueError(f"Duplicate plan ID {plan.id!r}")
                if previous.model_dump(exclude={"id"}) == plan.model_dump(
                    exclude={"id"}
                ):
                    raise ValueError(f"Exact duplicate of plan {previous.id!r}")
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
            request.report.rejected += 1
            request.report.rejections.append(
                PlanRejection(
                    family_id=request.family.id,
                    plan_id=request.plan_id,
                    reason=reason,
                )
            )
            raise


def _world_context(
    world: WorldDefinition, family: TaskFamilyDraft | None = None
) -> dict:
    domain = world.domain
    catalog = world.catalog
    tools = ToolCapabilities(catalog.tools)
    entities = {}
    for name, entity in domain.entities.items():
        if family and name not in family.required_entities:
            continue
        reads = {}
        for tool in catalog.tools:
            if isinstance(tool, DomainToolSpec) and tool.entity == name:
                fields = [
                    f for f in entity.fields if tool.id in tools.read_field(name, f)
                ]
                if fields:
                    reads[tool.id] = fields
        entities[name] = {
            "fields": {
                n: f.model_dump(exclude_none=True) for n, f in entity.fields.items()
            },
            "get_tools": reads,
            "updates": {
                field: ids
                for field in domain.writable_fields.get(name, [])
                if (ids := tools.update_field(name, field))
            },
        }
    services = {}
    for service in world.services.services:
        if family and service.id not in family.required_services:
            continue
        if service.app not in {"gmail", "slack"}:
            continue
        read = tools.read_evidence(service.id)
        send = tools.send_email(service.id)
        reply = tools.reply_email(service.id)
        if read or send or reply:
            services[service.id] = {
                "app": service.app,
                "read_evidence": read,
                "send_email": send,
                "reply_email": reply,
            }
    return {"entities": entities, "services": services}


async def _generate(
    world: WorldDefinition,
    config: WorldConfig,
    output: Path,
    model: ModelSettings,
    generator: StructuredGenerator,
    report: TaskPlanReport,
) -> None:
    options = config.tasks
    seed = options.seed if options.seed is not None else config.generation.seed
    company = world.company
    context = _world_context(world)
    family_prompt = render_prompt(
        __package__,
        "families.jinja2",
        context={
            "company": company.name,
            "processes": [p.model_dump() for p in company.business_processes],
            "capabilities": context,
            "settings": options.model_dump(exclude_none=True),
            "seed": seed,
        },
        response_model=FamilyProposals,
    )
    drafts = await generator.generate(
        system_prompt=family_prompt.system,
        user_prompt=family_prompt.user,
        response_model=FamilyProposals,
        settings=model,
        validation_context=FamilyRequest(world, options.families),
    )
    families = []
    all_plans = []
    order = list(drafts.families)
    Random(seed).shuffle(order)
    failed_slots = []
    for family in order:
        plans = []
        menu = FamilyMenu(world, family)
        for index in range(options.plans_per_family):
            plan_id = f"{family.id}_{index + 1:03}"
            context = {
                "family": family.description,
                "required_services": family.required_services,
                "choices": menu.describe(),
                "seed": seed,
                "previous_plans": [
                    p.instruction_template.splitlines()[0:2] for p in plans
                ],
                "conditional": options.families >= 5
                and not any(
                    isinstance(o, (FieldChanged, ResponseSent)) and o.condition
                    for p in all_plans
                    for o in p.outcome_intents
                ),
                "previous_failure": None,
                "other_workflows": []
                if plans
                else sorted({plan_structure(p) for p in all_plans}),
            }
            for proposal_number in range(2):
                prompt = render_prompt(
                    __package__,
                    "plans.jinja2",
                    context=context,
                    response_model=ProposedPlan,
                )
                before = report.attempted
                try:
                    proposal = await generator.generate(
                        system_prompt=prompt.system,
                        user_prompt=prompt.user,
                        response_model=ProposedPlan,
                        settings=model,
                        validation_context=PlanRequest(
                            world,
                            family,
                            all_plans,
                            report,
                            menu,
                            plan_id,
                            set(context["other_workflows"]),
                        ),
                    )
                except InvalidModelResponse as error:
                    if report.attempted == before:
                        # A response that never parsed as JSON does not enter the model validator.
                        report.attempted += 1
                        report.rejected += 1
                        report.rejections.append(
                            PlanRejection(
                                family_id=family.id, plan_id=plan_id, reason=str(error)
                            )
                        )
                    context["previous_failure"] = str(error)
                    if proposal_number == 1:
                        failed_slots.append(plan_id)
                    continue
                plan = proposal._plan
                plans.append(plan)
                all_plans.append(plan)
                report.accepted += 1
                partial = TaskPlans(
                    families=[
                        *families,
                        TaskFamilySpec(**family.model_dump(), plans=plans),
                    ]
                )
                report.signatures, report.near_duplicates, report.coverage = summarize(
                    partial
                )
                write_json(output / "tasks.json", partial)
                break
            write_json(output / "validation_report.json", report)
        if plans:
            families.append(TaskFamilySpec(**family.model_dump(), plans=plans))
    if failed_slots:
        raise ValueError(
            f"Plan slots exhausted their bounded proposals: {', '.join(failed_slots)}"
        )
    bundle = TaskPlans(families=families)
    report.signatures, report.near_duplicates, report.coverage = summarize(bundle)
    if report.near_duplicates:
        report.warnings.append(
            "Review near-duplicate plans with matching tools, state and outcome structure."
        )
    if options.families >= 5 and (
        not report.coverage["conditional_plans"]
        or report.coverage["distinct_structures"] < options.families
    ):
        raise ValueError(
            "Task generation missed the structural coverage or conditional-reasoning target"
        )
    report.status = "passed"
    write_json(output / "tasks.json", bundle)
    write_json(output / "validation_report.json", report)
    hashes = {
        name: hash_file(output / name)
        for name in ("tasks.json", "validation_report.json")
    }
    manifest = TaskPlanManifest(
        world_id=report.world_id,
        world_revision=report.world_revision,
        task_plans_revision=artifact_revision(hashes),
        artifact_hashes=hashes,
        model_versions={"tasks": model.model},
        prompt_versions={"families": family_prompt.revision, "plans": prompt.revision},
        generation={
            "tasks": options.model_dump(mode="json", exclude_none=True),
            "model": model.model_dump(mode="json"),
            "seed": seed,
        },
        status="passed",
    )
    write_json(output / "manifest.json", manifest)


async def generate_tasks(
    *,
    world_path: str | Path,
    config: str | Path,
    output_dir: str | Path,
    generator: StructuredGenerator | None = None,
) -> Path:
    world = load_world(world_path)
    require_review(world)
    settings = parse_world_config(Path(config).read_bytes())
    model = settings.generation.model_for("tasks")
    output = check_new_output(Path(output_dir), [Path(world_path)])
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
        if generator is None:
            async with httpx.AsyncClient() as client:
                await _generate(
                    world,
                    settings,
                    output,
                    model,
                    OpenAICompatibleGenerator(client),
                    report,
                )
        else:
            await _generate(world, settings, output, model, generator, report)
    except (Exception, asyncio.CancelledError) as error:
        report.status = "failed"
        report.errors.append(str(error) or type(error).__name__)
        write_json(output / "validation_report.json", report)
        raise
    return output
