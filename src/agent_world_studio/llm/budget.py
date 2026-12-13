"""Durable request reservations shared by generation, solver and grader clients."""

import json
import sqlite3
from contextlib import closing
from contextvars import ContextVar
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from time import monotonic

import httpx
from pydantic import BaseModel, Field

# asyncio.to_thread and run_coroutine_threadsafe carry the scenario into replay judges.
scenario: ContextVar[str | None] = ContextVar("budget_scenario", default=None)
_SCALE = 1_000_000_000


class BudgetError(ValueError):
    """Stop submitting paid requests. Never interpret this as an incorrect response."""


def _units(usd: Decimal) -> int:
    return int((usd * _SCALE).to_integral_value(rounding=ROUND_CEILING))


def create_budget(
    path: Path,
    *,
    total_usd: Decimal,
    request_usd: Decimal,
    scenario_usd: Decimal,
    max_requests: int,
    max_tokens: int,
) -> None:
    """Provision a new ledger. request_usd must bound any single upstream call."""
    for amount in (total_usd, request_usd, scenario_usd):
        if (
            not amount.is_finite()
            or not 0 < amount <= 1_000_000
            or amount.as_tuple().exponent < -9
        ):
            raise ValueError(
                "Use positive USD amounts with at most nine decimal places"
            )
    if not request_usd <= scenario_usd <= total_usd:
        raise ValueError("Require request_usd <= scenario_usd <= total_usd")
    if any(type(n) is not int or n < 1 for n in (max_requests, max_tokens)):
        raise ValueError(
            "Request and completion token limits must be positive integers"
        )
    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE budget (
                available INTEGER, reserve INTEGER, scenario_limit INTEGER,
                requests_left INTEGER, max_tokens INTEGER, stopped TEXT
            );
            CREATE TABLE calls (
                id INTEGER PRIMARY KEY, stage TEXT, scenario TEXT, model TEXT,
                state TEXT, charge INTEGER, prompt_tokens INTEGER, completion_tokens INTEGER,
                cached_tokens INTEGER, http_status INTEGER, elapsed_ms INTEGER
            );
            CREATE INDEX by_scenario ON calls(scenario);
        """)
        db.execute(
            "INSERT INTO budget VALUES (?,?,?,?,?,NULL)",
            (
                _units(total_usd),
                _units(request_usd),
                _units(scenario_usd),
                max_requests,
                max_tokens,
            ),
        )


def _open(path: Path) -> sqlite3.Connection:
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise BudgetError("Use an existing absolute budget ledger path")
    return sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)


def _reserve(path: Path, stage: str, model: str) -> tuple[int, int]:
    key = scenario.get()
    if stage in {"judge", "solver"}:
        if key is None:
            raise BudgetError("Missing evaluation scenario for budget reservation")
        key = "evaluation/" + key
    elif key:
        key = "generation/" + key
    with closing(_open(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        available, reserve, limit, left, tokens, stopped = db.execute(
            "SELECT * FROM budget"
        ).fetchone()
        if stopped:
            raise BudgetError(stopped)
        if left <= 0 or available < reserve:
            raise BudgetError("Insufficient remaining request or spending budget")
        if key:
            (used,) = db.execute(
                "SELECT COALESCE(SUM(charge),0) FROM calls WHERE scenario=?", (key,)
            ).fetchone()
            if used + reserve > limit:
                raise BudgetError(f"Insufficient remaining scenario budget for {key}")
        db.execute(
            "UPDATE budget SET available=available-reserve, requests_left=requests_left-1"
        )
        call = db.execute(
            "INSERT INTO calls(stage,scenario,model,state,charge) VALUES (?,?,?,'reserved',?)",
            (stage, key, model, reserve),
        )
        return call.lastrowid, tokens


class Usage(BaseModel):
    cost: Decimal = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    prompt_tokens: int = Field(strict=True, ge=0)
    completion_tokens: int = Field(strict=True, ge=0)
    prompt_tokens_details: dict | None = None


def _settle(
    path: Path, call: int, status: int | None, usage: Usage | None, elapsed: int
) -> None:
    with closing(_open(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        (reserve,) = db.execute(
            "SELECT charge FROM calls WHERE id=?", (call,)
        ).fetchone()
        cost = _units(usage.cost) if usage else reserve
        stopped = None
        if usage is None and (status is None or status < 400):
            stopped = "No reliable usage returned. Full reservation retained."
        elif cost > reserve:
            stopped = "Provider cost exceeded the per-request reservation."
        cached = (
            (usage.prompt_tokens_details or {}).get("cached_tokens") if usage else None
        )
        db.execute(
            """UPDATE calls SET state=?, charge=?, prompt_tokens=?, completion_tokens=?,
               cached_tokens=?, http_status=?, elapsed_ms=? WHERE id=?""",
            (
                "measured" if usage else "unknown",
                cost,
                usage.prompt_tokens if usage else None,
                usage.completion_tokens if usage else None,
                cached if type(cached) is int else None,
                status,
                elapsed,
                call,
            ),
        )
        db.execute(
            "UPDATE budget SET available=available+?, stopped=COALESCE(stopped,?)",
            (reserve - cost, stopped),
        )
    if stopped and usage:
        raise BudgetError(stopped)


def spending_report(path: Path) -> dict:
    """Return measured and unconfirmed charges separately, including retries."""
    with closing(_open(path)) as db:
        db.execute("BEGIN")
        available, reserve, limit, left, tokens, stopped = db.execute(
            "SELECT * FROM budget"
        ).fetchone()
        rows = db.execute("""
            SELECT stage, state, COUNT(*), SUM(charge), SUM(prompt_tokens),
                   SUM(completion_tokens), SUM(cached_tokens)
            FROM calls GROUP BY stage, state ORDER BY stage, state
        """)
        return {
            "available_usd": str(Decimal(available) / _SCALE),
            "request_usd": str(Decimal(reserve) / _SCALE),
            "scenario_usd": str(Decimal(limit) / _SCALE),
            "requests_left": left,
            "max_tokens": tokens,
            "stopped": stopped,
            "calls": [
                dict(
                    stage=stage,
                    state=state,
                    count=count,
                    usd=str(Decimal(cost) / _SCALE),
                    prompt_tokens=prompt,
                    completion_tokens=completion,
                    cached_tokens=cached,
                )
                for stage, state, count, cost, prompt, completion, cached in rows
            ],
        }


class BudgetTransport(httpx.AsyncBaseTransport):
    """Only non-streaming Chat Completions with provider-reported USD costs."""

    def __init__(self, path: Path, stage: str, upstream: httpx.AsyncBaseTransport):
        self.path = path
        self.stage = stage
        self.upstream = upstream

    async def aclose(self) -> None:
        await self.upstream.aclose()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            return await self._send(request)
        except BudgetError as error:
            if self.stage != "solver":
                raise
            # The OpenAI SDK wraps transport exceptions as retryable connection
            # failures. Preserve the reason and end the attempt without a score.
            return httpx.Response(
                402, json={"error": {"message": str(error), "type": "budget_error"}}
            )

    async def _send(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(await request.aread())
        if (
            request.method != "POST"
            or not request.url.path.endswith("/chat/completions")
            or body.get("stream")
        ):
            raise BudgetError("Budgeting requires non-streaming Chat Completions")
        stage = (
            request.extensions.get("studio_stage", self.stage)
            if self.stage == "generation"
            else self.stage
        )
        call, limit = _reserve(self.path, stage, body["model"])
        started = monotonic()
        status = usage = None
        try:
            field = (
                "max_completion_tokens"
                if "max_completion_tokens" in body
                else "max_tokens"
            )
            body[field] = min(body.get(field) or limit, limit)
            headers = httpx.Headers(request.headers)
            headers.pop("content-length", None)
            bounded = httpx.Request(
                request.method,
                request.url,
                headers=headers,
                json=body,
                extensions=request.extensions,
            )
            response = await self.upstream.handle_async_request(bounded)
            status = response.status_code
            try:
                raw = await response.aread()
            finally:
                await response.aclose()
            if response.is_success:
                try:
                    usage = Usage.model_validate(
                        json.loads(raw, parse_float=Decimal)["usage"]
                    )
                except (KeyError, TypeError, ValueError):
                    raise BudgetError(
                        "Missing or invalid provider usage and cost"
                    ) from None
            return response
        except httpx.RequestError as error:
            raise BudgetError(
                f"Unconfirmed request cost ({type(error).__name__})"
            ) from None
        finally:
            _settle(
                self.path, call, status, usage, round((monotonic() - started) * 1000)
            )


def model_client(path: Path | None, stage: str) -> httpx.AsyncClient:
    if path is None:
        return httpx.AsyncClient()
    return httpx.AsyncClient(
        transport=BudgetTransport(path, stage, httpx.AsyncHTTPTransport())
    )
