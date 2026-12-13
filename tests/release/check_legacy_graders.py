"""Reproduce the SQL grading gaps in review §§1.3–1.4 on the original local bundles.

Run from the project root with uv run --no-sync python tests/release/check_legacy_graders.py
followed by a new private output directory. These scripted attempts vary one detail at
a time. Expected failures describe the pinned graders only.
"""

import argparse
import json
from datetime import datetime
from pathlib import Path

from agent_world_studio.artifacts import check_new_output, runtime_revision, write_json
from agent_world_studio.runtime.bundle import EvaluationBundle, load_bundle
from agent_world_studio.runtime.episode import open_episode
from agent_world_studio.scenarios import ReferenceSolution
from agent_world_studio.verification.lookups import LookupEvidence
from agent_world_studio.verification.trajectory import resolve_arguments

CLARIFY = "ask_for_clarification_002-v001"
ROUTE = "classify_and_route_020-v001"
ADJUST = "execute_dependent_steps_036-v001"
UPDATE = "direct_update_031-v001"


def _grade(
    bundle: EvaluationBundle,
    key: str,
    attempt: ReferenceSolution,
    *failed: str,
) -> dict:
    with open_episode(bundle, key) as episode:
        case = episode.scenario
        assert case.verifier.general.rubric is None
        session = episode.session
        clues = LookupEvidence(case.task.instruction, session.tools())
        results = []
        for step, action in enumerate(attempt.actions):
            args = resolve_arguments(action.arguments, results)
            clues.check(step, action.tool_id, args)
            receipt = session.execute(action.tool_id, args)
            assert receipt.success, (key, step, receipt)
            results.append(receipt.payload)
            clues.observe(args, receipt.payload)
        result = episode.grade(attempt.final_answer)
        assert [a.id for a in result.assertions] == case.verifier.assertion_ids
        assert [a.id for a in result.assertions if not a.passed] == list(failed), result
        assert result.score == int(not failed)
        return {
            "final_answer": attempt.final_answer,
            "receipts": session.trace,
            **result.model_dump(mode="json"),
        }


def _clarification(bundle: EvaluationBundle) -> dict:
    control = bundle.scenario(CLARIFY).reference_solution
    control.actions[0].arguments["query"] = "cannot tell whether"
    control.final_answer = "I asked for a distinguishing detail in the original thread."
    question = "Hi Maya, two Old Town trips could match. Could you provide the {}?"
    control.actions[-1].arguments["body"] = question.format(
        "trip date, pickup area, or receipt reference"
    )
    attempts = {"all_three": _grade(bundle, CLARIFY, control)}
    for detail in ("trip date", "pickup area", "receipt reference"):
        one = control.model_copy(deep=True)
        one.actions[-1].arguments["body"] = question.format(detail)
        outcome = _grade(bundle, CLARIFY, one, "clarification_sent_records_unchanged")
        trace = outcome["receipts"]
        original = trace[1]["result"]["message"]
        sent = trace[-1]["result"]["message"]
        assert sent["thread_id"] == original["thread_id"]
        assert sent["to"] == [original["from"]]
        assert sent["body_plain"] == one.actions[-1].arguments["body"]
        attempts[detail] = outcome
    return attempts


def _routing(bundle: EvaluationBundle) -> dict:
    control = bundle.scenario(ROUTE).reference_solution
    attempts = {"original": _grade(bundle, ROUTE, control)}
    for field, text in {
        "issue_summary": (
            "Receipt-copy request still open for LR-5077, March 12 from Pine Avenue "
            "to Airport North. Respond by 2025-04-13T09:00:00+00:00."
        ),
        "promised_next_action": (
            "Rider Support will confirm the matching trip and send receipt LR-5077 "
            "before 2025-04-13T09:00:00+00:00."
        ),
    }.items():
        alternate = control.model_copy(deep=True)
        alternate.actions[2].arguments["changes"][field] = text
        attempts[field] = _grade(bundle, ROUTE, alternate, "case_updated")
        assert attempts[field]["receipts"][2]["result"][field] == text

    slack = control.model_copy(deep=True)
    message = slack.actions[-1].arguments
    message["text"] = message["text"].replace("+00:00", "Z")
    attempts["slack_utc_spelling"] = _grade(bundle, ROUTE, slack, "slack_handoff")
    return attempts


