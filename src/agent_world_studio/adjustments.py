"""Business rule for adjustment requests in worlds with the taxi policy."""

from typing import Literal, Self

from .models import DomainModel, EnumField, JsonObject, PolicySpec, ReferenceField
from .runtime.domain_store import DomainRows

POLICY_ID = "duplicate_adjustments"
BLOCKING_STATUSES = ("pending", "approved", "settled")


class DuplicateAdjustmentPolicy(PolicySpec):
    id: Literal["duplicate_adjustments"]

    @classmethod
    def bind(cls, policies: list[PolicySpec], domain: DomainModel) -> Self | None:
        policy = next((p for p in policies if p.id == POLICY_ID), None)
        if policy is None:
            return None
        entity = domain.entities.get("adjustment_requests")
        fields = entity.fields if entity else {}
        trip = fields.get("trip_id")
        charge = fields.get("charge_type")
        status = fields.get("billing_status")
        if not (
            isinstance(trip, ReferenceField)
            and trip.required
            and trip.target == "trips"
            and isinstance(charge, EnumField)
            and charge.required
            and isinstance(status, EnumField)
            and status.required
            and set(BLOCKING_STATUSES).issubset(status.values)
        ):
            raise ValueError(
                "duplicate_adjustments requires adjustment_requests with required "
                "trip_id referencing trips, charge_type enum and billing_status "
                "enum including pending, approved and settled"
            )
        return cls.model_validate(policy.model_dump())

    def creation_conflict(
        self, existing: list[JsonObject], request: JsonObject
    ) -> str | None:
        for row in existing:
            if (
                row["billing_status"] in BLOCKING_STATUSES
                and row["trip_id"] == request["trip_id"]
                and row["charge_type"] == request["charge_type"]
            ):
                return (
                    f"{self.id}: adjustment {row['id']} is already "
                    f"{row['billing_status']} for trip {row['trip_id']} and charge "
                    f"{row['charge_type']}. Do not create another request."
                )
        return None

    def conflict(self, initial: DomainRows, final: DomainRows) -> str | None:
        """Only new requests are subject to the creation rule, including repeat inserts."""
        before = list(initial.get("adjustment_requests", []))
        seeded = {row["id"] for row in before}
        for row in final.get("adjustment_requests", []):
            if row["id"] in seeded:
                continue
            if conflict := self.creation_conflict(before, row):
                return conflict
            before.append(row)
        return None
