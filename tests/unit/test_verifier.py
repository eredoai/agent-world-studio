from copy import deepcopy
import pytest

from agent_world_studio.scenarios import (
    FieldEquals,
    FieldLocator,
    NewRecord,
    OrderedValues,
    PreserveUnrelated,
    RecordCount,
    RecordExists,
    RecordLocator,
    RecordReference,
    VerifierSpec,
)
from agent_world_studio.verification import verify


@pytest.mark.parametrize(
    ("body", "passed"),
    [
        ("paid", True),
        ("Hi Maya,\r\n\r\npaid\r\n\r\nBest regards,\r\nAlex Kim", True),
        ("Hello team!\npaid", True),
        ("paid\n\nThanks!", True),
        ("paid\n— Maya", True),
        ("paid. ", False),
        ("The status is paid", False),
        ("Hi Maya,\nunpaid\nRegards,", False),
        ("paid\nActually, unpaid.", False),
        ("paid\npaid", False),
        ("Hi Maya,\npaid\nThanks,\nThis is not correct.", False),
    ],
)
def test_standalone_email_accepts_only_the_answer_and_correspondence_lines(
    body, passed
):
    from agent_world_studio.verification.email import email_body_matches

    assert email_body_matches(body, "paid", "standalone") is passed
    assert email_body_matches(body, "paid", "exact") is (body == "paid")


def test_standalone_email_preserves_multiline_answer_and_salutation_as_fact():
    from agent_world_studio.verification.email import email_body_matches

    assert email_body_matches(
        "Hi,\nDock 4\nGate A\nThanks,", "Dock 4\nGate A", "standalone"
    )
    assert email_body_matches("Hello\nThanks,", "Hello", "standalone")
    assert not email_body_matches(
        "Hi,\nDock 4 Gate A\nThanks,", "Dock 4\nGate A", "standalone"
    )


def test_number_field_accepts_equivalent_sqlite_real_and_rejects_bool():
    verifier = VerifierSpec(
        provider="automationbench",
        assertions=[
            FieldEquals(
                id="value", entity="orders", record_id="17", field="amount", expected=1
            ),
            PreserveUnrelated(id="preserved"),
        ],
    )
    initial = {"domain": {"orders": [{"id": "17", "amount": 0.0}]}, "provider": {}}
    final = deepcopy(initial)
    final["domain"]["orders"][0]["amount"] = 1.0
    assert verify(verifier=verifier, initial=initial, final=final).score == 1
    initial["provider"]["flag"] = True
    final["provider"]["flag"] = 1
    checked = verify(verifier=verifier, initial=initial, final=final)
    assert {a.id for a in checked.assertions if not a.passed} == {"preserved"}
    final["provider"]["flag"] = True
    final["domain"]["orders"][0]["amount"] = True
    assert verify(verifier=verifier, initial=initial, final=final).score == 0
    del final["domain"]["orders"][0]["amount"]
    with pytest.raises(ValueError, match="field orders.amount missing"):
        verify(verifier=verifier, initial=initial, final=final)


@pytest.mark.parametrize("initial_customer", ["A", "B"])
def test_verifier_checks_reference_count_order_changes_and_unrelated_records(
    initial_customer,
):
    initial = {
        "domain": {
            "orders": [
                {
                    "id": "17",
                    "customer": initial_customer,
                    "note": "old",
                    "received": "2025-01-01T00:00:00Z",
                    "delivered": "2025-01-02T00:00:00Z",
                }
            ],
            "customers": [{"id": "A"}],
        },
        "provider": {},
    }
    source = {"entity": "orders", "record_id": "17"}
    verifier = VerifierSpec(
        provider="automationbench",
        assertions=[
            FieldEquals(id="note", **source, field="note", expected="new"),
            FieldEquals(
                id="customer_id",
                **source,
                field="customer",
                expected="A",
                require_change=False,
            ),
            RecordCount(id="count", entity="orders", expected=1),
            RecordExists(id="exists", **source),
            RecordReference(
                id="customer",
                **source,
                field="customer",
                target=RecordLocator(entity="customers", record_id="A"),
            ),
            OrderedValues(
                id="chronology",
                earlier=FieldLocator(**source, field="received"),
                later=FieldLocator(**source, field="delivered"),
                comparison="timestamp",
            ),
            PreserveUnrelated(id="unchanged"),
        ],
    )
    changed = deepcopy(initial)
    changed["domain"]["orders"][0].update(note="new", customer="A")
    correct = verify(verifier=verifier, initial=initial, final=changed)
    assert correct.score == 1
    assert all(r.passed for r in correct.assertions)
    changed["domain"]["orders"][0].update(
        customer="missing", delivered="2024-12-30T00:00:00Z"
    )
    changed["domain"]["orders"].append({"id": "18"})
    wrong = verify(verifier=verifier, initial=initial, final=changed)
    assert wrong.score == 0
    failures = {r.id: r for r in wrong.assertions if not r.passed}
    assert set(failures) == {
        "count",
        "customer",
        "customer_id",
        "chronology",
        "unchanged",
    }
    assert (failures["count"].expected, failures["count"].observed) == (1, 2)
    assert failures["customer"].observed == {"value": "missing", "target_exists": True}
    assert failures["chronology"].observed["later"] == "2024-12-30T00:00:00Z"
    del changed["domain"]["orders"][0]
    result = verify(verifier=verifier, initial=initial, final=changed)
    assert next(r for r in result.assertions if r.id == "exists").passed is False


@pytest.mark.parametrize(
    ("values", "row", "score"),
    [
        ({"note": "new"}, {"id": "17", "note": "new", "amount": None}, 1),
        ({"note": "new"}, {"id": "17", "note": "new", "amount": 2}, 0),
        ({"id": "17", "note": "new"}, {"id": "17", "note": "new"}, 1),
        ({"id": "18", "note": "new"}, {"id": "17", "note": "new"}, 0),
        ({"note": None}, {"id": "17"}, 0),
    ],
)
def test_new_record_matches_supplied_id_and_leaves_unspecified_fields_null(
    values, row, score
):
    verifier = VerifierSpec(
        provider="automationbench",
        assertions=[
            NewRecord(id="created", entity="orders", values=values),
            PreserveUnrelated(id="rest"),
        ],
    )
    initial = {"domain": {"orders": []}, "provider": {}}
    final = {"domain": {"orders": [row]}, "provider": {}}
    result = verify(verifier=verifier, initial=initial, final=final)
    assert result.score == score
    assert result.assertions[0].passed is bool(score)
