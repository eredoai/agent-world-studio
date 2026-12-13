"""Common admission checks for generated scenarios and offline revalidation."""

from ..adjustments import POLICY_ID, DuplicateAdjustmentPolicy
from ..artifacts import digest_json
from ..generation.tasks.validation import resolve_policies
from ..initial_state import bound_record
from ..message_state import check_message_state
from ..runtime.world import WorldDefinition
from ..scenarios import (
    EmailSent,
    InfeasibleScenario,
    NewRecord,
    RealizedBranch,
    ScenarioArtifacts,
    ScenarioValidationReport,
)
from ..task_plans import RecordPresent, ResponseSent, TaskPlan, WriteIntent
from .authoring import AuthoringControls, SavedControls
from .judge import RubricJudge
from .replay import (
    OutcomeCheck,
    ReceiptObserver,
    validate_adjustment_reference,
    validate_replays,
)


def _check_policy_bindings(
    world: WorldDefinition, plan: TaskPlan, item: ScenarioArtifacts
) -> None:
    policies = resolve_policies(world, plan)
    if plan.behavior_kind == "general":
        for policy in policies:
            if policy.text not in item.task.instruction:
                raise InfeasibleScenario(
                    f"Public task is missing the saved text for policy {policy.id!r}"
                )
        return
    bindings = item.verifier.policy_assertions
    if set(bindings) != set(plan.policy_ids):
        raise InfeasibleScenario(
            f"Verifier policy IDs disagree with task plan {plan.id!r}"
        )
    if not policies:
        return

    reply = next(
        intent
        for intent in plan.outcome_intents
        if isinstance(intent, ResponseSent) and intent.reply_to_role
    )
    role = reply.reply_to_role
    try:
        message_id = item.references["roles"][role]
        resource = item.references["applications"][role]
        mailbox = item.provider_seed["gmail"]
        messages = (
            mailbox["users"]["default"]["messages"]
            if item.verifier.provider == "env0"
            else mailbox["messages"]
        )
    except (KeyError, TypeError) as error:
        raise InfeasibleScenario(
            f"Missing seeded reply evidence for role {role!r}"
        ) from error
    if (
        not isinstance(resource, dict)
        or not isinstance(message_id, str)
        or resource.get("resource") != "gmail_message"
        or resource.get("service_id") != reply.service_id
        or resource.get("id") != message_id
        or not isinstance(messages, list)
    ):
        raise InfeasibleScenario(f"Invalid seeded reply evidence for role {role!r}")
    originals = [
        m for m in messages if isinstance(m, dict) and m.get("id") == message_id
    ]
    if len(originals) != 1:
        raise InfeasibleScenario(
            f"Expected one original Gmail message for reply role {role!r}"
        )
    sender_name = "sender" if item.verifier.provider == "env0" else "from_"
    thread_key = "threadId" if item.verifier.provider == "env0" else "thread_id"
    if (
        not isinstance(originals[0].get(thread_key), str)
        or not originals[0][thread_key].strip()
    ):
        raise InfeasibleScenario(
            f"Original message for policy reply role {role!r} lacks a stable thread ID"
        )
    assertions = {a.id: a for a in item.verifier.assertions}
    for policy in policies:
        if policy.text not in item.task.instruction:
            raise InfeasibleScenario(
                f"Public task is missing the saved text for policy {policy.id!r}"
            )
        check = assertions[bindings[policy.id]]
        if (
            not isinstance(check, EmailSent)
            or check.reply_to_message_id != message_id
            or check.recipient != originals[0].get(sender_name)
        ):
            raise InfeasibleScenario(
                f"Policy {policy.id!r} does not check a reply to the seeded message and its sender"
            )


def _check_realized_branch(plan: TaskPlan, item: ScenarioArtifacts) -> None:
    branch = item.scenario.branch
    if branch is None:
        return
    effect = next(
        (e for e in plan.outcome_intents if isinstance(e, WriteIntent) and e.condition),
        None,
    )
    if effect is None:
        raise InfeasibleScenario(
            f"Unconditional plan {plan.id!r} declares a realized branch"
        )
    source = effect.condition.source
    record = next(
        r
        for r in plan.initial_conditions
        if isinstance(r, RecordPresent) and r.role == source.role
    )
    row = bound_record(record, item.references, item.domain_rows)
    if source.field not in row:
        raise InfeasibleScenario(f"Missing realized branch source for {plan.id!r}")
    expected = RealizedBranch.from_effect(effect, row[source.field])
    if digest_json(branch.model_dump(mode="json")) != digest_json(
        expected.model_dump(mode="json")
    ):
        raise InfeasibleScenario(
            f"Realized branch disagrees with the task plan or seeded record for {plan.id!r}"
        )


