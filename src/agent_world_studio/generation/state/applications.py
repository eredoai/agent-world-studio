"""Build native Gmail and Slack seeds from canonical business and evidence roles."""

from base64 import urlsafe_b64decode
from datetime import timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address
from typing import NamedTuple

from ...models import DomainModel, JsonObject, ServicesSpec
from ...runtime.session import WorldSession
from ...scenarios import InfeasibleScenario, ToolCall, WorldBackground
from ...task_plans import EvidencePresent
from ...verification.replay import call
from ..tasks.capabilities import ToolCapabilities
from ...runtime.seeds import scenario_time, stable_id


class _Channel(NamedTuple):
    id: str
    name: str
    created_at: str
    members: list[str]


class _Message(NamedTuple):
    id: str
    channel_id: str
    ts: str
    text: str
    created_at: str
    user_id: str


def gmail_sender_bindings(
    domain: DomainModel,
    entities: dict[str, str],
    facts: dict[str, JsonObject],
    services: ServicesSpec,
    requirements: list[EvidencePresent],
) -> dict[str, str]:
    """Resolve a Gmail sender only from the declared email on its own subject."""
    gmail = {s.id for s in services.services if s.app == "gmail"}
    bindings = {}
    for item in requirements:
        if item.service_id not in gmail:
            continue
        subject = item.subject_role
        field = domain.entities[entities[subject]].fields.get("email")
        value = facts[subject].get("email")
        if field is None or field.type != "string" or value in (None, ""):
            continue
        if not isinstance(value, str):
            raise InfeasibleScenario(f"{subject}.email must contain one email address")
        try:
            address = Address(addr_spec=value)
        except (HeaderParseError, ValueError) as error:
            raise InfeasibleScenario(
                f"{subject}.email must contain one email address"
            ) from error
        if (
            not address.username
            or not address.domain
            or any(c.isspace() or c in ",;" for c in value)
        ):
            raise InfeasibleScenario(f"{subject}.email must contain one email address")
        bindings[item.role] = value
    return bindings


