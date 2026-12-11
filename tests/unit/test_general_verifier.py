from copy import deepcopy
from datetime import UTC, datetime

import pytest

from agent_world_studio.general_tasks import GeneralVerifier
from agent_world_studio.scenarios import InfeasibleScenario, VerifierSpec
from agent_world_studio.verification import verify
from agent_world_studio.verification.judge import RubricDecision
from agent_world_studio.verification.queries import attempt_database, run_query
from agent_world_studio.verification.trajectory import resolve_arguments


@pytest.fixture
def initial():
    return {
        "domain": {
            "orders": [
                {"id": "first", "state": "pending", "amount": 70},
                {"id": "second", "state": "paid", "amount": 350},
                {"id": "third", "state": "paid", "amount": 210},
            ]
        },
        "provider": {"gmail": {"messages": []}},
    }


def spec(**fields):
    return VerifierSpec(
        provider="automationbench", assertions=[], general=GeneralVerifier(**fields)
    )


def test_aggregate_reads_whole_baseline_and_tolerates_no_writes(initial):
    verifier = spec(
        checks=[
            {
                "id": "total",
                "sql": """
        SELECT :answer = CAST(SUM(json_extract(data, '$.amount')) AS TEXT)
        FROM before_rows WHERE entity='orders' AND json_extract(data, '$.state')='paid'
    """,
            }
        ]
    )
    assert (
        verify(
            initial=initial, final=initial, verifier=verifier, final_answer="560"
        ).score
        == 1
    )
    initial["domain"]["orders"][0]["state"] = "paid"
    assert (
        verify(
            initial=initial, final=initial, verifier=verifier, final_answer="560"
        ).score
        == 0
    )
    assert (
        verify(
            initial=initial, final=initial, verifier=verifier, final_answer="630"
        ).score
        == 1
    )
    changed = deepcopy(initial)
    changed["domain"]["orders"][0]["state"] = "pending"
    assert (
        verify(
            initial=initial, final=changed, verifier=verifier, final_answer="630"
        ).score
        == 0
    )


def test_scope_and_actual_created_identifier(initial):
    verifier = spec(
        inserts=[{"entity": "orders"}],
        updates=[{"entity": "orders", "record_id": "first", "fields": ["state"]}],
        checks=[
            {
                "id": "linked",
                "sql": """
            SELECT EXISTS (
              SELECT 1 FROM after_rows AS updated
              JOIN after_rows AS created ON created.id = json_extract(updated.data, '$.state')
              JOIN tool_calls AS receipt ON json_extract(receipt.result,'$.id') = created.id
              WHERE updated.entity = 'orders' AND updated.id = 'first' AND created.entity = 'orders'
                AND receipt.tool_id='create_order'
                AND NOT EXISTS (SELECT 1 FROM before_rows b WHERE b.entity=created.entity AND b.id=created.id)
            )
        """,
            }
        ],
    )
    changed = deepcopy(initial)
    changed["domain"]["orders"].append(
        {"id": "generated-53", "state": "new", "amount": 10}
    )
    changed["domain"]["orders"][0]["state"] = "generated-53"
    trace = [
        {"tool_id": "create_order", "arguments": {}, "result": {"id": "generated-53"}}
    ]

    def score():
        return verify(initial=initial, final=changed, verifier=verifier, trace=trace)

    assert score().score == 1
    changed["domain"]["orders"][0]["state"] = "guessed-id"
    assert score().score == 0
    changed["domain"]["orders"][0]["state"] = "generated-53"
    changed["domain"]["orders"][1]["state"] = "closed"
    assert [a.id for a in score().assertions if not a.passed] == ["unrelated_state"]


