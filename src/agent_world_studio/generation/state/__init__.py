"""Generate and publish validated scenario bundles from immutable worlds and plans."""

import asyncio
import sqlite3
from pathlib import Path
from random import Random
from typing import Self

import httpx
from pydantic import ValidationError, ValidationInfo, model_validator

from ...artifacts import digest_json, write_json
from ...chronology import ChronologyViolation, check_chronology, validate_rules
from ...config import WorldConfig, parse_world_config
from ...llm.client import (
    InvalidModelResponse,
    OpenAICompatibleGenerator,
    StructuredGenerator,
)
from ...llm.rendering import render_prompt
from ...models import ContractModel, NonBlankText
from ...runtime.world import WorldDefinition, load_world
from ...runtime.seeds import scenario_time, stable_id
from ...scenarios import (
    BundleValidationReport,
    EmailSent,
    FieldEquals,
    InfeasibleScenario,
    RealizedBranch,
    ScenarioArtifacts,
    ScenarioSpec,
    ScenarioValidationReport,
)
from ...task_plans import (
    EvidencePresent,
    CategoryParameter,
    FieldChanged,
    ResponseSent,
    TaskFamilySpec,
    TaskPlan,
)
from ...verification import validate_replays
from ..tasks import validate_tasks
from ..tasks.validation import resolve_policies
from ..verifiers import compile_verifier
from .applications import build_evidence, gmail_sender_bindings, validate_evidence
from .records import (
    ScenarioContent,
    bind_evidence,
    business_rows,
    layout_for,
    plan_branch,
)
from .instructions import render_task
from .reference import build_solution


class NegativeCase(ContractModel):
    wrong_value: NonBlankText

    @model_validator(mode="after")
    def check_distinct(self, info: ValidationInfo) -> Self:
        if self.wrong_value.strip() in info.context:
            raise ValueError(
                "Negative case must differ from the current and required values"
            )
        return self


async def _scenario(
    world: WorldDefinition,
    family: TaskFamilySpec,
    plan: TaskPlan,
    variant: int,
    config: WorldConfig,
    generator: StructuredGenerator,
    report: BundleValidationReport,
) -> ScenarioArtifacts:
    scenario_id = f"{plan.id}-v{variant:03}"
    policies = resolve_policies(world, plan)
    effects = [
        effect
        for effect in plan.outcome_intents
        if isinstance(effect, (ResponseSent, FieldChanged))
    ]
    if len(effects) != 1:
        raise InfeasibleScenario(
            "The verifier requires exactly one supported substantive outcome"
        )
    effect = effects[0]
    seed = f"{report.seed}:{world.manifest.world_revision}:{scenario_id}"
    sample = Random(seed)
    parameters = {
        param.name: sample.choice(param.values)
        if isinstance(param, CategoryParameter)
        else sample.randint(param.min, param.max)
        for param in family.parameter_definitions
    }
    layout = layout_for(world.domain, plan)
    historical_days = (
        (world.company.scale.historical_days or 1) if world.company.scale else 1
    )
    clock = scenario_time(seed, historical_days)
    rules = config.scenarios.chronology
    layout.branch = plan_branch(world.domain, layout.entities, effect, variant, seed)
    evidence = [
        item for item in plan.initial_conditions if isinstance(item, EvidencePresent)
    ]
    field_specs = {
        role: {
            k: v.model_dump(mode="json")
            for k, v in world.domain.entities[entity].fields.items()
            if v.type != "reference"
        }
        for role, entity in layout.entities.items()
    }
    prompt = render_prompt(
        __package__,
        "content.jinja2",
        context={
            "scenario_id": scenario_id,
            "seed": report.seed,
            "parameters": parameters,
            "company": world.company.name,
            "scale": world.company.scale.model_dump() if world.company.scale else {},
            "family": family.description,
            "task": plan.model_dump(mode="json"),
            "fields_by_role": field_specs,
            "scenario_clock": clock.isoformat(),
            "chronology": [
                {
                    **rule.model_dump(mode="json"),
                    "roles": [
                        role
                        for role, entity in layout.entities.items()
                        if entity == rule.entity
                    ],
                }
                for rule in rules
                if rule.entity in layout.entities.values()
            ],
            "evidence_roles": [x.role for x in evidence],
            "variant_branch": layout.branch.model_dump(mode="json")
            if layout.branch
            else None,
        },
        response_model=ScenarioContent,
    )
    report.prompt_versions["state"] = prompt.revision
    content = await generator.generate(
        system_prompt=prompt.system,
        user_prompt=prompt.user,
        response_model=ScenarioContent,
        settings=config.generation.model_for("state"),
        validation_context=(world.domain, layout, {x.role for x in evidence}),
    )
    rows, ids, facts = business_rows(
        world.domain, plan, layout, content, seed, variant, historical_days
    )
    provider = next(iter(world.manifest.provider_versions))
    sender_bindings = gmail_sender_bindings(
        world.domain, layout.entities, facts, world.services, evidence
    )
    provider_seed, signals = build_evidence(
        provider,
        world.services,
        evidence,
        bind_evidence(content.evidence, facts),
        ids,
        seed,
        historical_days=historical_days,
        sender_bindings=sender_bindings,
    )
    check_chronology(rules, clock, rows, provider, provider_seed)
    verifier = compile_verifier(
        effect,
        provider=provider,
        entities=layout.entities,
        ids=ids,
        facts={**facts, **signals},
        rows=rows,
        references=layout.references,
        policies=policies,
    )
    target = verifier.assertions[0]
    assert isinstance(target, (FieldEquals, EmailSent))
    expected = target.expected if isinstance(target, FieldEquals) else target.body
    current = (
        facts[effect.role].get(effect.field)
        if isinstance(effect, FieldChanged)
        else None
    )
    negative_prompt = render_prompt(
        "agent_world_studio.generation.verifiers",
        "negative.jinja2",
        context={
            "instruction": plan.instruction_template,
            "required_value": expected,
            "current_value": current,
            "family": family.description,
        },
        response_model=NegativeCase,
    )
    report.prompt_versions["verifiers"] = negative_prompt.revision
    negative = await generator.generate(
        system_prompt=negative_prompt.system,
        user_prompt=negative_prompt.user,
        settings=config.generation.model_for("verifiers"),
        response_model=NegativeCase,
        validation_context=(expected, current),
    )
    public_ids = {req.role: ids[req.role] for req in plan.initial_conditions}
    app_names = {svc.id: svc.app for svc in world.services.services}
    task = render_task(
        plan=plan,
        family_id=family.id,
        scenario_id=scenario_id,
        public_ids=public_ids,
        app_names=app_names,
        policies=policies,
    )
    references = {
        "roles": dict(ids),
        "records": {
            role: {"entity": entity, "id": ids[role]}
            for role, entity in layout.entities.items()
        },
        "applications": {
            req.role: {
                "service_id": req.service_id,
                "resource": "gmail_message"
                if app_names[req.service_id] == "gmail"
                else "slack_channel",
                "id": ids[req.role],
                "subject_id": ids[req.subject_role],
                **(
                    {
                        "sender_binding": {
                            "role": req.subject_role,
                            "id": ids[req.subject_role],
                            "field": "email",
                        }
                    }
                    if req.role in sender_bindings
                    else {}
                ),
            }
            for req in evidence
        },
    }
    scenario = ScenarioSpec(
        id=scenario_id,
        task_plan_id=plan.id,
        family_id=family.id,
        world_revision=world.manifest.world_revision,
        state_revision=digest_json(
            {"domain": rows, "provider": provider_seed, "references": references}
        ),
        verifier_revision=digest_json(verifier.model_dump(mode="json")),
        parameters=parameters,
        clock=clock if rules else None,
        chronology=rules,
        branch=RealizedBranch.from_effect(
            effect, facts[effect.condition.source.role][effect.condition.source.field]
        )
        if effect.condition
        else None,
        sampling=[group.model_dump(mode="json") for group in content.sampling],
    )
    with world.open_session(
        domain_seed=rows,
        provider_seed=provider_seed,
        allowed_tool_ids=task.allowed_tool_ids,
    ) as session:
        validate_evidence(
            session, provider, app_names, evidence, signals, ids, plan.required_tool_ids
        )
        solution = build_solution(
            world=world,
            plan=plan,
            effect=effect,
            ids=public_ids,
            session=session,
            wrong_value=negative.wrong_value,
            distractor_id=stable_id(seed, "_distractor"),
        )
    artifacts = ScenarioArtifacts(
        scenario=scenario,
        task=task,
        domain_rows=rows,
        provider_seed=provider_seed,
        references=references,
        verifier=verifier,
        reference_solution=solution,
        validation_report=ScenarioValidationReport(status="unverified"),
    )
    artifacts.validation_report = validate_replays(world, artifacts)
    return artifacts


