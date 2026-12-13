"""Construct a candidate for one task plan and variant, then request acceptance."""

from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from random import Random
from typing import Self

from pydantic import JsonValue, ValidationInfo, model_validator

from ...artifacts import digest_json
from ...config import WorldConfig
from ...llm.client import StructuredGenerator
from ...llm.rendering import render_prompt
from ...message_state import MESSAGE_STATE_VERSION
from ...models import ContractModel, NonBlankText
from ...runtime.seeds import stable_id
from ...runtime.world import WorldDefinition
from ...scenarios import (
    BundleValidationReport,
    EmailSent,
    FieldEquals,
    InfeasibleScenario,
    NewRecord,
    RealizedBranch,
    ReferenceSolution,
    ScenarioArtifacts,
    ScenarioSpec,
    ScenarioValidationReport,
    SlackMessageAdded,
    WorldBackground,
)
from ...task_plans import (
    CategoryParameter,
    EmailBodyMatch,
    EvidencePresent,
    FieldChanged,
    SlackPosted,
    TaskFamilySpec,
    TaskPlan,
)
from ...verification.acceptance import accept_scenario
from ...verification.email import email_body_matches
from ...verification.slack import slack_messages
from ..progress import StageProgress
from ..tasks.validation import resolve_policies
from ..verifiers import compile_verifier
from .applications import validate_evidence
from .general import general_scenario
from .instructions import render_task
from .reference import build_solution
from .resources import ScenarioResources
from .sampling import date_ordering
from .starting import behavior_state, family_state


@dataclass(frozen=True)
class NegativeRequest:
    expected: str
    current: JsonValue
    body_match: EmailBodyMatch = "exact"


class NegativeCase(ContractModel):
    wrong_value: NonBlankText

    @model_validator(mode="after")
    def check_distinct(self, info: ValidationInfo) -> Self:
        request: NegativeRequest = info.context
        if self.wrong_value == request.current or email_body_matches(
            self.wrong_value, request.expected, request.body_match
        ):
            raise ValueError(
                "Negative case must differ from the current and required values"
            )
        return self


