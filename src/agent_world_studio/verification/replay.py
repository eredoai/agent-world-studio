"""Replay private reference and negative trajectories through task-scoped tools."""

import json
import re
from calendar import Month
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import JsonValue

from ..app_providers.contracts import ToolFailure
from ..artifacts import digest_json
from ..chronology import check_chronology, validate_rules
from ..initial_state import check_seeded_initial_state
from ..models import JsonObject, ProviderToolSpec
from ..runtime.session import WorldSession, WorldState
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
from .judge import RubricDecision, RubricInput, RubricJudge
from .lookups import LookupEvidence
from .trajectory import resolve_arguments
from .visibility import check_rubric_visibility

_ISO_TIME = re.compile(
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d| UTC\b)?"
)
_NAMED_UTC_TIME = re.compile(
    r"\b([A-Za-z]+) (\d{1,2}), (\d{4}) at (\d{1,2}):(\d\d) UTC\b"
)


def _timestamps(value: JsonValue) -> set[datetime]:
    found = set()
    text = json.dumps(value)
    for literal in _ISO_TIME.findall(text):
        try:
            found.add(datetime.fromisoformat(literal.replace(" UTC", "Z")))
        except ValueError:
            # A message can quote an invalid timestamp as ordinary text.
            continue
    for name, day, year, hour, minute in _NAMED_UTC_TIME.findall(text):
        # Month names in the task are independent of the replay host's locale.
        month = Month.__members__.get(name.upper())
        if month is None:
            continue
        try:
            found.add(
                datetime(int(year), month, int(day), int(hour), int(minute), tzinfo=UTC)
            )
        except ValueError:
            continue
    return found


def _gmail_read_times(native: str, result: JsonValue) -> set[datetime]:
    """AutomationBench returns Gmail message dates as Unix milliseconds."""
    if not isinstance(result, dict):
        return set()
    if native in {"gmail_find_email", "gmail_list_emails"}:
        messages = result["messages"]
    elif native == "gmail_get_email_by_id":
        messages = [result["message"]]
    elif native == "gmail_get_thread" and result["thread"]:
        messages = result["thread"]["messages"]
    else:
        return set()
    return {
        datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=m["date"])
        for m in messages
        if "date" in m
    }


def _check_time_sources(item: ScenarioArtifacts, session: WorldSession) -> None:
    """An exact time imposed by the grader needs a source outside the private snapshot."""
    general = item.verifier.general
    assert general is not None
    required = _timestamps(general.model_dump(mode="json"))
    if not required:
        return
    known = _timestamps(item.task.instruction)
    gmail = {}
    for tool in session.tools():
        known.update(_timestamps(tool.description))
        known.update(_timestamps(tool.parameters))
        if item.verifier.provider == "automationbench" and isinstance(
            tool, ProviderToolSpec
        ):
            gmail[tool.id] = tool.native_name
    for call in session.trace:
        # Echoing an invented deadline back on a write receipt cannot establish it.
        supplied = _timestamps(call["arguments"])
        if missing := (supplied & required) - known:
            raise InfeasibleScenario(
                f"Graded timestamp {min(t.isoformat() for t in missing)} was used before discovery. "
                "State it in the task or retrieve it from a public tool first."
            )
        observed = _timestamps(call["result"])
        if native := gmail.get(call["tool_id"]):
            observed.update(_gmail_read_times(native, call["result"]))
        known.update(observed - supplied)
    if missing := required - known:
        raise InfeasibleScenario(
            f"Graded timestamp {min(t.isoformat() for t in missing)} lacks a public source"
        )


def _call_public(session: WorldSession, action: ToolCall) -> JsonValue:
    result = session.execute(action.tool_id, action.arguments)
    if isinstance(result, ToolFailure):
        raise InfeasibleScenario(
            f"{action.tool_id}: {result.error.code}: {result.error.message}"
        )
    return result.payload


def call(session: WorldSession, action: ToolCall) -> JsonObject:
    payload = _call_public(session, action)
    if not isinstance(payload, dict):
        raise InfeasibleScenario(f"Expected object result from {action.tool_id}")
    return payload


def _saved_control_judge(
    artifacts: ScenarioArtifacts,
    *,
    case: str,
    evidence: list[str],
    authoring_judge: RubricJudge | None = None,
) -> RubricJudge:
    decisions = {
        check.observed: RubricDecision(passed=check.passed, reason=check.evidence)
        for replay in artifacts.validation_report.replays
        for check in replay.assertions
        if check.id == "answer_rubric" and isinstance(check.observed, str)
    }

    def grade(item: RubricInput) -> RubricDecision:
        key = digest_json(item.model_dump(mode="json"))
        if key not in decisions:
            # A paraphrased delivery changes the rubric input even when the final
            # answer stays the same. Only authoring can judge a new input.
            if authoring_judge is not None:
                return authoring_judge(item)
            raise InfeasibleScenario(
                "No saved rubric decision for these exact control inputs"
            )
        evidence.append(
            f"Reused saved rubric decision for {case} (input digest {key})."
        )
        return decisions[key]

    return grade


