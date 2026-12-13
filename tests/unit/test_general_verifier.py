from copy import deepcopy
from datetime import UTC, datetime

import pytest

from agent_world_studio.general_tasks import GeneralVerifier
from agent_world_studio.scenarios import InfeasibleScenario, VerifierSpec
from agent_world_studio.verification import verify
from agent_world_studio.verification.judge import RubricDecision
from agent_world_studio.verification.queries import (
    VerifierQueryError,
    attempt_database,
    run_query,
)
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


def test_insert_scope_checks_values_even_if_query_only_counts_rows(initial):
    verifier = spec(
        checks=[{"id": "created", "sql": "SELECT COUNT(*) = 4 FROM after_rows"}],
        inserts=[{"entity": "orders", "values": {"amount": 1, "state": "pending"}}],
    )
    final = deepcopy(initial)
    new = {"id": "another", "amount": 1, "state": "pending", "notes": None}
    final["domain"]["orders"].append(new)
    assert verify(initial=initial, final=final, verifier=verifier).score == 1
    for change in (
        {"amount": 900},
        {"amount": True},
        {"notes": "unrequested"},
        {"state": "paid"},
    ):
        final["domain"]["orders"][-1] = new | change
        result = verify(initial=initial, final=final, verifier=verifier)
        assert result.score == 0
        assert [a.id for a in result.assertions if not a.passed] == ["unrelated_state"]


def test_aggregate_evidence_checks_selected_ids_before_judging(initial):
    verifier = spec(
        rubric={
            "criterion": "Report the total paid",
            "source_ids": ["third", "second"],
            "evidence_sql": "SELECT json_group_array(id) AS source_ids, SUM(json_extract(data,'$.amount')) AS total FROM before_rows WHERE json_extract(data, '$.state')='paid'",
        }
    )

    def judge(item):
        return RubricDecision(
            passed=item.evidence[0]["total"] == 560, reason="Paid amount"
        )

    assert (
        verify(
            initial=initial,
            final=initial,
            verifier=verifier,
            final_answer="560",
            judge=judge,
        ).score
        == 1
    )
    initial["domain"]["orders"][1]["id"] = "other"
    with pytest.raises(VerifierQueryError, match="unexpected source identity"):
        verify(initial=initial, final=initial, verifier=verifier, final_answer="560")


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


@pytest.mark.parametrize(
    ("sql", "shape"),
    [
        ("SELECT 1 FROM after_rows WHERE id='missing'", "0 rows, 1 column"),
        ("SELECT 1 FROM after_rows", "at least 2 rows, 1 column"),
        ("SELECT 1, 0", "1 row, 2 columns"),
        ("SELECT NULL", "1 row, 1 column (NULL)"),
        ("SELECT 'private value'", "1 row, 1 column (non-boolean)"),
        ("SELECT 2", "1 row, 1 column (non-boolean)"),
        ("SELECT missing_field FROM after_rows", "no result"),
    ],
)
def test_malformed_assertions_report_safe_observed_shape(initial, sql, shape):
    verifier = spec(checks=[{"id": "order_status", "sql": sql}])
    with pytest.raises(VerifierQueryError) as error:
        verify(verifier=verifier, initial=initial, final=initial)
    assert error.value.assertion_id == "order_status"
    assert error.value.observed_shape == shape
    assert "order_status" in str(error.value) and shape in str(error.value)


def test_query_can_require_absence_without_returning_an_empty_result(initial):
    verifier = spec(
        checks=[
            {
                "id": "no_duplicate",
                "sql": "SELECT NOT EXISTS(SELECT 1 FROM after_rows WHERE id='extra')",
            }
        ]
    )
    assert verify(verifier=verifier, initial=initial, final=initial).score == 1
    changed = deepcopy(initial)
    changed["domain"]["orders"].append({"id": "extra"})
    result = verify(verifier=verifier, initial=initial, final=changed)
    assert result.score == 0
    assert result.assertions[0].id == "no_duplicate" and not result.assertions[0].passed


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


@pytest.fixture
def email_verifier():
    return spec(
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


def test_rubric_grades_only_the_new_email_to_the_required_recipient(
    initial, email_verifier
):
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
            verifier=email_verifier,
            final_answer="Approval is outstanding.",
            judge=judge,
        )

    assert grade().score == 1
    message["body_plain"] = "Already approved."
    assert grade().score == 0
    message["to"] = ["other@example.test"]
    assert grade().score == 0
    assert observed == ["Approval is outstanding.", "Already approved."]


