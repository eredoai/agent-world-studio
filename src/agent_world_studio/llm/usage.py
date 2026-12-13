"""Summarize provider-reported usage without retaining requests or completions."""

from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field


def _tokens(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _cost(value: object) -> Decimal | None:
    if not isinstance(value, (int, float, str, Decimal)) or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _sum[T: (int, Decimal)](a: T | None, b: T | None) -> T | None:
    return None if a is None or b is None else a + b


class Usage(BaseModel):
    calls: int = 0
    prompt_tokens: int | None = 0
    completion_tokens: int | None = 0
    cached_tokens: int | None = 0
    cost_usd: Decimal | None = Decimal(0)

    # Some endpoints supply only an aggregate. Keep it through serialization.
    reported_tokens: int | None = Field(
        default=None, ge=0, strict=True, exclude_if=lambda v: v is None
    )

    def record(self, usage: object) -> None:
        data = usage if isinstance(usage, dict) else {}
        details = data.get("prompt_tokens_details")
        self.add(
            Usage(
                calls=1,
                prompt_tokens=_tokens(data.get("prompt_tokens")),
                completion_tokens=_tokens(data.get("completion_tokens")),
                cached_tokens=_tokens(details.get("cached_tokens"))
                if isinstance(details, dict)
                else None,
                cost_usd=_cost(data.get("cost")),
                reported_tokens=_tokens(data.get("total_tokens")),
            )
        )

    def add(self, other: "Usage") -> None:
        total = _sum(self.total_tokens, other.total_tokens)
        self.calls += other.calls
        self.prompt_tokens = _sum(self.prompt_tokens, other.prompt_tokens)
        self.completion_tokens = _sum(self.completion_tokens, other.completion_tokens)
        self.cached_tokens = _sum(self.cached_tokens, other.cached_tokens)
        self.cost_usd = _sum(self.cost_usd, other.cost_usd)
        if self.prompt_tokens is None or self.completion_tokens is None:
            self.reported_tokens = total

    @property
    def total_tokens(self) -> int | None:
        if self.prompt_tokens is None or self.completion_tokens is None:
            return self.reported_tokens
        return self.prompt_tokens + self.completion_tokens

    def average_cost(self, count: int) -> str | None:
        if self.cost_usd is None or not count:
            return None
        return str(self.cost_usd / count)


def combined(items: Iterable[Usage | None]) -> Usage | None:
    result = Usage()
    for item in items:
        if item is None:
            return None
        result.add(item)
    return result if result.calls else None
