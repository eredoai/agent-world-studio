"""Validate explicitly authored business dates against the seeded UTC clock."""

from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, ConfigDict, Field

from .models import (
    ContractModel,
    DomainModel,
    EntityName,
    FieldName,
    JsonObject,
    NonBlankText,
    Slug,
)
from .runtime.domain_store import DomainRows, valid_seed_value


class DateWhen(ContractModel):
    model_config = ConfigDict(strict=True)
    field: FieldName
    equals: str | int | bool


class ChronologyRule(ContractModel):
    id: Slug
    entity: EntityName
    when: DateWhen
    date_field: FieldName
    format: Literal["date", "datetime"] = Field(
        default="date", exclude_if=lambda value: value == "date"
    )
    relation: Literal["before_clock_date"]

    def applies_to(self, row: JsonObject) -> bool:
        value = row.get(self.when.field)
        return type(value) is type(self.when.equals) and value == self.when.equals


class ChronologyObservation(ContractModel):
    rule_id: Slug
    entity: EntityName
    record_id: NonBlankText
    date_field: FieldName
    observed_date: date
    clock_date: date


class ChronologyViolation(ValueError):
    """The saved business rows violate an authored initial-state rule."""


def validate_rules(rules: list[ChronologyRule], domain: DomainModel) -> None:
    if len({r.id for r in rules}) != len(rules):
        raise ValueError("Chronology rule IDs must be unique")
    for rule in rules:
        entity = domain.entities.get(rule.entity)
        dates = entity.fields.get(rule.date_field) if entity else None
        field = entity.fields.get(rule.when.field) if entity else None
        if dates is None or dates.type != "string":
            raise ValueError(
                f"Chronology rule {rule.id!r} requires a declared ISO date string at {rule.entity}.{rule.date_field}"
            )
        if (
            field is None
            or field.type not in {"string", "enum", "integer", "boolean"}
            or not valid_seed_value(field, rule.when.equals)
        ):
            raise ValueError(
                f"Chronology rule {rule.id!r} has an invalid condition on {rule.entity}.{rule.when.field}"
            )


def native_clock(provider: str, seed: JsonObject) -> datetime | None:
    if provider != "automationbench":
        return None
    meta = seed.get("meta")
    if not isinstance(meta, dict) or "current_time" not in meta:
        return None
    native = meta["current_time"]
    message = "AutomationBench meta.current_time must be an ISO timestamp with timezone"
    if not isinstance(native, str):
        raise ChronologyViolation(message)
    try:
        moment = datetime.fromisoformat(native)
    except ValueError as error:
        raise ChronologyViolation(message) from error
    if moment.utcoffset() is None:
        raise ChronologyViolation(message)
    return moment.astimezone(UTC)


def calendar_date(value: str, date_format: Literal["date", "datetime"]) -> date:
    if date_format == "datetime":
        moment = datetime.fromisoformat(value)
        if moment.utcoffset() is None:
            raise ValueError("Timestamp needs a timezone offset")
        return moment.astimezone(UTC).date()
    observed = date.fromisoformat(value)
    if observed.isoformat() != value:
        raise ValueError("Expected an ISO YYYY-MM-DD date")
    return observed


def check_chronology(
    rules: list[ChronologyRule],
    clock: datetime | None,
    rows: DomainRows,
    provider: str,
    provider_seed: JsonObject,
) -> list[ChronologyObservation]:
    if not rules:
        return []
    if clock is None or clock.utcoffset() != timedelta(0):
        raise ChronologyViolation("Chronology requires a saved UTC scenario clock")
    native = native_clock(provider, provider_seed)
    if native is not None and native != clock:
        raise ChronologyViolation(
            "Scenario clock disagrees with AutomationBench meta.current_time"
        )
    today = clock.date()
    observations = []
    for rule in rules:
        representation = (
            "an ISO date"
            if rule.format == "date"
            else "a timezone-aware ISO timestamp with a UTC date"
        )
        for row in sorted(rows.get(rule.entity, []), key=lambda record: record["id"]):
            if not rule.applies_to(row):
                continue
            value = row.get(rule.date_field)
            description = f"Chronology rule {rule.id!r}: {rule.entity}[{row['id']}].{rule.date_field} = {value!r}; expected {representation} before {today.isoformat()} UTC"
            if not isinstance(value, str):
                raise ChronologyViolation(description)
            try:
                observed = calendar_date(value, rule.format)
            except (ValueError, OverflowError) as error:
                raise ChronologyViolation(description) from error
            if observed >= today:
                raise ChronologyViolation(description)
            observations.append(
                ChronologyObservation(
                    rule_id=rule.id,
                    entity=rule.entity,
                    record_id=row["id"],
                    date_field=rule.date_field,
                    observed_date=observed,
                    clock_date=today,
                )
            )
    return observations