def build_evidence(
    provider: str,
    services: ServicesSpec,
    requirements: list[EvidencePresent],
    content: dict[str, str],
    ids: dict[str, str],
    seed: str,
    historical_days: int = 1,
    *,
    sender_bindings: dict[str, str] | None = None,
    unrelated_message_id: str | None = None,
    unrelated_slack_channel: str | None = None,
    background: WorldBackground | None = None,
) -> tuple[JsonObject, dict[str, JsonObject]]:
    apps = {s.id: s.app for s in services.services}
    gmail = []
    channels = []
    messages = []
    roles = {}
    users = [
        {"id": "UDISPATCH", "name": "Dispatcher", "email": "dispatch@example.test"}
    ]
    anchor = scenario_time(seed, historical_days)
    start = anchor - timedelta(minutes=max(30, len(requirements) + 1))
    timestamp = start.replace(tzinfo=None).isoformat()
    for index, req in enumerate(requirements, 1):
        app = apps[req.service_id]
        native_id = stable_id(seed, req.role)
        body = content[req.role]
        event_time = start + timedelta(minutes=index)
        if app == "gmail":
            sender = (sender_bindings or {}).get(
                req.role, f"contact-{native_id[:8]}@example.test"
            )
            ids[req.role] = native_id
            gmail.append(
                (
                    native_id,
                    sender,
                    f"Case {ids[req.subject_role]}",
                    body,
                    event_time.replace(tzinfo=None).isoformat(),
                )
            )
        elif app == "slack":
            channel_id = f"C{native_id[:10]}"
            ids[req.role] = channel_id
            channels.append(
                _Channel(
                    channel_id,
                    f"case-{ids[req.subject_role]}-{native_id[:4]}",
                    timestamp,
                    ["UDISPATCH"],
                )
            )
            messages.append(
                _Message(
                    native_id,
                    channel_id,
                    f"{int(event_time.timestamp())}.{index:06}",
                    body,
                    event_time.replace(tzinfo=None).isoformat(),
                    "UDISPATCH",
                )
            )
        else:
            raise InfeasibleScenario(f"No native evidence materializer for {app!r}")
        roles[req.role] = {"content": body}
        if app == "gmail":
            roles[req.role]["sender"] = sender

    if unrelated_message_id is not None:
        gmail.append(
            (
                unrelated_message_id,
                f"contact-{unrelated_message_id[:8]}@example.test",
                "Contact details",
                "Please confirm the address for future correspondence.",
                timestamp,
            )
        )
    if unrelated_slack_channel is not None:
        channels.append(
            _Channel(
                unrelated_slack_channel, "other-dispatch", timestamp, ["UDISPATCH"]
            )
        )
        messages.append(
            _Message(
                stable_id(seed, "unrelated_slack"),
                unrelated_slack_channel,
                f"{int(start.timestamp())}.000001",
                "Shift handover",
                timestamp,
                "UDISPATCH",
            )
        )
    result = {}
    if background is not None:
        if "slack" in apps.values():
            users.extend(
                {"id": p.id, "name": p.name, "email": p.email}
                for p in background.employees
            )
        emails = {
            p.id: p.email
            for group in (background.customers, background.employees)
            for p in group
        }
        history = "C" + stable_id(background.world_revision, "population/history")
        first_slack = next((e for e in background.events if e.app == "slack"), None)
        if first_slack is not None:
            channels.append(
                _Channel(
                    history,
                    "operations-history",
                    first_slack.at.replace(tzinfo=None).isoformat(),
                    [u["id"] for u in users],
                )
            )
        for event in background.events:
            at = event.at.replace(tzinfo=None).isoformat()
            if event.app == "gmail":
                sender = emails.get(
                    event.customer_id or event.employee_id, "operations@example.test"
                )
                gmail.append((event.id, sender, event.subject, event.text, at))
            elif event.app == "slack":
                messages.append(
                    _Message(
                        event.id,
                        history,
                        f"{event.at.timestamp():.6f}",
                        event.text,
                        at,
                        event.employee_id or "UDISPATCH",
                    )
                )
        if (
            provider == "automationbench"
            and "hubspot" in apps.values()
            and background.customers
        ):
            result["hubspot"] = {
                "contacts": [
                    {
                        "id": p.id,
                        "email": p.email,
                        "firstname": p.first_name,
                        "lastname": p.last_name,
                        "lifecycle_stage": "customer",
                        "created_at": background.as_of.isoformat(),
                        "updated_at": background.as_of.isoformat(),
                    }
                    for p in background.customers
                ]
            }
    if provider == "automationbench":
        result["meta"] = {"current_time": anchor.isoformat()}
        if gmail:
            result["gmail"] = {
                "messages": [
                    {
                        "id": mid,
                        "thread_id": stable_id(mid, "thread"),
                        "from_": sender,
                        "to": ["dispatch@example.test"],
                        "subject": subject,
                        "body_plain": body,
                        "date": date + "Z",
                    }
                    for mid, sender, subject, body, date in gmail
                ]
            }
        if channels or len(users) > 1:
            result["slack"] = {
                "users": users,
                "channels": [
                    {"id": c.id, "name": c.name, "member_ids": c.members}
                    for c in channels
                ],
                "messages": [
                    {
                        "ts": m.ts,
                        "channel_id": m.channel_id,
                        "user_id": m.user_id,
                        "text": m.text,
                    }
                    for m in messages
                ],
            }
    elif provider == "env0":
        if gmail:
            result["gmail"] = {
                "users": {
                    "default": {
                        "user": {
                            "id": "default",
                            "email": "dispatch@example.test",
                            "displayName": "Dispatcher",
                        },
                        "threads": [
                            {"id": stable_id(mid, "thread")}
                            for mid, _, _, _, _ in gmail
                        ],
                        "messages": [
                            {
                                "id": mid,
                                "threadId": stable_id(mid, "thread"),
                                "sender": sender,
                                "to": "dispatch@example.test",
                                "subject": subject,
                                "body": body,
                                "internalDate": date,
                            }
                            for mid, sender, subject, body, date in gmail
                        ],
                    }
                }
            }
        if channels or len(users) > 1:
            result["slack"] = {
                "workspaces": {
                    "workspace_001": {
                        "workspace": {
                            "id": "workspace_001",
                            "team_id": "TDISPATCH",
                            "name": "Dispatch",
                        },
                        "users": users,
                        "channels": [
                            {
                                "id": c.id,
                                "name": c.name,
                                "creator_id": "UDISPATCH",
                                "created_at": c.created_at,
                            }
                            for c in channels
                        ],
                        "channel_members": [
                            {"channel_id": c.id, "user_id": member}
                            for c in channels
                            for member in c.members
                        ],
                        "messages": [m._asdict() for m in messages],
                    }
                }
            }
    else:
        raise InfeasibleScenario(
            f"No scenario materializer registered for {provider!r}"
        )
    return result, roles


def observed_evidence(provider: str, app: str, result: JsonObject) -> JsonObject:
    if app == "slack":
        messages = result["messages"]
        if len(messages) != 1:
            raise InfeasibleScenario(
                "Expected one operational message in the task channel"
            )
        return {"content": messages[0]["text"]}
    if provider == "automationbench":
        message = result["message"]
        return {"content": message["body_plain"], "sender": message["from"]}
    payload = result["payload"]
    header = next(h["value"] for h in payload["headers"] if h["name"].lower() == "from")
    data = payload["body"]["data"]
    body = urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode()
    return {"content": body, "sender": header}


def validate_evidence(
    session: WorldSession,
    provider: str,
    apps: dict[str, str],
    requirements: list[EvidencePresent],
    facts: dict[str, JsonObject],
    ids: dict[str, str],
    required_tool_ids: list[str],
) -> None:
    """Read every seeded clue, including the inactive side of conditional workflows."""
    catalog = ToolCapabilities(
        [tool for tool in session.tools() if tool.id in required_tool_ids]
    )
    for requirement in requirements:
        app = apps[requirement.service_id]
        reads = catalog.read_evidence(requirement.service_id)
        if not reads:
            raise InfeasibleScenario(f"No scoped read for {requirement.role}")
        name = "message_id" if app == "gmail" else "channel"
        result = call(
            session, ToolCall(tool_id=reads[0], arguments={name: ids[requirement.role]})
        )
        if observed_evidence(provider, app, result) != facts[requirement.role]:
            raise InfeasibleScenario(
                f"Observable {app} evidence differs from the seed for {requirement.role}"
            )
