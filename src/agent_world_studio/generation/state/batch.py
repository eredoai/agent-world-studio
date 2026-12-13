"""Schedule scenario variants and publish accepted cases in plan order."""

import asyncio
import sqlite3
from pathlib import Path

from pydantic import ValidationError

from ...artifacts import write_json
from ...chronology import ChronologyViolation
from ...config import WorldConfig
from ...llm.budget import BudgetError, scenario
from ...llm.client import InvalidModelResponse, StructuredGenerator
from ...runtime.bundle_writer import (
    publish_bundle,
    write_bundle_progress,
    write_scenario,
)
from ...runtime.world import load_world
from ...scenarios import BundleValidationReport, InfeasibleScenario, ScenarioArtifacts
from ...task_plans import TaskFamilySpec, TaskPlan
from .. import gather_batch
from ..progress import StageProgress
from ..tasks.storage import load_task_plans
from .background import build_background, load_or_generate_background
from .cases import generate_case
from .checkpoints import Checkpoints
from .resources import LimitedGenerator, ScenarioResources


async def generate_batch(
    settings: WorldConfig,
    root: Path,
    generator: StructuredGenerator,
    progress: StageProgress,
    source_world: Path,
    checkpoint_dir: Path | None = None,
) -> dict[str, int]:
    generation_models = {
        op: settings.generation.model_for(op) for op in ("state", "verifiers")
    }
    report = BundleValidationReport(
        status="unverified",
        attempted=0,
        accepted=0,
        rejected=0,
        families=[],
        rejections={},
        model_versions={op: model.model for op, model in generation_models.items()},
        prompt_versions={},
        generation={
            "backend": settings.scenarios.backend,
            "variants_per_plan": settings.scenarios.variants_per_plan,
            "max_concurrency": settings.scenarios.max_concurrency,
            **settings.scenarios.model_dump(
                include={
                    "max_model_concurrency",
                    "max_provider_concurrency",
                    "max_replay_concurrency",
                },
                exclude_none=True,
            ),
            "models": {
                op: model.model_dump(mode="json")
                for op, model in generation_models.items()
            },
        },
        seed=settings.scenarios.seed
        if settings.scenarios.seed is not None
        else settings.generation.seed,
    )
    try:
        world = load_world(root / "world")
        plans, manifest = load_task_plans(world, root / "task_plans")
        with progress("building the shared scenario background"):
            if any(p.behavior_id for family in plans.families for p in family.plans):
                background = await load_or_generate_background(
                    source_world, world, settings, generator, plans
                )
                report.published_by_behavior = {
                    p.behavior_id: 0
                    for family in plans.families
                    for p in family.plans
                    if p.behavior_id
                }
            else:
                background = build_background(
                    world.manifest.world_revision,
                    world.company,
                    world.domain,
                    world.services,
                )
            if background is not None:
                write_json(root / "background.json", background)
        write_json(root / "validation_report.json", report)
        limits = settings.scenarios
        limit = limits.max_concurrency
        resources = ScenarioResources(limits)
        generator = LimitedGenerator(generator, limits.max_model_concurrency or limit)
        checkpoints = (
            Checkpoints(
                checkpoint_dir,
                world,
                manifest.task_plans_revision,
                background,
                settings,
            )
            if checkpoint_dir
            else None
        )

        async def produce(
            family: TaskFamilySpec, plan: TaskPlan, variant: int
        ) -> ScenarioArtifacts | str:
            try:
                return await generate_case(
                    world,
                    family,
                    plan,
                    variant,
                    settings,
                    generator,
                    report,
                    resources,
                    background,
                    progress=progress,
                )
            except (
                ChronologyViolation,
                InfeasibleScenario,
                InvalidModelResponse,
                sqlite3.IntegrityError,
                ValidationError,
            ) as error:
                return str(error)

        variants = (
            (family, plan, variant)
            for family in plans.families
            for plan in family.plans
            for variant in range(1, settings.scenarios.variants_per_plan + 1)
        )
        passed_replays = 0
        accepted_families = set()
        completed = 0
        budget_error = None

        async def worker() -> None:
            nonlocal passed_replays, completed, budget_error
            # Workers draw directly from the lazy iterator. No task or future is
            # allocated for a queued variant until a worker is ready for it.
            for family, plan, variant in variants:
                key = f"{plan.id}-v{variant:03}"
                if budget_error is not None:
                    return
                report.attempted += 1
                result = checkpoints.load(key, plan, report) if checkpoints else None
                if result is None:
                    token = scenario.set(key)
                    try:
                        result = await produce(family, plan, variant)
                    except BudgetError as error:
                        # Other workers may still have paid replies to checkpoint.
                        budget_error = error
                        return
                    finally:
                        scenario.reset(token)
                    if checkpoints:
                        checkpoints.save(key, result, report)
                if isinstance(result, str):
                    report.rejected += 1
                    report.rejections[key] = result
                else:
                    with progress(f"writing scenario {key}"):
                        write_scenario(root, result)
                    report.accepted += 1
                    if plan.behavior_id:
                        report.published_by_behavior[plan.behavior_id] += 1
                    passed_replays += len(result.validation_report.replays)
                    if family.id not in accepted_families:
                        accepted_families.add(family.id)
                        report.families.append(family.id)
                completed += 1
                if completed % limit == 0:
                    write_bundle_progress(root, report)

        count = sum(len(f.plans) for f in plans.families) * limits.variants_per_plan
        await gather_batch([worker() for _ in range(min(limit, count))])
        if budget_error is not None:
            raise budget_error
        report.families = [f.id for f in plans.families if f.id in accepted_families]
        report.rejections = dict(sorted(report.rejections.items()))
        report.prompt_versions = dict(sorted(report.prompt_versions.items()))
        if authoring := report.generation.get("authoring"):
            report.generation["authoring"] = dict(sorted(authoring.items()))
        if not report.accepted:
            first_reason = next(
                iter(report.rejections.values()), "No task plans were supplied"
            )
            raise InfeasibleScenario(
                f"No scenario passed materialization and replay. First rejection: {first_reason}"
            )
        if report.accepted < 10 or len(report.families) < 3:
            report.warnings.append(
                "Stage 03 release evidence requires at least ten accepted scenarios across three families."
            )
        report.status = "passed"
        with progress("publishing the scenario bundle"):
            publish_bundle(root, report)
        return {
            "Published scenarios": report.accepted,
            "Rejected variants": report.rejected,
            "Passed replays": passed_replays,
        }
    except (Exception, asyncio.CancelledError) as error:
        report.status = "failed"
        report.errors.append(str(error) or type(error).__name__)
        write_json(root / "validation_report.json", report)
        raise
