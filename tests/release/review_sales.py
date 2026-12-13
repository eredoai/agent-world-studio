"""Independent checks for the two recorded Sales requests used by measure_100."""

import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from time import perf_counter

from agent_world_studio.app_providers.contracts import ToolResult
from agent_world_studio.artifacts import hash_file
from agent_world_studio.models import JsonObject
from agent_world_studio.runtime.bundle import EvaluationBundle
from agent_world_studio.runtime.episode import open_episode
from agent_world_studio.verification.independent import (
    Assessment,
    Comparison,
    ComparisonInput,
    Finding,
    Reviewer,
    ReviewInput,
    review_scenario,
)
from agent_world_studio.verification.judge import RubricDecision, RubricInput


_SUMMARY = re.compile(
    r"Read opportunity (\S+) and brief the account team\. Include its stage, seat count and approved annual price per seat\."
)
_SEND = re.compile(
    r"Find the email address on contact (\S+)\. Send them '([^']+)' Then send the new email's message ID as the entire body of a separate email to (\S+)\."
)
_MAIL = "buyer_mail.gmail_send_email"


def _assess(context: ReviewInput) -> Assessment:
    text = context.instruction
    if match := _SUMMARY.fullmatch(text):
        table, fields, tools = (
            "opportunities",
            ["stage", "seats", "unit_price"],
            ["get_opportunity"],
        )
    elif match := _SEND.fullmatch(text):
        table, fields, tools = "contacts", ["email"], ["get_contact", _MAIL, _MAIL]
    else:
        raise ValueError("Unrecognized Sales fixture instruction")
    key = match[1]
    (record,) = [
        r
        for r in context.reviewer_only.initial_state["domain"][table]
        if r["id"] == key
    ]
    read = next(t for t in context.tools if t.id == tools[0])
    missing = [
        f
        for f in fields
        if record.get(f) is None or f not in read.returns["properties"]
    ]
    evidence = f"Use the public {table} ID {key} to read {', '.join(fields)}."
    if table == "contacts":
        evidence += f" Send the quoted text to that address and forward the returned ID to {match[3]}."
    return Assessment(
        verdict="blocked" if missing else "supported",
        obligations=[
            Finding(
                clause=text,
                evidence=evidence,
                tool_path=tools,
                missing_facts=missing,
                missing_permissions=[],
            )
        ],
        repair="Expose missing fields." if missing else None,
    )


def _compare(revealed: ComparisonInput) -> Comparison:
    text = revealed.context.instruction
    spec = revealed.verifier.general
    conflicts = []
    read = revealed.reference.actions[0]
    if match := _SUMMARY.fullmatch(text):
        if read.arguments["id"] != match[1] or spec.rubric.source_ids != [match[1]]:
            conflicts.append("The reference or evidence names a different opportunity.")
    else:
        match = _SEND.fullmatch(text)
        rows = revealed.context.reviewer_only.initial_state["domain"]["contacts"]
        (buyer,) = [r["email"] for r in rows if r["id"] == match[1]]
        if read.arguments["id"] != match[1] or {e.recipient for e in spec.emails} != {
            buyer,
            match[3],
        }:
            conflicts.append("The lookup or permitted recipients differ from the task.")
    return Comparison(
        rationale="Compared the public locator and destinations or evidence scope.",
        conflicts=conflicts,
    )


def _solve(instruction: str, execute: Callable[[str, JsonObject], ToolResult]) -> str:
    """Use only the public request and results of calls to the task-scoped tools."""

    def call(tool, **arguments):
        result = execute(tool, arguments)
        assert result.success, result
        return result.payload

    if match := _SUMMARY.fullmatch(instruction):
        opportunity = call("get_opportunity", id=match[1])
        return f"{opportunity['stage']}, {opportunity['seats']} seats, USD {opportunity['unit_price']} per seat annually."
    match = _SEND.fullmatch(instruction)
    if not match:
        raise ValueError("Unrecognized Sales fixture instruction")
    address = call("get_contact", id=match[1])["email"]
    delivery = call(_MAIL, to=address, subject="Acknowledgment", body=match[2])
    call(
        _MAIL, to=match[3], subject="Message identifier", body=delivery["message"]["id"]
    )
    return "Both emails have been sent."


def review_sample(bundle: EvaluationBundle, output: Path) -> dict:
    reviewer = Reviewer(
        kind="script", name="sales-locators", revision=hash_file(Path(__file__))
    )
    started = perf_counter()
    outcomes = Counter()
    for key in bundle.manifest.scenario_ids:
        if int(key.rsplit("-v", 1)[1]) % 10 != 1:
            continue
        item = bundle.scenario(key)
        review = review_scenario(
            bundle.world,
            item,
            assess=_assess,
            assessor=reviewer,
            compare=_compare,
            comparator=reviewer,
            output_dir=output / key,
        )
        assert review.next_step == "clear", review
        with open_episode(bundle, key) as episode:
            answer = _solve(item.task.instruction, episode.session.execute)
            grade = episode.grade(answer, judge=_judge)
            outcomes[(item.plan.behavior_id, grade.score)] += 1
    return {
        "seconds": round(perf_counter() - started, 3),
        "scripted_reviews": outcomes.total(),
        "blind_attempts": [
            {"behavior": behavior, "score": score, "count": count}
            for (behavior, score), count in sorted(outcomes.items())
        ],
        "bytes": sum(p.stat().st_size for p in output.rglob("*.json")),
    }


def _judge(item: RubricInput) -> RubricDecision:
    (facts,) = item.evidence
    return RubricDecision(
        passed=all(
            str(facts[k]) in item.answer for k in ("stage", "seats", "unit_price")
        ),
        reason="Checked the three requested values in the scripted summary.",
    )
