"""Build native Gmail and Slack seeds from canonical business and evidence roles."""

from base64 import urlsafe_b64decode
from datetime import timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address

from ...models import DomainModel, JsonObject, ServicesSpec
from ...runtime.session import WorldSession
from ...scenarios import InfeasibleScenario, ToolCall
from ...task_plans import EvidencePresent
from ...verification.replay import call
from ..tasks.capabilities import ToolCapabilities
from ...runtime.seeds import scenario_time, stable_id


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
) -> tuple[JsonObject, dict[str, JsonObject]]:
    apps = {s.id: s.app for s in services.services}
    gmail = []
    channels = []
    messages = []
    roles = {}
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
                (channel_id, f"case-{ids[req.subject_role]}-{native_id[:4]}")
            )
            messages.append(
                (
                    native_id,
                    channel_id,
                    f"{int(event_time.timestamp())}.{index:06}",
                    body,
                    event_time.replace(tzinfo=None).isoformat(),
                )
            )
        else:
            raise InfeasibleScenario(f"No native evidence materializer for {app!r}")
        roles[req.role] = {"content": body}
        if app == "gmail":
            roles[req.role]["sender"] = sender

    result = {}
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
        if channels:
            result["slack"] = {
                "users": [
                    {
                        "id": "UDISPATCH",
                        "name": "Dispatcher",
                        "email": "dispatch@example.test",
                    }
                ],
                "channels": [
                    {"id": cid, "name": name, "member_ids": ["UDISPATCH"]}
                    for cid, name in channels
                ],
                "messages": [
                    {"ts": ts, "channel_id": cid, "user_id": "UDISPATCH", "text": body}
                    for _, cid, ts, body, _ in messages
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
        if channels:
            result["slack"] = {
                "workspaces": {
                    "workspace_001": {
                        "workspace": {
                            "id": "workspace_001",
                            "team_id": "TDISPATCH",
                            "name": "Dispatch",
                        },
                        "users": [
                            {
                                "id": "UDISPATCH",
                                "name": "Dispatcher",
                                "email": "dispatch@example.test",
                            }
                        ],
                        "channels": [
                            {
                                "id": cid,
                                "name": name,
                                "creator_id": "UDISPATCH",
                                "created_at": timestamp,
                            }
                            for cid, name in channels
                        ],
                        "channel_members": [
                            {"channel_id": cid, "user_id": "UDISPATCH"}
                            for cid, _ in channels
                        ],
                        "messages": [
                            {
                                "id": mid,
                                "channel_id": cid,
                                "user_id": "UDISPATCH",
                                "ts": ts,
                                "text": body,
                                "created_at": date,
                            }
                            for mid, cid, ts, body, date in messages
                        ],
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