@pytest.mark.parametrize(
    "bodies",
    [[], [None], ["<style>bad</style><p>&nbsp;</p>"], ["First", "Second"]],
)
def test_missing_or_ambiguous_mail_fails_without_consulting_judge(
    initial, email_verifier, bodies
):
    final = deepcopy(initial)
    final["provider"]["gmail"]["messages"] = [
        {
            "id": str(index),
            "label_ids": ["SENT"],
            "to": ["buyer@example.test"],
            "body_plain": None,
            "body_html": body,
        }
        for index, body in enumerate(bodies)
    ]
    result = verify(
        initial=initial,
        final=final,
        verifier=email_verifier,
        final_answer="Approval is outstanding.",
    )
    assert result.score == 0 and result.rubric_input.answer == ""
    rubric = next(a for a in result.assertions if a.id == "answer_rubric")
    assert not rubric.passed and "No unique nonempty text" in rubric.evidence


@pytest.mark.provider
def test_rubric_grades_visible_text_of_real_html_only_mail(initial, email_verifier):
    from contextlib import closing
    from agent_world_studio.app_providers import get_provider
    from agent_world_studio.models import ResolvedProviderConfig, ServiceSpec

    pytest.importorskip("automationbench")
    provider = get_provider("automationbench")
    config = ResolvedProviderConfig(provider=provider.id, version=provider.version)
    mail = ServiceSpec(
        id="mail",
        category="email",
        app="gmail",
        provider=provider.id,
        purpose="Buyer correspondence",
    )
    with closing(provider.create(config, [mail], {})) as session:
        initial["provider"] = session.state()
        sent = session.execute(
            "gmail_send_email",
            {
                "to": "buyer@example.test",
                "subject": "Update",
                "body_type": "html",
                "body": (
                    "<head><title>Draft</title><style>p{color:red}</style></head>"
                    "<p>Hello &amp; welcome.</p><div hidden><b>Approved</b></div>"
                    "<p>Approval is <em>outstanding</em>.<br>Regards</p>"
                    "<script>Approved</script><span style='display: none'>Approved</span>"
                ),
            },
        )
        assert sent.success
        final = initial | {"provider": session.state()}
    assert final["provider"]["gmail"]["messages"][0]["body_plain"] is None

    def judge(item):
        assert item.answer == "Hello & welcome.\nApproval is outstanding.\nRegards"
        return RubricDecision(
            passed=True, reason="The message explains the pending approval."
        )

    result = verify(initial=initial, final=final, verifier=email_verifier, judge=judge)
    assert result.score == 1
    assert (
        result.rubric_input.answer
        == "Hello & welcome.\nApproval is outstanding.\nRegards"
    )


def test_prose_typography_is_opt_in_and_identifiers_stay_literal(initial):
    value = "USB\u2011C\u202f 90W"
    with attempt_database(initial, initial, []) as db:
        result = run_query(
            db,
            "SELECT normalize_prose(:answer) AS prose, :answer AS original, "
            "normalize_prose(NULL) AS missing, 'item-4' = 'item\u20114' AS same_id",
            answer=value,
            clock=None,
        )
    assert result == [
        {"prose": "usb-c 90w", "original": value, "missing": None, "same_id": 0}
    ]


def test_declared_empty_set_requires_empty_source_projection(initial):
    verifier = spec(
        rubric={
            "criterion": "Report the number of cancelled orders",
            "source_ids": [],
            "evidence_sql": "SELECT COUNT(*) AS n, json_group_array(id) AS source_ids FROM before_rows WHERE json_extract(data,'$.state')='cancelled'",
        }
    )
    rubric = verifier.general.rubric
    assert rubric.model_dump(mode="json")["source_ids"] == []

    def judge(item):
        assert item.evidence == [{"n": 0, "source_ids": "[]"}]
        return RubricDecision(passed=True, reason="No cancelled orders")

    assert (
        verify(
            initial=initial,
            final=initial,
            verifier=verifier,
            final_answer="None",
            judge=judge,
        ).score
        == 1
    )
    initial["domain"]["orders"][0]["state"] = "cancelled"
    with pytest.raises(VerifierQueryError, match="unexpected source identity"):
        verify(
            initial=initial,
            final=initial,
            verifier=verifier,
            final_answer="None",
            judge=judge,
        )
