"""Identify task operations from the exact approved catalog used by replay."""

from ...models import DomainToolSpec, JsonObject, ProviderToolSpec, ToolSpec


def _properties(schema: JsonObject) -> dict:
    properties = schema.get("properties", {})
    return properties if isinstance(properties, dict) else {}


class ToolCapabilities:
    def __init__(self, tools: list[ToolSpec]) -> None:
        self._tools = tools

    def read_field(self, entity: str, field: str) -> list[str]:
        return [
            tool.id
            for tool in self._tools
            if isinstance(tool, DomainToolSpec)
            and tool.entity == entity
            and _properties(tool.parameters).keys() == {"id"}
            and field in _properties(tool.returns)
        ]

    def update_field(self, entity: str, field: str) -> list[str]:
        result = []
        for tool in self._tools:
            if not isinstance(tool, DomainToolSpec) or tool.entity != entity:
                continue
            props = _properties(tool.parameters)
            if props.keys() != {"id", "changes"}:
                continue
            changes = props["changes"]
            if not isinstance(changes, dict):
                continue
            ref = changes.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                definitions = tool.parameters.get("$defs", {})
                if not isinstance(definitions, dict):
                    continue
                changes = definitions.get(ref.removeprefix("#/$defs/"))
            if isinstance(changes, dict) and field in _properties(changes):
                required = changes.get("required", [])
                if isinstance(required, list) and set(required) <= {field}:
                    result.append(tool.id)
        return result

    def read_evidence(self, service_id: str) -> list[str]:
        return self._provider_operations(
            service_id,
            {
                "gmail_get_email_by_id": {"message_id"},
                "slack_get_channel_messages": {"channel"},
                "slack_list_channel_messages": {"channel"},
            },
        )

    def send_email(self, service_id: str) -> list[str]:
        return self._provider_operations(
            service_id, {"gmail_send_email": {"to", "subject", "body"}}
        )

    def reply_email(self, service_id: str) -> list[str]:
        return self._provider_operations(
            service_id, {"gmail_reply_to_email": {"message_id", "body"}}
        )

    def _provider_operations(
        self, service_id: str, shapes: dict[str, set[str]]
    ) -> list[str]:
        result = []
        for tool in self._tools:
            if not isinstance(tool, ProviderToolSpec) or tool.service_id != service_id:
                continue
            fields = shapes.get(tool.native_name)
            required = tool.parameters.get("required", [])
            if (
                fields
                and fields <= _properties(tool.parameters).keys()
                and isinstance(required, list)
                and set(required) <= fields
            ):
                result.append(tool.id)
        return result