type ReceiptObserver = Callable[[str, JsonObject, JsonValue], None]
type OutcomeCheck = Callable[[WorldState, WorldState, list[JsonObject], datetime], None]


def _play_general_actions(
    session: WorldSession,
    artifacts: ScenarioArtifacts,
    actions: list[ToolCall],
    *,
    reference: bool,
    observe_reference: ReceiptObserver | None,
    denial_evidence: list[str] | None = None,
) -> None:
    results: list[JsonValue] = []
    known = artifacts.task.instruction
    lookups = LookupEvidence(known, session.tools()) if reference else None
    private_ids = set(artifacts.references.get("private_ids", []))
    private_ids.update(
        row["id"] for table in artifacts.domain_rows.values() for row in table
    )
    for step, action in enumerate(actions):
        try:
            args = resolve_arguments(action.arguments, results)
        except ValueError as error:
            raise InfeasibleScenario(str(error)) from error
        if lookups is not None:
            lookups.check(step, action.tool_id, args)
            encoded = json.dumps(args, ensure_ascii=False)
            for key in private_ids:
                if key in encoded and key not in known:
                    raise InfeasibleScenario(
                        f"Reference used a private ID before discovering it: "
                        f"{key!r} at call {step} ({action.tool_id})"
                    )
        receipt = session.execute(action.tool_id, args)
        if isinstance(receipt, ToolFailure):
            error = receipt.error
            detail = f"{action.tool_id}: {error.code}: {error.message}"
            policy = artifacts.verifier.adjustment_policy
            if error.code == "duplicate_adjustment" and policy is not None:
                requests = session.state()["domain"]["adjustment_requests"]
                detail = policy.creation_conflict(requests, args["values"]) or detail
            # A denied write leaves an observable incorrect attempt. Keep its
            # position so subsequent independent actions can still be replayed.
            if (
                denial_evidence is not None
                and artifacts.validation_report.status == "passed"
                and policy is not None
                and error.code in {"permission_denied", "duplicate_adjustment"}
            ):
                denial_evidence.append(f"wrong_outcome denied call {step}: {detail}")
                results.append(receipt.model_dump(mode="json"))
                continue
            raise InfeasibleScenario(detail)
        result = receipt.payload
        results.append(result)
        if lookups is not None:
            lookups.observe(args, result)
            known += "\n" + json.dumps(result, ensure_ascii=False)
            if observe_reference is not None:
                observe_reference(action.tool_id, args, result)


def validate_adjustment_reference(
    world: WorldDefinition, artifacts: ScenarioArtifacts
) -> None:
    """Preflight adjustment policy violations without judging the authored route."""
    policy = artifacts.verifier.adjustment_policy
    if policy is None:
        raise ValueError("Adjustment preflight requires a bound policy")
    with world.open_session(
        domain_seed=artifacts.domain_rows,
        provider_seed=artifacts.provider_seed,
        allowed_tool_ids=artifacts.task.allowed_tool_ids,
    ) as session:
        actions = artifacts.reference_solution.actions
        if artifacts.verifier.general is not None:
            _play_general_actions(
                session, artifacts, actions, reference=False, observe_reference=None
            )
        else:
            for action in actions:
                call(session, action)
        if conflict := policy.conflict(
            artifacts.domain_rows, session.state()["domain"]
        ):
            raise InfeasibleScenario(conflict)


def probe_outcomes(
    world: WorldDefinition,
    artifacts: ScenarioArtifacts,
    actions: list[ToolCall],
    *,
    answer: str,
    case: str,
    judge: RubricJudge | None,
) -> list[str]:
    """Return failed assertion IDs from one independent authoring control."""
    with world.open_session(
        domain_seed=artifacts.domain_rows,
        provider_seed=artifacts.provider_seed,
        allowed_tool_ids=artifacts.task.allowed_tool_ids,
    ) as session:
        initial = session.state()
        _play_general_actions(
            session, artifacts, actions, reference=True, observe_reference=None
        )
        result = verify(
            scenario=artifacts,
            initial=initial,
            final=session.state(),
            final_answer=answer,
            trace=session.trace,
            judge=_saved_control_judge(
                artifacts,
                case=case,
                evidence=artifacts.validation_report.evidence,
                authoring_judge=judge,
            ),
        )
        return [a.id for a in result.assertions if not a.passed]


