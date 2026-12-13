"""Resolve authored events and message claims to durable row and event identities."""

from ...chronology import BusinessEvent, EventClaim
from ...runtime.seeds import stable_id
from ...scenarios import CaseHistory, WorldBackground


class HistoryBindings:
    def __init__(
        self,
        seed: str,
        records: dict[str, dict[str, str]],
        events: list[BusinessEvent],
    ) -> None:
        self.records = records
        self.ids = {e.id: stable_id(seed, f"event/{e.id}") for e in events}
        if len(self.ids) != len(events):
            raise ValueError("Business event keys must be unique")
        self.events = [
            event.model_copy(
                update={
                    "id": self.ids[event.id],
                    "record_id": self.record_id(event),
                    "prerequisites": [self.ids.get(k, k) for k in event.prerequisites],
                }
            )
            for event in sorted(events, key=lambda e: e.at)
        ]

    def record_id(self, item: BusinessEvent | EventClaim) -> str:
        return self.records.get(item.entity, {}).get(item.record_id, item.record_id)

    def claims(self, claims: list[EventClaim]) -> list[EventClaim]:
        return [
            claim.model_copy(
                update={
                    "record_id": self.record_id(claim),
                    "event_id": self.ids.get(claim.event_id, claim.event_id),
                }
            )
            for claim in claims
        ]


def case_history(shared: WorldBackground, combined: WorldBackground) -> CaseHistory:
    return CaseHistory(
        business_events=combined.business_events[len(shared.business_events) :],
        messages=combined.events[len(shared.events) :],
    )
