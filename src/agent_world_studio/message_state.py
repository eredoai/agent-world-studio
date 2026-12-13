"""Derive AutomationBench mailbox and thread state from the saved communications."""

from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

from .models import JsonObject
from .chronology import native_clock
from .scenarios import (
    CaseHistory,
    InfeasibleScenario,
    ScenarioArtifacts,
    WorldBackground,
)

MAILBOX = "dispatch@example.test"
MESSAGE_STATE_VERSION = 1


def _gmail_fields(messages: list[dict]) -> Iterator[tuple[dict, JsonObject]]:
    last_sent: dict[str, datetime] = {}
    for message in messages:
        if message["from_"].casefold() == MAILBOX:
            thread = message["thread_id"]
            sent_at = datetime.fromisoformat(message["date"])
            last_sent[thread] = max(last_sent.get(thread, sent_at), sent_at)

    for message in messages:
        if message["from_"].casefold() == MAILBOX:
            yield message, {"label_ids": ["SENT"], "is_read": True}
        elif any(address.casefold() == MAILBOX for address in message["to"]):
            sent_at = last_sent.get(message["thread_id"])
            read = (
                sent_at is not None
                and datetime.fromisoformat(message["date"]) < sent_at
            )
            labels = ["INBOX"] if read else ["INBOX", "UNREAD"]
            yield message, {"label_ids": labels, "is_read": read}
        else:
            # Shared correspondence is searchable outside the dispatch mailbox folders.
            yield message, {"label_ids": [], "is_read": True}


def _slack_fields(messages: list[dict]) -> Iterator[tuple[dict, JsonObject]]:
    roots = {(m["channel_id"], m["ts"]) for m in messages if not m.get("thread_ts")}
    replies = Counter()
    for message in messages:
        if parent := message.get("thread_ts"):
            key = (message["channel_id"], parent)
            if key not in roots or Decimal(parent) >= Decimal(message["ts"]):
                raise InfeasibleScenario(
                    f"Slack message {message['id']} needs an earlier parent in its channel"
                )
            replies[key] += 1
    for message in messages:
        key = (message["channel_id"], message["ts"])
        yield message, {"reply_count": replies[key]}


def message_fields(seed: JsonObject) -> Iterator[tuple[dict, JsonObject]]:
    """Yield the expected fields for each native message in the combined seed."""
    if "gmail" in seed:
        yield from _gmail_fields(seed["gmail"]["messages"])
    if "slack" in seed:
        yield from _slack_fields(seed["slack"]["messages"])


def check_message_state(item: ScenarioArtifacts) -> None:
    if "message_state_version" not in item.references:
        return
    version = item.references["message_state_version"]
    if (
        item.verifier.provider != "automationbench"
        or type(version) is not int
        or version != MESSAGE_STATE_VERSION
    ):
        raise InfeasibleScenario("Unsupported message state version or provider")
    for message, fields in message_fields(item.provider_seed):
        for name, expected in fields.items():
            actual = message.get(name)
            if type(actual) is not type(expected) or actual != expected:
                raise InfeasibleScenario(
                    f"Message {message['id']} requires {name}={expected!r}, "
                    f"observed {actual!r}"
                )


def check_history_seed(
    background: WorldBackground | None, item: ScenarioArtifacts
) -> None:
    """Bind saved case facts and claims back to their actual native messages."""
    additions = item.references.get("case_history")
    if background is None:
        if additions is not None:
            raise InfeasibleScenario("Case history needs its shared background")
        return
    messages = [e for e in background.events if e.claims or e.parent_id]
    if additions is not None:
        history = CaseHistory.model_validate(additions)
        background.check_additions(history, item.domain_rows)
        messages.extend(history.messages)
    if not messages and not background.business_events:
        return
    provider = item.verifier.provider
    seed = item.provider_seed
    clock = native_clock(provider, seed)
    if item.scenario.clock != background.as_of or (clock and clock != background.as_of):
        raise InfeasibleScenario(
            "Business history differs from the saved scenario clock"
        )
    gmail = seed.get("gmail", {})
    slack = seed.get("slack", {})
    if provider == "env0":
        if gmail:
            gmail = gmail["users"]["default"]
        if slack:
            slack = slack["workspaces"]["workspace_001"]
    mail = {m["id"]: m for m in gmail.get("messages", [])}
    posts = {m["id"]: m for m in slack.get("messages", [])}
    for event in messages:
        at = event.at.astimezone(UTC).replace(tzinfo=None).isoformat()
        if event.app == "gmail":
            observed = mail.get(event.id, {})
            expected = (
                {
                    "internalDate": at,
                    "sender": event.sender,
                    "to": event.recipient,
                    "threadId": event.thread_id,
                    "body": event.text,
                }
                if provider == "env0"
                else {
                    "date": at + "Z",
                    "internal_date": at + "Z",
                    "from_": event.sender,
                    "to": [event.recipient],
                    "thread_id": event.thread_id,
                    "body_plain": event.text,
                }
            )
            expected["subject"] = event.subject
        elif event.app == "slack":
            observed = posts.get(event.id, {})
            expected = {"ts": f"{event.at.timestamp():.6f}", "text": event.text}
        else:
            raise InfeasibleScenario(f"Message {event.id} has no application")
        if any(observed.get(k) != v for k, v in expected.items()):
            raise InfeasibleScenario(
                f"Message {event.id} differs from its saved business history"
            )
