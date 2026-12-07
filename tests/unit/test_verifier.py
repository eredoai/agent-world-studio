from copy import deepcopy

from agent_world_studio.scenarios import (
    FieldEquals,
    FieldLocator,
    OrderedValues,
    PreserveUnrelated,
    RecordCount,
    RecordExists,
    RecordLocator,
    RecordReference,
    VerifierSpec,
)
from agent_world_studio.verification import verify


def test_verifier_checks_reference_count_order_changes_and_unrelated_records():
    initial = {
        "domain": {
            "orders": [
                {
                    "id": "17",
                    "customer": "A",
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
    changed["domain"]["orders"][0]["note"] = "new"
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