async def generate_scenarios(
    *,
    world_path: str | Path,
    plans_path: str | Path,
    config: str | Path,
    output_dir: str | Path,
    generator: StructuredGenerator | None = None,
) -> Path:
    """Materialize variants, replay positive/negative cases, and publish accepted scenarios."""
    from ...runtime.bundle import begin_bundle, publish_bundle, write_scenario

    if generator is None:
        async with httpx.AsyncClient() as client:
            return await generate_scenarios(
                world_path=world_path,
                plans_path=plans_path,
                config=config,
                output_dir=output_dir,
                generator=OpenAICompatibleGenerator(client),
            )
    settings = parse_world_config(Path(config).read_bytes())
    root = begin_bundle(
        world_path=Path(world_path),
        plans_path=Path(plans_path),
        output_dir=Path(output_dir),
    )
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
        chronology=settings.scenarios.chronology,
        generation={
            "backend": settings.scenarios.backend,
            "variants_per_plan": settings.scenarios.variants_per_plan,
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
        validate_rules(report.chronology, world.domain)
        plans = validate_tasks(
            world_path=root / "world", plans_path=root / "task_plans"
        )
        write_json(root / "validation_report.json", report)
        for family in plans.families:
            for plan in family.plans:
                for variant in range(1, settings.scenarios.variants_per_plan + 1):
                    scenario_id = f"{plan.id}-v{variant:03}"
                    report.attempted += 1
                    try:
                        artifacts = await _scenario(
                            world, family, plan, variant, settings, generator, report
                        )
                    except (
                        ChronologyViolation,
                        InfeasibleScenario,
                        InvalidModelResponse,
                        sqlite3.IntegrityError,
                        ValidationError,
                    ) as error:
                        report.rejected += 1
                        report.rejections[scenario_id] = str(error)
                    else:
                        write_scenario(root, artifacts)
                        report.accepted += 1
                        if family.id not in report.families:
                            report.families.append(family.id)
                    write_json(root / "validation_report.json", report)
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
        return publish_bundle(root, report)
    except (Exception, asyncio.CancelledError) as error:
        report.status = "failed"
        report.errors.append(str(error) or type(error).__name__)
        write_json(root / "validation_report.json", report)
        raise
