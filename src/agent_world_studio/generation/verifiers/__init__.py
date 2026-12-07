"""Bind typed outcome intents to actual seeded facts and private score assertions."""

from collections.abc import Callable

from pydantic import JsonValue

from ...models import JsonObject, PolicySpec
from ...runtime.domain_store import DomainRows
from ...scenarios import (
    EmailSent,
    FieldEquals,
    InfeasibleScenario,
    PreserveUnrelated,
    RealizedBranch,
    RecordCount,
    RecordExists,
    RecordLocator,
    RecordReference,
    VerifierSpec,
)
from ...task_plans import FieldChanged, ResponseSent, ValueSource


def value_for(
    effect: FieldChanged | ResponseSent, read: Callable[[ValueSource], JsonValue]
) -> str:
    source = effect.value_from
    if effect.condition is not None:
        branch = RealizedBranch.from_effect(effect, read(effect.condition.source))
        source = branch.selected_source
    value = read(source)
    if not isinstance(value, str) or not value.strip():
        raise InfeasibleScenario(
            f"{source.role}.{source.field} is not usable message or field content"
        )
    return value


def compile_verifier(
    effect: FieldChanged | ResponseSent,
    *,
    provider: str,
    entities: dict[str, str],
    ids: dict[str, str],
    facts: dict[str, JsonObject],
    rows: DomainRows,
    references: dict[str, dict[str, str]],
    policies: list[PolicySpec],
) -> VerifierSpec:
    def read(source: ValueSource) -> JsonValue:
        if source.field not in facts[source.role]:
            raise InfeasibleScenario(
                f"Missing seeded value at {source.role}.{source.field}"
            )
        return facts[source.role][source.field]

    if effect.condition is not None:
        left, right = read(effect.value_from), read(effect.condition.otherwise)
        if (
            not isinstance(left, str)
            or not left.strip()
            or not isinstance(right, str)
            or not right.strip()
            or left == right
        ):
            raise InfeasibleScenario(
                "Conditional branches need distinct, observable text values"
            )
    expected = value_for(effect, read)
    if isinstance(effect, FieldChanged):
        if facts[effect.role].get(effect.field) == expected:
            raise InfeasibleScenario("Target field already contains the required value")
        target = FieldEquals(
            id="target_field",
            entity=entities[effect.role],
            record_id=ids[effect.role],
            field=effect.field,
            expected=expected,
        )
    else:
        recipient = read(effect.recipient)
        if (
            not isinstance(recipient, str)
            or recipient.count("@") != 1
            or any(x in recipient for x in (",", ";", "\n", "\r", " "))
        ):
            raise InfeasibleScenario("Task recipient is not a single email address")
        target = EmailSent(
            id="sent_email",
            recipient=recipient,
            body=expected,
            reply_to_message_id=ids[effect.reply_to_role]
            if effect.reply_to_role
            else None,
        )
    checks = [target]
    for index, (role, entity) in enumerate(entities.items(), 1):
        checks.append(
            RecordExists(id=f"record_{index}", entity=entity, record_id=ids[role])
        )
        for n, (name, foreign_role) in enumerate(references[role].items(), 1):
            checks.append(
                RecordReference(
                    id=f"reference_{index}_{n}",
                    entity=entity,
                    record_id=ids[role],
                    field=name,
                    target=RecordLocator(
                        entity=entities[foreign_role], record_id=ids[foreign_role]
                    ),
                )
            )
    checks.extend(
        RecordCount(id=f"count_{entity}", entity=entity, expected=len(seeded))
        for entity, seeded in rows.items()
    )
    policy_assertions = {}
    for policy in policies:
        if (
            policy.enforcement != "reply_in_original_thread"
            or not isinstance(effect, ResponseSent)
            or not effect.reply_to_role
            or not isinstance(target, EmailSent)
            or target.reply_to_message_id != ids[effect.reply_to_role]
        ):
            raise InfeasibleScenario(
                f"No original-thread assertion bound to policy {policy.id!r}"
            )
        policy_assertions[policy.id] = target.id
    return VerifierSpec(
        provider=provider,
        assertions=[*checks, PreserveUnrelated(id="unrelated_state")],
        policy_assertions=policy_assertions,
    )
