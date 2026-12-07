"""Stable identifiers and the UTC clock shared by seeded domain and app state."""

from datetime import UTC, date, datetime, timedelta
from hashlib import sha256


def stable_id(seed: str, role: str) -> str:
    return sha256(f"{seed}\0{role}".encode()).hexdigest()[:16]


def scenario_time(seed: str, historical_days: int = 1) -> datetime:
    anchor = datetime(2025, 4, 10, 9, 30, tzinfo=UTC)
    day_offset = int(stable_id(seed, "history"), 16) % max(historical_days, 1)
    return anchor - timedelta(
        days=min(day_offset, (anchor.date() - date(1971, 1, 1)).days)
    )