def check_bindings(world: WorldDefinition, item: ScenarioArtifacts) -> None:
    """Tie the task, verifier and concrete seed to the pinned world and plan."""
    definition = item.scenario
    key = definition.id
    plan = item.plan
    manifest = world.manifest
    task = item.task
    if (
        definition.task_plan_id != plan.id
        or task.scenario_id != key
        or definition.world_revision != manifest.world_revision
        or (task.family_id, task.task_plan_id)
        != (definition.family_id, definition.task_plan_id)
        or item.verifier.provider not in manifest.provider_versions
        or task.allowed_tool_ids != plan.allowed_tool_ids
        or task.required_tool_ids != plan.required_tool_ids
    ):
        raise InfeasibleScenario(
            f"Scenario {key!r} disagrees with its task plan or world"
        )
    state = {
        "domain": item.domain_rows,
        "provider": item.provider_seed,
        "references": item.references,
    }
    if definition.state_revision != digest_json(
        state
    ) or definition.verifier_revision != digest_json(
        item.verifier.model_dump(mode="json")
    ):
        raise InfeasibleScenario(
            f"Invalid state or verifier revision for scenario {key!r}"
        )
    _check_policy_bindings(world, plan, item)
    # Saved plans can predate explicit policy selection. The pinned world owns
    # the rule, so an author cannot waive it by omitting it from the plan.
    item.verifier.adjustment_policy = DuplicateAdjustmentPolicy.bind(
        world.company.policies, world.domain
    )
    if [e.body_match for e in plan.outcome_intents if isinstance(e, ResponseSent)] != [
        a.body_match for a in item.verifier.assertions if isinstance(a, EmailSent)
    ]:
        raise InfeasibleScenario(
            f"Email grading differs from the published task plan for {key!r}"
        )
    _check_realized_branch(plan, item)
    if (plan.behavior_kind == "general") != (item.verifier.general is not None):
        raise InfeasibleScenario(f"Verifier format disagrees with the plan for {key!r}")
    check_message_state(item)


def check_replay_evidence(
    item: ScenarioArtifacts, report: ScenarioValidationReport
) -> None:
    """Require complete control outcomes and a consistent assertion inventory."""
    key = item.scenario.id
    plan = item.plan
    replays = report.replays
    evidence = {replay.case: replay.score for replay in replays}
    expected_scores = {
        "reference": 1,
        "no_op": 0,
        "wrong_outcome": 0,
        "unrelated_mutation": 0,
    }
    general = plan.behavior_kind == "general"
    if not item.reference_solution.side_effect_actions:
        if not general:
            raise InfeasibleScenario(f"Missing unrelated mutation control for {key!r}")
        del expected_scores["unrelated_mutation"]
    if plan.behavior_kind == "search":
        expected_scores.update(older_thread=0, other_topic=0)
    if (
        report.status != "passed"
        or len(replays) != len(expected_scores)
        or evidence != expected_scores
    ):
        raise InfeasibleScenario(f"Incomplete replay evidence for scenario {key!r}")
    assertion_ids = item.verifier.assertion_ids
    for replay in replays:
        if [a.id for a in replay.assertions] != assertion_ids or replay.score != int(
            all(a.passed for a in replay.assertions)
        ):
            raise InfeasibleScenario(
                f"Assertion evidence disagrees with {replay.case!r} score for {key!r}"
            )


def accept_scenario(
    world: WorldDefinition,
    item: ScenarioArtifacts,
    *,
    judge: RubricJudge | None = None,
    observe_reference: ReceiptObserver | None = None,
    check_outcomes: OutcomeCheck | None = None,
    controls: AuthoringControls | None = None,
) -> ScenarioValidationReport:
    """Return a passed report only when the constructed or saved case is fit to publish."""
    check_bindings(world, item)
    if controls is not None:
        if controls.obligations.keys() != set(item.verifier.assertion_ids) - {
            "unrelated_state"
        }:
            raise InfeasibleScenario(
                "Map every check and answer_rubric to a requested obligation"
            )
        controls.check_clauses(item.task.instruction)
    report = validate_replays(
        world,
        item,
        judge=judge,
        observe_reference=observe_reference,
        check_outcomes=check_outcomes,
        expected_evidence_rows=controls.expected_evidence_rows
        if isinstance(controls, SavedControls)
        else None,
    )
    check_replay_evidence(item, report)
    if controls is not None:
        controls.validate_controls(
            world, item.model_copy(update={"validation_report": report}), judge
        )
    return report


def verify_policy_controls(world: WorldDefinition, item: ScenarioArtifacts) -> None:
    """Recheck saved adjustment creation controls before a benchmark run."""
    general = item.verifier.general
    inserts = (
        general.inserts
        if general is not None
        else [a for a in item.verifier.assertions if isinstance(a, NewRecord)]
    )
    if not any(scope.entity == "adjustment_requests" for scope in inserts):
        return
    if not any(policy.id == POLICY_ID for policy in world.company.policies):
        return
    try:
        check_bindings(world, item)
        validate_adjustment_reference(world, item)
    except InfeasibleScenario as error:
        raise InfeasibleScenario(
            f"Scenario {item.scenario.id!r} failed policy preflight: {error}"
        ) from error