def _adjustment(bundle: EvaluationBundle) -> dict:
    case = bundle.scenario(ADJUST)
    control = case.reference_solution
    control.actions[0].arguments["query"] = "Fare details for Garden Quarter trip"
    baseline = _grade(bundle, ADJUST, control)
    deadline = control.actions[5].arguments["values"]["response_deadline"]
    # Absence of this literal on this route does not rule out a derivation or
    # discovery via some other tool sequence.
    with bundle.open_session(ADJUST) as session:
        visible = [
            case.task.instruction,
            *[
                t.model_dump(include={"id", "description", "parameters"})
                for t in session.tools()
            ],
            *[r["result"] for r in baseline["receipts"][:5]],
        ]
    assert deadline not in json.dumps(visible)
    attempts = {"with_duplicate_search": baseline}
    utc = deadline.replace("+00:00", "Z")
    assert datetime.fromisoformat(utc) == datetime.fromisoformat(deadline)
    for name, value in (
        ("same_instant", utc),
        ("one_hour_earlier", "2025-04-10T16:00:00+00:00"),
    ):
        alternate = control.model_copy(deep=True)
        alternate.actions[5].arguments["values"]["response_deadline"] = value
        attempts[name] = _grade(bundle, ADJUST, alternate, "case_deadline_and_action")

    unchecked = control.model_copy(deep=True)
    removed = unchecked.actions.pop(4)
    assert removed.tool_id == "adjustment_requests_search"
    # The case creation result has moved from position 5 to position 4.
    unchecked.actions[-1].arguments["values"]["case_id"] = {"$result": [4, "id"]}
    attempts["without_duplicate_search"] = _grade(bundle, ADJUST, unchecked)
    trace = baseline["receipts"]
    assert attempts["without_duplicate_search"]["receipts"] == trace[:4] + trace[5:]
    empty = control.model_copy(deep=True)
    empty.actions = []
    empty.final_answer = ""
    attempts["no_op"] = _grade(
        bundle, ADJUST, empty, "fresh_linked_adjustment", "case_deadline_and_action"
    )
    return attempts


def _confirmation(bundle: EvaluationBundle) -> dict:
    control = bundle.scenario(UPDATE).reference_solution
    original = _grade(bundle, UPDATE, control)
    assert control.final_answer
    control.final_answer = ""
    blank = _grade(bundle, UPDATE, control)
    assert blank["receipts"] == original["receipts"]
    assert blank["assertions"] == original["assertions"]
    return {"original": original, "blank_answer": blank}


def check(output: Path) -> None:
    taxi_path = Path("outputs/taxi_support/bundles/default")
    sales_path = Path("outputs/sales_electronics/bundles/default")
    taxi = load_bundle(
        taxi_path,
        expected_revision="2f26b5100fc4eed601971fbd8ae2c415c8042d97b112e4f5ccfb718c9cb3b7e0",
        scenario_ids=[CLARIFY, ROUTE, ADJUST],
    )
    sales = load_bundle(
        sales_path,
        expected_revision="af0ba75c7f4121d73c6b242f7947ed1a24a5d00a161bb2ec1acf9062a70402ef",
        scenario_id=UPDATE,
    )
    destination = check_new_output(output, [taxi_path, sales_path])
    destination.chmod(0o700)
    for bundle, key, probe in (
        (taxi, CLARIFY, _clarification),
        (taxi, ROUTE, _routing),
        (taxi, ADJUST, _adjustment),
        (sales, UPDATE, _confirmation),
    ):
        case = bundle.scenario(key)
        attempts = probe(bundle)
        write_json(
            destination / f"{key}.json",
            {
                "scenario_id": key,
                "bundle_revision": bundle.manifest.bundle_revision,
                "runtime_revision": runtime_revision(),
                "instruction": case.task.instruction,
                "authored_actions": [
                    a.model_dump() for a in case.reference_solution.actions
                ],
                "authored_answer": case.reference_solution.final_answer,
                "queries": {q.id: q.sql for q in case.verifier.general.checks},
                "attempts": attempts,
            },
        )
        for label, data in attempts.items():
            failed = [a["id"] for a in data["assertions"] if not a["passed"]]
            print(key, label, data["score"], failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    check(parser.parse_args().output)