class BusinessEvent(ContractModel):
    """A recorded occurrence or a scheduled instant for one durable business row."""

    id: NonBlankText
    entity: EntityName
    record_id: NonBlankText
    kind: Slug
    at: AwareDatetime
    actor: NonBlankText
    prerequisites: list[NonBlankText] = Field(default_factory=list)


class EventClaim(ContractModel):
    """What a message asserts about a record, separate from its prose."""

    kind: Literal["allegation", "confirmation", "reminder", "overdue"]
    entity: EntityName
    record_id: NonBlankText
    event_type: Slug
    event_id: NonBlankText | None = None


_REQUIRED_PREDECESSOR = {
    "cancellation_fee_capture": "cancellation",
    "settlement": "approval",
}
_SCHEDULED = {"scheduled_pickup", "deadline"}


def check_business_events(
    events: list[BusinessEvent],
    rows: DomainRows,
    clock: datetime,
    *,
    shared: dict[str, BusinessEvent] | None = None,
) -> dict[str, BusinessEvent]:
    """Check new events against the already validated history and the merged rows."""
    known = dict(shared or {})
    records = {(table, row["id"]) for table, group in rows.items() for row in group}
    for event in sorted(events, key=lambda e: e.at):
        identity = (event.entity, event.record_id)
        label = f"{event.kind} {event.id} on {event.entity}[{event.record_id}] at {event.at.isoformat()}"
        if event.id in known:
            raise ChronologyViolation(f"Duplicate business event ID in {label}")
        if identity not in records:
            raise ChronologyViolation(f"Missing business record for {label}")
        if event.at > clock and event.kind not in _SCHEDULED:
            raise ChronologyViolation(
                f"{label} is after the saved clock {clock.isoformat()}"
            )
        preceding = set()
        for key in event.prerequisites:
            parent = known.get(key)
            if parent is None or parent.at >= event.at:
                raise ChronologyViolation(f"{label} requires earlier event {key}")
            if (parent.entity, parent.record_id) == identity:
                preceding.add(parent.kind)
        required = _REQUIRED_PREDECESSOR.get(event.kind)
        if required and required not in preceding:
            raise ChronologyViolation(
                f"{label} requires earlier {required} on the same record"
            )
        known[event.id] = event
    return known


def check_claims(
    message_id: str,
    at: datetime,
    claims: list[EventClaim],
    events: dict[str, BusinessEvent],
    rows: DomainRows,
) -> None:
    for claim in claims:
        label = (
            f"Message {message_id} at {at.isoformat()} — {claim.kind} of "
            f"{claim.event_type} on {claim.entity}[{claim.record_id}]"
        )
        if claim.kind == "allegation" and claim.event_id is None:
            if not any(
                row["id"] == claim.record_id for row in rows.get(claim.entity, [])
            ):
                raise ChronologyViolation(f"{label} references a missing record")
            continue
        event = events.get(claim.event_id)
        if event is None:
            raise ChronologyViolation(
                f"{label} lacks a timestamped business event ({claim.event_id})"
            )
        if (event.entity, event.record_id, event.kind) != (
            claim.entity,
            claim.record_id,
            claim.event_type,
        ):
            raise ChronologyViolation(f"{label} disagrees with event {event.id}")
        if claim.kind == "reminder":
            valid = event.kind in _SCHEDULED and at < event.at
        elif claim.kind == "overdue":
            valid = event.kind == "deadline" and at > event.at
        else:
            valid = at >= event.at
        if not valid:
            raise ChronologyViolation(
                f"{label} conflicts with event {event.id} at {event.at.isoformat()}"
            )
