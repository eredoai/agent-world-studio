"""Identify task operations from the exact approved catalog used by replay."""

from dataclasses import dataclass

from ...models import (
    CompanySpec,
    DomainModel,
    DomainToolSpec,
    JsonObject,
    ProviderToolSpec,
    ServicesSpec,
    ToolCatalog,
    ToolSpec,
)
from ...runtime.world import WorldDefinition


@dataclass(frozen=True)
class PlanningContracts:
    """A private copy of the world data used across a set of plan checks."""

    company: CompanySpec
    domain: DomainModel
    services: ServicesSpec
    catalog: ToolCatalog

    @classmethod
    def from_world(cls, world: WorldDefinition) -> "PlanningContracts":
        return cls(world.company, world.domain, world.services, world.catalog)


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

    def creation_schemas(self, entity: str) -> dict[str, JsonObject]:
        result = {}
        for tool in self._tools:
            if not isinstance(tool, DomainToolSpec) or tool.entity != entity:
                continue
            props = _properties(tool.parameters)
            if props.keys() == {"values"}:
                ref = props["values"].get("$ref", "")
                if ref.startswith("#/$defs/"):
                    result[tool.id] = tool.parameters["$defs"][
                        ref.removeprefix("#/$defs/")
                    ]
        return result

    def create_record(self, entity: str, fields: set[str]) -> list[str]:
        return [
            name
            for name, schema in self.creation_schemas(entity).items()
            if set(schema.get("required", [])) <= fields <= _properties(schema).keys()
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

    def post_slack(self, service_id: str, *, threaded: bool) -> list[str]:
        fields = {"channel", "text"}
        shapes = {"slack_send_channel_message": fields}
        if threaded:
            fields.add("thread_ts")
            shapes["slack_reply_to_channel_message"] = fields
        return self._provider_operations(service_id, shapes)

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
