"""Replay private reference and negative trajectories through task-scoped tools."""

from ..app_providers.contracts import ToolFailure
from ..chronology import check_chronology, validate_rules
from ..initial_state import check_seeded_initial_state
from ..models import JsonObject
from ..runtime.session import WorldSession
from ..runtime.world import WorldDefinition
from ..scenarios import (
    InfeasibleScenario,
    ReplayResult,
    ScenarioArtifacts,
    ScenarioValidationReport,
    ToolCall,
    EmailSent,
    SlackMessageAdded,
    FieldEquals,
    NewRecord,
    PreserveUnrelated,
    OrderedValues,
    RecordCount,
    RecordExists,
    RecordReference,
)
from .predicates import evaluate_invariant
from .scoring import verify


def call(session: WorldSession, action: ToolCall) -> JsonObject:
    result = session.execute(action.tool_id, action.arguments)
    if isinstance(result, ToolFailure):
        raise InfeasibleScenario(
            f"{action.tool_id}: {result.error.code}: {result.error.message}"
        )
    if not isinstance(result.payload, dict):
        raise InfeasibleScenario(f"Expected object result from {action.tool_id}")
    return result.payload


def validate_replays(
    world: WorldDefinition, artifacts: ScenarioArtifacts
) -> ScenarioValidationReport:
    solution = artifacts.reference_solution
    cases = [
        ("reference", solution.actions, 1),
        ("no_op", [], 0),
        ("wrong_outcome", solution.wrong_actions, 0),
        ("unrelated_mutation", solution.side_effect_actions, 0),
    ]
    replays = []
    baseline = None
    chronology = []
    validate_rules(artifacts.scenario.chronology, world.domain)
    for name, actions, expected in cases:
        with world.open_session(
            domain_seed=artifacts.domain_rows,
            provider_seed=artifacts.provider_seed,
            allowed_tool_ids=artifacts.task.allowed_tool_ids,
        ) as session:
            initial = session.state()
            if baseline is None:
                baseline = initial
                check_seeded_initial_state(
                    artifacts, world.domain, initial["domain"], initial["provider"]
                )
                chronology = check_chronology(
                    artifacts.scenario.chronology,
                    artifacts.scenario.clock,
                    initial["domain"],
                    artifacts.verifier.provider,
                    initial["provider"],
                )
                for assertion in artifacts.verifier.assertions:
                    if isinstance(
                        assertion,
                        (RecordCount, RecordExists, RecordReference, OrderedValues),
                    ):
                        checked = evaluate_invariant(assertion, initial)
                        if not checked.passed:
                            raise InfeasibleScenario(
                                f"Initial condition failed: {checked.model_dump_json()}"
                            )
            elif initial != baseline:
                raise InfeasibleScenario(
                    "Independent sessions opened with different observable state"
                )
            for action in actions:
                call(session, action)
            score = verify(scenario=artifacts, initial=initial, final=session.state())
            if score.score != expected:
                raise InfeasibleScenario(
                    f"{name} scored {score.score}, expected {expected}: {score.assertions}"
                )
            outcomes = {r.id: r.passed for r in score.assertions}
            target_ids = [
                a.id
                for a in artifacts.verifier.assertions
                if isinstance(a, (EmailSent, SlackMessageAdded, NewRecord))
                or isinstance(a, FieldEquals)
                and a.require_change
            ]
            preserved = next(
                a.id
                for a in artifacts.verifier.assertions
                if isinstance(a, PreserveUnrelated)
            )
            if name in ("no_op", "wrong_outcome") and all(
                outcomes[k] for k in target_ids
            ):
                raise InfeasibleScenario(
                    f"{name} unexpectedly satisfied the task outcome"
                )
            if name == "unrelated_mutation" and (
                outcomes[preserved] or not all(outcomes[k] for k in target_ids)
            ):
                raise InfeasibleScenario(
                    "Side-effect replay must satisfy the target and violate preservation"
                )
            replays.append(ReplayResult(case=name, **score.model_dump()))
            if name == "reference":
                session.reset()
                if session.state() != initial:
                    raise InfeasibleScenario("Reset did not restore the initial state")
    return ScenarioValidationReport(
        status="passed",
        replays=replays,
        chronology=chronology,
        evidence=[
            "Reference, no-op, wrong outcome, unrelated mutation and reset checked in independent sessions."
        ],
    )
