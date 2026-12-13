"""Construct the starting facts and native seeds for typed task plans."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from ...config import WorldConfig
from ...llm.client import StructuredGenerator
from ...llm.rendering import render_prompt
from ...models import JsonObject
from ...runtime.domain_store import DomainRows
from ...runtime.seeds import scenario_time
from ...runtime.world import WorldDefinition
from ...scenarios import BundleValidationReport, WorldBackground
from ...task_plans import (
    EvidencePresent,
    RecordPresent,
    ResponseSent,
    SlackPosted,
    TaskFamilySpec,
    TaskPlan,
)
from .applications import build_evidence, gmail_sender_bindings
from .case_population import CasePopulation, CaseRequest
from .records import (
    ContentRequest,
    Layout,
    ScenarioContent,
    layout_for,
    plan_branch,
)
from .history import case_history
from .sampling import SamplingGroup
from .search import SearchClues, SearchResult


@dataclass
class StartingState:
    layout: Layout
    rows: DomainRows
    ids: dict[str, str]
    facts: dict[str, JsonObject]
    signals: dict[str, JsonObject]
    provider_seed: JsonObject
    clock: datetime
    sampling: list[SamplingGroup]
    sender_bindings: dict[str, str]
    search_clues: SearchClues | None = None
    search_result: SearchResult | None = None
    history: JsonObject | None = None


async def family_state(
    world: WorldDefinition,
    family: TaskFamilySpec,
    plan: TaskPlan,
    scenario_id: str,
    variant: int,
    parameters: JsonObject,
    seed: str,
    historical_days: int,
    evidence: list[EvidencePresent],
    provider: str,
    distractor_id: str,
    background: WorldBackground | None,
    config: WorldConfig,
    generator: StructuredGenerator,
    report: BundleValidationReport,
) -> StartingState:
    effect = plan.writes[0]
    layout = layout_for(world.domain, plan)
    clock = scenario_time(seed, historical_days)
    decision = next((step for step in plan.writes if step.condition is not None), None)
    if decision is not None:
        layout.branch = plan_branch(
            world.domain, layout.entities, decision, variant, seed
        )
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
        validation_context=ContentRequest(
            world.domain,
            layout,
            {x.role for x in evidence},
            plan,
            seed,
            variant,
            historical_days,
        ),
    )
    materialized = content._materialized
    rows, ids, facts = materialized.rows, materialized.ids, materialized.facts
    if background is not None:
        for entity, records in background.domain_rows.items():
            rows.setdefault(entity, []).extend(records)
    sender_bindings = gmail_sender_bindings(
        world.domain, layout.entities, facts, world.services, evidence
    )
    other_channel = (
        f"C{distractor_id[:10]}" if isinstance(effect, SlackPosted) else None
    )
    provider_seed, signals = build_evidence(
        provider,
        world.services,
        evidence,
        materialized.evidence,
        ids,
        seed,
        historical_days=historical_days,
        sender_bindings=sender_bindings,
        background=background,
        unrelated_slack_channel=other_channel,
        unrelated_message_id=distractor_id
        if isinstance(effect, ResponseSent) and effect.reply_to_role
        else None,
    )
    return StartingState(
        layout,
        rows,
        ids,
        facts,
        signals,
        provider_seed,
        clock,
        content.sampling,
        sender_bindings,
    )


async def behavior_state(
    world: WorldDefinition,
    plan: TaskPlan,
    scenario_id: str,
    seed: str,
    historical_days: int,
    evidence: list[EvidencePresent],
    provider: str,
    background: WorldBackground,
    config: WorldConfig,
    generator: StructuredGenerator,
    report: BundleValidationReport,
) -> StartingState:
    roles = [r for r in plan.initial_conditions if isinstance(r, RecordPresent)]
    layout = Layout(
        {r.role: r.entity for r in roles}, {r.role: r.references for r in roles}
    )
    prompt = render_prompt(
        __package__,
        "case_population.jinja2",
        context={
            "scenario_id": scenario_id,
            "company": world.company.name,
            "record_roles": layout.entities,
            "task": plan.model_dump(mode="json"),
            "domain": world.domain.model_dump(mode="json"),
            "baseline": background.model_dump(mode="json"),
            "window_start": (
                background.as_of - timedelta(days=historical_days)
            ).isoformat(),
        },
        response_model=CasePopulation,
    )
    report.prompt_versions["case_population"] = prompt.revision
    proposal = await generator.generate(
        system_prompt=prompt.system,
        user_prompt=prompt.user,
        settings=config.generation.model_for("state"),
        response_model=CasePopulation,
        validation_context=CaseRequest(
            world.domain, plan, background, seed, historical_days
        ),
    )
    case = proposal.case
    provider_seed, _ = build_evidence(
        provider,
        world.services,
        [],
        {},
        {},
        seed,
        background=case.background,
        clock=background.as_of,
    )
    senders = gmail_sender_bindings(
        world.domain, layout.entities, case.facts, world.services, evidence
    )
    history = case_history(background, case.background)
    return StartingState(
        layout,
        case.background.domain_rows,
        case.ids,
        case.facts,
        case.signals,
        provider_seed,
        background.as_of,
        [],
        senders,
        proposal.search,
        case.search,
        history.model_dump(mode="json") if history.has_links else None,
    )