def test_rubric_grades_grounded_answer_and_accepts_paraphrases(initial):
    verifier = spec(
        rubric={
            "criterion": "Explain why the order is still pending",
            "evidence_sql": "SELECT json_extract(data,'$.state') AS status FROM before_rows WHERE id='first'",
        }
    )

    def judge(item):
        assert item.evidence == [{"status": "pending"}]
        return RubricDecision(
            passed=item.answer
            in {"It's awaiting approval.", "Approval is outstanding."},
            reason="Compared the answer to the pending status",
        )

    for answer, expected in [
        ("Approval is outstanding.", 1),
        ("It's awaiting approval.", 1),
        ("Complete.", 0),
        ("", 0),
    ]:
        assert (
            verify(
                initial=initial,
                final=initial,
                verifier=verifier,
                final_answer=answer,
                judge=judge,
            ).score
            == expected
        )
    with pytest.raises(ValueError, match="judge settings"):
        verify(
            initial=initial, final=initial, verifier=verifier, final_answer="New answer"
        )


@pytest.mark.parametrize(
    "query",
    [
        "DELETE FROM after_rows RETURNING 1",
        "SELECT :answer FROM before_rows",
        "SELECT data FROM after_apps",
        "SELECT 'invented' AS status",
    ],
)
def test_rubric_evidence_uses_read_only_starting_state(initial, query):
    verifier = spec(rubric={"criterion": "Report order status", "evidence_sql": query})
    with pytest.raises(InfeasibleScenario):
        verify(
            initial=initial, final=initial, verifier=verifier, final_answer="pending"
        )


def test_result_bindings_retain_value_types_and_reject_missing_paths():
    receipts = [{"records": [{"id": "created-1", "seats": 17}]}]
    args = {"changes": {"seats": {"$result": [0, "records", 0, "seats"]}}}
    assert resolve_arguments(args, receipts) == {"changes": {"seats": 17}}
    body = {
        "$concat": [
            "Created ",
            {"$result": [0, "records", 0, "id"]},
            " for ",
            {"$result": [0, "records", 0, "seats"]},
            " seats.",
        ]
    }
    assert resolve_arguments({"body": body}, receipts) == {
        "body": "Created created-1 for 17 seats."
    }
    with pytest.raises(ValueError, match="earlier result"):
        resolve_arguments({"id": {"$result": [1, "id"]}}, receipts)


def test_query_dates_use_the_simulation_clock(initial):
    clock = datetime(2024, 2, 28, 15, tzinfo=UTC)
    with attempt_database(initial, initial, []) as db:

        def query(sql):
            return run_query(db, sql, answer="", clock=clock)

        assert query(
            "SELECT date(:clock,'+1 day') AS tomorrow, strftime('%H',:clock) AS hour"
        ) == [{"tomorrow": "2024-02-29", "hour": "15"}]
        for expr in [
            "date()",
            "strftime('%s')",
            "time('now')",
            "datetime(:clock,'localtime')",
        ]:
            with pytest.raises(InfeasibleScenario):
                query(f"SELECT {expr}")


def test_rubric_grades_only_the_new_email_to_the_required_recipient(initial):
    verifier = spec(
        emails=[{"recipient": "buyer@example.test"}],
        checks=[
            {
                "id": "delivery",
                "sql": "SELECT json_array_length(data, '$.messages')=1 FROM after_apps WHERE app='gmail'",
            }
        ],
        rubric={
            "target": "sent_email",
            "destination": "buyer@example.test",
            "criterion": "Explain the pending approval",
            "evidence_sql": "SELECT json_extract(data,'$.state') AS status FROM before_rows WHERE id='first'",
        },
    )
    final = deepcopy(initial)
    message = {
        "id": "new",
        "label_ids": ["SENT"],
        "to": ["buyer@example.test"],
        "body_plain": "Approval is outstanding.",
    }
    final["provider"]["gmail"]["messages"].append(message)
    observed = []

    def judge(item):
        observed.append(item.answer)
        return RubricDecision(
            passed=item.answer == "Approval is outstanding.",
            reason="Checked message body",
        )

    def grade():
        return verify(
            initial=initial,
            final=final,
            verifier=verifier,
            final_answer="Approval is outstanding.",
            judge=judge,
        )

    assert grade().score == 1
    message["body_plain"] = "Already approved."
    assert grade().score == 0
    message["to"] = ["other@example.test"]
    assert grade().score == 0
    assert observed == ["Approval is outstanding.", "Already approved."]