def validate_equivalent_actions(
    world: WorldDefinition,
    artifacts: ScenarioArtifacts,
    actions: list[ToolCall],
    *,
    answer: str | None = None,
    judge: RubricJudge | None = None,
) -> None:
    failed = probe_outcomes(
        world,
        artifacts,
        actions,
        answer=artifacts.reference_solution.final_answer if answer is None else answer,
        case="equivalent_actions",
        judge=judge,
    )
    if failed:
        raise InfeasibleScenario(
            f"Equivalent positive control failed checks {failed}. "
            "Check for unstated wording, tool sequence or target requirements."
        )


def validate_replays(
    world: WorldDefinition,
    artifacts: ScenarioArtifacts,
    *,
    judge: RubricJudge | None = None,
    observe_reference: ReceiptObserver | None = None,
    check_outcomes: OutcomeCheck | None = None,
    expected_evidence_rows: int | None = None,
) -> ScenarioValidationReport:
    solution = artifacts.reference_solution
    cases = [
        ("reference", solution.actions, 1),
        ("no_op", [], 0),
        ("wrong_outcome", solution.wrong_actions, 0),
    ]
    general = artifacts.verifier.general
    evidence = [
        "Reference and negative controls replayed in independent sessions. Reset restored the starting state."
    ]
    if solution.side_effect_actions:
        cases.append(("unrelated_mutation", solution.side_effect_actions, 0))
    elif general is None:
        raise InfeasibleScenario("Missing unrelated mutation control")
    if general is not None:
        if solution.search_alternatives:
            raise InfeasibleScenario("Thread-search controls require a search verifier")
        used = {a.tool_id for a in solution.actions}
        if missing := set(artifacts.task.required_tool_ids) - used:
            raise InfeasibleScenario(
                f"Reference must demonstrate required tools: {sorted(missing)}"
            )
    if alternatives := solution.search_alternatives:
        cases.extend(
            [
                ("older_thread", [alternatives.older_thread], 0),
                ("other_topic", [alternatives.other_topic], 0),
            ]
        )
    replays = []
    baseline = None
    reference_changed_state = False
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
                if general is not None and general.rubric is not None:
                    check_rubric_visibility(
                        artifacts,
                        initial,
                        session.tools(),
                        expected_evidence_rows=expected_evidence_rows,
                    )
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
            if general is not None:
                _play_general_actions(
                    session,
                    artifacts,
                    actions,
                    reference=name == "reference",
                    observe_reference=observe_reference,
                    denial_evidence=evidence if name == "wrong_outcome" else None,
                )
                answers = {
                    "reference": solution.final_answer,
                    "unrelated_mutation": solution.final_answer,
                    "wrong_outcome": solution.wrong_answer,
                }
                final_answer = answers.get(name, "")
            else:
                for action in actions:
                    call(session, action)
                final_answer = ""
            final = session.state()
            if name == "reference":
                reference_changed_state = final != initial
                if general is not None:
                    _check_time_sources(artifacts, session)
                    if check_outcomes is not None:
                        check_outcomes(
                            initial, final, session.trace, artifacts.scenario.clock
                        )
            elif (
                name == "wrong_outcome"
                and general is not None
                and artifacts.validation_report.status != "passed"
                and final == initial
                and (reference_changed_state or not final_answer.strip())
            ):
                raise InfeasibleScenario(
                    "The wrong outcome repeats the no-op. Demonstrate a distinct incorrect "
                    "write for a state change or a substantive wrong answer for a read-only task."
                )
            control_judge = judge
            if (
                general is not None
                and general.rubric
                and judge is None
                and artifacts.validation_report.status == "passed"
            ):
                control_judge = _saved_control_judge(
                    artifacts, case=name, evidence=evidence
                )
            score = verify(
                scenario=artifacts,
                initial=initial,
                final=final,
                final_answer=final_answer,
                trace=session.trace if general else None,
                judge=control_judge,
            )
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
            if general is not None:
                preserved = "unrelated_state"
                target_ids = [i for i in general.assertion_ids if i != preserved]
            else:
                preserved = next(
                    a.id
                    for a in artifacts.verifier.assertions
                    if isinstance(a, PreserveUnrelated)
                )
            if name in (
                "no_op",
                "wrong_outcome",
                "older_thread",
                "other_topic",
            ) and all(outcomes[k] for k in target_ids):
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
        evidence=evidence,
    )