async def generate_case(
    world: WorldDefinition,
    family: TaskFamilySpec,
    plan: TaskPlan,
    variant: int,
    config: WorldConfig,
    generator: StructuredGenerator,
    report: BundleValidationReport,
    resources: ScenarioResources | None = None,
    background: WorldBackground | None = None,
    progress: StageProgress = nullcontext,
) -> ScenarioArtifacts:
    resources = resources or ScenarioResources(config.scenarios)
    scenario_id = f"{plan.id}-v{variant:03}"
    with progress(f"generating initial state for {scenario_id}"):
        seed = f"{report.seed}:{world.manifest.world_revision}:{scenario_id}"
        sample = Random(seed)
        parameters = {
            param.name: sample.choice(param.values)
            if isinstance(param, CategoryParameter)
            else sample.randint(param.min, param.max)
            for param in family.parameter_definitions
        }
        days = world.company.scale.historical_days if world.company.scale else None
        historical_days = 1 if days is None else days
        if plan.behavior_kind == "general":
            if background is None:
                raise InfeasibleScenario("A general task requires saved company data")
            return await general_scenario(
                world,
                family,
                plan,
                scenario_id,
                seed,
                historical_days,
                parameters,
                background,
                config,
                generator,
                report,
                progress,
                resources,
            )
        policies = resolve_policies(world, plan)
        effects = plan.writes
        if not effects:
            raise InfeasibleScenario("The verifier needs a substantive write outcome")
        effect = effects[0]
        decision = next((step for step in effects if step.condition is not None), None)
        evidence = [
            r for r in plan.initial_conditions if isinstance(r, EvidencePresent)
        ]
        provider = next(iter(world.manifest.provider_versions))
        distractor_id = stable_id(seed, "_distractor")
        if plan.behavior_kind is not None:
            if background is None:
                raise InfeasibleScenario(
                    "Behavior-directed plans require a saved company population"
                )
            state = await behavior_state(
                world,
                plan,
                scenario_id,
                seed,
                historical_days,
                evidence,
                provider,
                background,
                config,
                generator,
                report,
            )
        else:
            state = await family_state(
                world,
                family,
                plan,
                scenario_id,
                variant,
                parameters,
                seed,
                historical_days,
                evidence,
                provider,
                distractor_id,
                background,
                config,
                generator,
                report,
            )
        rows, ids, facts, signals = state.rows, state.ids, state.facts, state.signals
        layout, provider_seed = state.layout, state.provider_seed
        other_channel = (
            f"C{distractor_id[:10]}" if isinstance(effect, SlackPosted) else None
        )
        if state.search_result is not None:
            distractor_id = state.search_result.other_topic.id
        thread_timestamps = {}
        if any(isinstance(step, SlackPosted) for step in effects):
            thread_timestamps = {
                m["channel_id"]: m["ts"]
                for m in slack_messages(provider_seed["slack"], provider)
            }
    with progress(f"building the verifier for {scenario_id}"):
        verifier = compile_verifier(
            effect,
            additional=tuple(effects[1:]),
            thread_timestamps=thread_timestamps,
            ordering=tuple(
                date_ordering(state.sampling, layout.entities, ids, effects)
            ),
            provider=provider,
            entities=layout.entities,
            ids=ids,
            facts={**facts, **signals},
            rows=rows,
            references=layout.references,
            policies=policies,
        )
        target = verifier.assertions[0]
        assert isinstance(
            target, (FieldEquals, EmailSent, SlackMessageAdded, NewRecord)
        )
        if isinstance(target, FieldEquals):
            expected = target.expected
        elif isinstance(target, SlackMessageAdded):
            expected = target.text
        elif isinstance(target, NewRecord):
            expected = target.values[effect.field]
        else:
            expected = target.body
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
            validation_context=NegativeRequest(
                expected,
                current,
                target.body_match if isinstance(target, EmailSent) else "exact",
            ),
        )
    with progress(f"building the reference solution for {scenario_id}"):
        public_ids = {req.role: ids[req.role] for req in plan.initial_conditions}
        app_names = {svc.id: svc.app for svc in world.services.services}
        task = render_task(
            plan=plan,
            family_id=family.id,
            scenario_id=scenario_id,
            public_ids=public_ids,
            app_names=app_names,
            search=state.search_clues,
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
                        if req.role in state.sender_bindings
                        else {}
                    ),
                }
                for req in evidence
            },
        }
        if state.history:
            references["case_history"] = state.history
        if provider == "automationbench":
            references["message_state_version"] = MESSAGE_STATE_VERSION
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
            clock=state.clock,
            branch=RealizedBranch.from_effect(
                decision,
                facts[decision.condition.source.role][decision.condition.source.field],
            )
            if decision is not None
            else None,
            sampling=[group.model_dump(mode="json") for group in state.sampling],
        )

        def reference() -> ReferenceSolution:
            with world.open_session(
                domain_seed=rows,
                provider_seed=provider_seed,
                allowed_tool_ids=task.allowed_tool_ids,
            ) as session:
                validate_evidence(
                    session,
                    provider,
                    app_names,
                    evidence,
                    signals,
                    ids,
                    plan.required_tool_ids,
                )
                return build_solution(
                    world=world,
                    plan=plan,
                    effect=effect,
                    additional=tuple(effects[1:]),
                    ids=public_ids,
                    session=session,
                    wrong_value=negative.wrong_value,
                    search=state.search_clues,
                    selected=state.search_result,
                    distractor_id=distractor_id,
                    distractor_thread_ts=thread_timestamps.get(other_channel),
                )

        solution = await resources.provider(reference)
        artifacts = ScenarioArtifacts(
            plan=plan,
            scenario=scenario,
            task=task,
            domain_rows=rows,
            provider_seed=provider_seed,
            references=references,
            verifier=verifier,
            reference_solution=solution,
            validation_report=ScenarioValidationReport(status="unverified"),
        )
    with progress(f"replaying scenario {scenario_id}"):
        artifacts.validation_report = await resources.replay(
            partial(accept_scenario, world, artifacts)
        )
    return artifacts
