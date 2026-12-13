from datetime import UTC, date, datetime

import pytest

from agent_world_studio.chronology import (
    ChronologyRule,
    ChronologyViolation,
    check_chronology,
    native_clock,
    validate_rules,
)
from agent_world_studio.models import DomainModel


@pytest.fixture
def overdue_rule():
    return ChronologyRule.model_validate(
        {
            "id": "overdue_before_clock",
            "entity": "invoices",
            "when": {"field": "status", "equals": "overdue"},
            "date_field": "due_date",
            "relation": "before_clock_date",
        }
    )


@pytest.mark.parametrize("observed", ["2025-04-03", "2025-03-14", "03/12/2025", None])
def test_overdue_invoices_require_a_known_past_calendar_date(overdue_rule, observed):
    native = {"meta": {"current_time": "2025-03-14T12:30:00+03:00"}}
    clock = native_clock("automationbench", native)
    assert clock == datetime(2025, 3, 14, 9, 30, tzinfo=UTC)
    row = {"id": "INV-1", "status": "overdue", "due_date": observed}
    with pytest.raises(
        ChronologyViolation, match=r"overdue_before_clock.*INV-1.*2025-03-14"
    ):
        check_chronology(
            [overdue_rule], clock, {"invoices": [row]}, "automationbench", native
        )
    row["status"] = "issued"
    assert (
        check_chronology(
            [overdue_rule], clock, {"invoices": [row]}, "automationbench", native
        )
        == []
    )
    with pytest.raises(ChronologyViolation, match="clock disagrees"):
        check_chronology(
            [overdue_rule],
            datetime(2025, 3, 15, tzinfo=UTC),
            {"invoices": [row]},
            "automationbench",
            native,
        )


def test_rules_must_reference_a_declared_condition_and_date_field(overdue_rule):
    domain = DomainModel.model_validate(
        {
            "entities": {
                "invoices": {
                    "fields": {
                        "status": {
                            "type": "enum",
                            "values": ["issued", "overdue"],
                            "required": True,
                        },
                        "due_date": {"type": "string", "required": False},
                    }
                }
            }
        }
    )
    validate_rules([overdue_rule], domain)
    with pytest.raises(ValueError, match="unique"):
        validate_rules([overdue_rule, overdue_rule], domain)
    with pytest.raises(ValueError, match="ISO date string"):
        validate_rules(
            [overdue_rule.model_copy(update={"date_field": "status"})], domain
        )
    overdue_rule.when.equals = "some-other-state"
    with pytest.raises(ValueError, match="invalid condition"):
        validate_rules([overdue_rule], domain)


def test_timestamp_rule_compares_utc_calendar_days(overdue_rule):
    clock = datetime(2025, 3, 14, 12, tzinfo=UTC)
    rule = overdue_rule.model_copy(update={"format": "datetime"})
    row = {"id": "INV-1", "status": "overdue", "due_date": "2025-03-14T00:30:00+03:00"}
    rows = {"invoices": [row]}
    (result,) = check_chronology([rule], clock, rows, "env0", {})
    assert result.observed_date == date(2025, 3, 13)
    with pytest.raises(ChronologyViolation, match="expected an ISO date"):
        check_chronology([overdue_rule], clock, rows, "env0", {})
    for value in (
        "2025-03-13T23:30:00-02:00",
        "2025-03-14T00:00:00Z",
        "2025-03-13T01:00:00",
        "2025-03-13",
    ):
        row["due_date"] = value
        with pytest.raises(ChronologyViolation, match="timezone-aware"):
            check_chronology([rule], clock, rows, "env0", {})


def test_overdue_and_settlement_use_actual_instants_and_record_scope():
    from agent_world_studio.chronology import (
        BusinessEvent,
        EventClaim,
        check_business_events,
        check_claims,
    )

    rows = {"requests": [{"id": "A"}, {"id": "B"}]}
    clock = datetime(2025, 4, 1, tzinfo=UTC)
    record = {"entity": "requests", "record_id": "A"}
    deadline = BusinessEvent(
        **record,
        id="due",
        actor="support",
        kind="deadline",
        at="2025-04-01T00:00:00+03:00",
    )
    claim = EventClaim(**record, kind="overdue", event_type="deadline", event_id="due")
    events = check_business_events([deadline], rows, clock)
    with pytest.raises(ChronologyViolation, match="overdue"):
        check_claims("notice", deadline.at, [claim], events, rows)
    check_claims(
        "notice", datetime(2025, 3, 31, 21, 1, tzinfo=UTC), [claim], events, rows
    )
    approved = BusinessEvent(
        **record,
        id="approved",
        kind="approval",
        actor="billing",
        at="2025-03-31T20:00:00Z",
    )
    settled = BusinessEvent(
        **record,
        id="settled",
        kind="settlement",
        actor="billing",
        at=clock,
        prerequisites=["approved"],
    )
    check_business_events([approved, settled], rows, clock)
    approved.record_id = "B"
    with pytest.raises(ChronologyViolation, match="approval on the same record"):
        check_business_events([approved, settled], rows, clock)
