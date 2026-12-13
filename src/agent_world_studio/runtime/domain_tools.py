"""Register and execute approved business tools against a SQLite domain store."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, NotRequired, TypedDict

from pydantic import Field, TypeAdapter, ValidationError, with_config
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema

from ..adjustments import BLOCKING_STATUSES, DuplicateAdjustmentPolicy
from ..app_providers.contracts import ToolError, ToolFailure, ToolResult, ToolSuccess
from ..models import (
    DomainField,
    DomainModel,
    DomainToolDefinition,
    DomainToolSpec,
    EnumField,
    JsonObject,
    PolicySpec,
    ReferenceField,
    ScalarField,
)
from .domain_store import record_from_row

_SQLITE_INTEGER = Annotated[int, Field(ge=-(2**63), le=2**63 - 1)]
_FIELD_TYPES = {
    "string": str,
    "integer": _SQLITE_INTEGER,
    "number": float,
    "boolean": bool,
}
_ID_FIELD = ScalarField(type="string", required=True)
_DEFAULT_SEARCH_LIMIT = 25
_MAX_SEARCH_LIMIT = 100


def load_domain_tool_definitions(path: Path) -> list[DomainToolDefinition]:
    return parse_domain_tool_definitions(path.read_bytes())


def parse_domain_tool_definitions(source: bytes) -> list[DomainToolDefinition]:
    definitions = []
    for number, line in enumerate(source.splitlines(), start=1):
        try:
            definitions.append(DomainToolDefinition.model_validate_json(line))
        except ValidationError as error:
            raise ValueError(f"domain_tools.jsonl:{number}: {error}") from error
    return definitions


def validate_tool_definitions(
    domain: DomainModel, definitions: list[DomainToolDefinition]
) -> None:
    seen: set[str] = set()
    for definition in definitions:
        name = definition.id
        if name in seen:
            raise ValueError(f"Duplicate tool ID {name!r}")
        seen.add(name)
        entity = domain.entities.get(definition.entity)
        if entity is None:
            raise ValueError(
                f"Tool {name!r} refers to unknown entity {definition.entity!r}"
            )
        if not definition.read_fields:
            raise ValueError(f"Tool {name!r} must select at least one read field")
        if definition.filter_fields and definition.operation != "search":
            raise ValueError(f"Tool {name!r}: only search accepts filter_fields")
        if definition.operation == "update":
            if not definition.write_fields:
                raise ValueError(f"Tool {name!r}: update requires write_fields")
            unauthorized = set(definition.write_fields).difference(
                domain.writable_fields.get(definition.entity, ())
            )
            if unauthorized:
                raise ValueError(
                    f"Tool {name!r} has unauthorized write fields {sorted(unauthorized)}"
                )
        elif definition.operation == "create":
            allowed = domain.creatable_fields.get(definition.entity, ())
            if not definition.write_fields or not set(definition.write_fields) <= set(
                allowed
            ):
                raise ValueError(
                    f"Tool {name!r} needs explicitly approved creation fields"
                )
            if any(
                field.required and key not in definition.write_fields
                for key, field in entity.fields.items()
            ):
                raise ValueError(f"Tool {name!r} omits a required creation field")
        elif definition.write_fields:
            raise ValueError(f"Tool {name!r}: only update accepts write_fields")
        unknown = set(definition.read_fields + definition.filter_fields).difference(
            entity.fields, {"id"}
        )
        if unknown:
            raise ValueError(
                f"Tool {name!r} refers to unknown fields {sorted(unknown)}"
            )
        if (
            domain.write_permissions
            and definition.write_fields
            and not any(
                grant.entity == definition.entity
                and grant.operation == definition.operation
                and set(definition.write_fields) <= set(grant.fields)
                for grant in domain.write_permissions.grants
            )
        ):
            raise ValueError(f"No single role can use all write fields of {name!r}")


def _field_type(field: DomainField) -> object:
    if isinstance(field, EnumField):
        value_type = Literal[*field.values]
    elif isinstance(field, ReferenceField):
        value_type = str
    else:
        value_type = _FIELD_TYPES[field.type]
    return value_type if field.required else value_type | None


def _object_type(name: str, fields: dict[str, object], *, total: bool = True) -> type:
    schema = TypedDict(name, fields, total=total)
    return with_config(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )(schema)


class _InlineArgumentSchema(GenerateJsonSchema):
    """Publish each domain argument's type and allowed fields at its point of use."""

    def typed_dict_field_schema(
        self, schema: core_schema.TypedDictField
    ) -> JsonSchemaValue:
        return self.resolve_ref_schema(super().typed_dict_field_schema(schema))


@dataclass(frozen=True)
class _RegisteredTool:
    spec: DomainToolSpec
    definition: DomainToolDefinition
    arguments: TypeAdapter[JsonObject]
    boolean_fields: frozenset[str]
    paginate_search: bool

    def record(self, row: tuple) -> JsonObject:
        return record_from_row(self.definition.read_fields, row, self.boolean_fields)


def _register(
    domain: DomainModel,
    definition: DomainToolDefinition,
    *,
    paginate_search: bool,
    schema_generator: type[GenerateJsonSchema],
) -> _RegisteredTool:
    fields = {"id": _ID_FIELD, **domain.entities[definition.entity].fields}
    row_type = _object_type(
        "Record", {name: _field_type(fields[name]) for name in definition.read_fields}
    )
    args: dict[str, object] = {"id": str}
    if definition.operation == "search":
        filters = {name: _field_type(fields[name]) for name in definition.filter_fields}
        args = {"filters": _object_type("Filters", filters, total=False)}
        result_fields: dict[str, object] = {"records": list[row_type]}
        description = (
            f"Search {definition.entity} by equality filters. "
            "Pass {} as filters to list all records."
        )
        if paginate_search:
            args["limit"] = NotRequired[
                Annotated[int, Field(ge=1, le=_MAX_SEARCH_LIMIT)]
            ]
            args["after_id"] = NotRequired[str]
            result_fields["next_after_id"] = str | None
            description += (
                f" Return up to {_DEFAULT_SEARCH_LIMIT} records by default."
                " Pass next_after_id as after_id with the same filters for the next page."
            )
        result_type = _object_type("SearchResult", result_fields)
    else:
        result_type = row_type
        description = f"Get a record from {definition.entity} by ID."
        if definition.operation == "create":
            values = {
                name: _field_type(fields[name])
                if fields[name].required
                else NotRequired[_field_type(fields[name])]
                for name in definition.write_fields
            }
            args = {"values": _object_type("Values", values)}
            description = (
                f"Create a new record in {definition.entity} with the supplied values."
            )
        if definition.operation == "update":
            changes = {
                name: _field_type(fields[name]) for name in definition.write_fields
            }
            args["changes"] = _object_type("Changes", changes)
            description = (
                f"Update {', '.join(changes)} on a record in {definition.entity} by ID."
            )

    description += f" Returned fields: {', '.join(definition.read_fields)}."
    for name in dict.fromkeys(
        definition.filter_fields + definition.write_fields + definition.read_fields
    ):
        if isinstance(field := fields[name], ReferenceField):
            description += f" {name} holds a record ID from {field.target}."

    arguments: TypeAdapter[JsonObject] = TypeAdapter(_object_type("Arguments", args))
    spec = DomainToolSpec(
        id=definition.id,
        source="domain",
        entity=definition.entity,
        description=description,
        parameters=arguments.json_schema(schema_generator=schema_generator),
        returns=TypeAdapter(result_type).json_schema(),
    )
    return _RegisteredTool(
        spec,
        definition,
        arguments,
        frozenset(
            name for name in definition.read_fields if fields[name].type == "boolean"
        ),
        paginate_search,
    )


class DomainToolRegistry:
    """Reuse approved tool definitions and schemas across SQLite sessions."""

    def __init__(
        self,
        domain: DomainModel,
        definitions: list[DomainToolDefinition],
        *,
        paginate_search: bool = True,
        inline_inputs: bool = True,
        policies: list[PolicySpec] | None = None,
    ) -> None:
        validate_tool_definitions(domain, definitions)
        self._adjustments = DuplicateAdjustmentPolicy.bind(policies or [], domain)
        permissions = domain.write_permissions
        self.default_role = (
            permissions.default_role
            if permissions
            else ("support" if self._adjustments else None)
        )
        self._grants = (
            {
                (grant.role, grant.entity, grant.operation): grant.model_copy(deep=True)
                for grant in permissions.grants
            }
            if permissions
            else {}
        )
        schema_generator = (
            _InlineArgumentSchema if inline_inputs else GenerateJsonSchema
        )
        self._tools = {
            definition.id: _register(
                domain,
                definition.model_copy(deep=True),
                paginate_search=paginate_search,
                schema_generator=schema_generator,
            )
            for definition in definitions
        }

    def tools(self) -> list[DomainToolSpec]:
        return [tool.spec.model_copy(deep=True) for tool in self._tools.values()]

    def has_role(self, role: str) -> bool:
        return role == self.default_role or any(
            actor == role for actor, _, _ in self._grants
        )

    def available(self, tool_id: str, role: str | None) -> bool:
        if not self._grants:
            return True
        definition = self._tools[tool_id].definition
        if not definition.write_fields:
            return True
        grant = self._grants.get((role, definition.entity, definition.operation))
        return grant is not None and set(definition.write_fields) <= set(grant.fields)

    def _check_write(
        self,
        db: sqlite3.Connection,
        role: str | None,
        definition: DomainToolDefinition,
        arguments: JsonObject,
    ) -> ToolFailure | None:
        entity, operation = definition.entity, definition.operation
        values = arguments["values" if operation == "create" else "changes"]
        assert isinstance(values, dict)

        def denied(reason: str) -> ToolFailure:
            return ToolFailure(
                error=ToolError(code="permission_denied", message=reason)
            )

        if not self.available(definition.id, role):
            return denied(f"Role {role!r} cannot use {definition.id!r}")
        if grant := self._grants.get((role, entity, operation)):
            for field, allowed in grant.allowed_values.items():
                if field in values and values[field] not in allowed:
                    return denied(
                        f"Role {role!r} cannot set {entity}.{field} to this value"
                    )
            for field, transitions in grant.transitions.items():
                if field not in values:
                    continue
                row = db.execute(
                    f'SELECT "{field}" FROM "{entity}" WHERE id = ?', (arguments["id"],)
                ).fetchone()
                if row and values[field] not in transitions.get(row[0], ()):
                    return denied(
                        f"Role {role!r} cannot perform this {entity}.{field} transition"
                    )
        if (
            self._adjustments
            and entity == "adjustment_requests"
            and operation == "create"
        ):
            if values["billing_status"] != "pending":
                return denied(
                    "New adjustments must start pending. Billing controls approval and settlement."
                )
            existing = db.execute(
                "SELECT 1 FROM adjustment_requests WHERE trip_id=? AND charge_type=? "
                "AND billing_status IN (?,?,?) LIMIT 1",
                (values["trip_id"], values["charge_type"], *BLOCKING_STATUSES),
            ).fetchone()
            if existing:
                return ToolFailure(
                    error=ToolError(
                        code="duplicate_adjustment",
                        message="An adjustment already covers this trip and charge type.",
                    )
                )
        return None

    def execute(
        self,
        db: sqlite3.Connection,
        tool_id: str,
        args: JsonObject,
        *,
        role: str | None = None,
    ) -> ToolResult:
        tool = self._tools.get(tool_id)
        if tool is None:
            return ToolFailure(
                error=ToolError(
                    code="unknown_tool", message=f"Unknown tool {tool_id!r}"
                )
            )
        try:
            arguments = tool.arguments.validate_python(args)
        except ValidationError as error:
            return ToolFailure(
                error=ToolError(code="invalid_arguments", message=str(error))
            )

        definition = tool.definition
        if definition.write_fields:
            failure = self._check_write(
                db, role or self.default_role, definition, arguments
            )
            if failure is not None:
                return failure
        table = f'"{definition.entity}"'
        columns = ", ".join(f'"{name}"' for name in definition.read_fields)
        if definition.operation == "search":
            filters = arguments["filters"]
            assert isinstance(filters, dict)
            conditions = [f'"{name}" IS ?' for name in filters]
            values = list(filters.values())
            if tool.paginate_search and "after_id" in arguments:
                conditions.append('"id" > ?')
                values.append(arguments["after_id"])
            where = " WHERE " + " AND ".join(conditions) if conditions else ""
            if not tool.paginate_search:
                rows = db.execute(
                    f'SELECT {columns} FROM {table}{where} ORDER BY "id"', values
                )
                return ToolSuccess(
                    payload={"records": [tool.record(row) for row in rows]}
                )
            limit = arguments.get("limit", _DEFAULT_SEARCH_LIMIT)
            assert isinstance(limit, int)
            rows = db.execute(
                f'SELECT "id", {columns} FROM {table}{where} ORDER BY "id" LIMIT ?',
                [*values, limit + 1],
            ).fetchall()
            page = rows[:limit]
            return ToolSuccess(
                payload={
                    "records": [tool.record(row[1:]) for row in page],
                    "next_after_id": page[-1][0] if len(rows) > limit else None,
                }
            )

        if definition.operation == "create":
            values = arguments["values"]
            with db:
                # Allocate a repeatable ID even when a seed includes a generated-looking ID.
                serial = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] + 1
                while db.execute(
                    f'SELECT 1 FROM {table} WHERE "id" = ?', (f"new-{serial}",)
                ).fetchone():
                    serial += 1
                params = {"id": f"new-{serial}", **values}
                names = ", ".join(f'"{key}"' for key in params)
                placeholders = ", ".join("?" for _ in params)
                try:
                    row = db.execute(
                        f"INSERT INTO {table} ({names}) VALUES ({placeholders}) RETURNING {columns}",
                        list(params.values()),
                    ).fetchone()
                except sqlite3.IntegrityError as error:
                    return ToolFailure(
                        error=ToolError(code="invalid_record", message=str(error))
                    )
            return ToolSuccess(payload=tool.record(row))
        record_id = arguments["id"]
        if definition.operation == "update":
            changes = arguments["changes"]
            assert isinstance(changes, dict)
            assignments = ", ".join(f'"{name}" = ?' for name in changes)
            try:
                with db:
                    row = db.execute(
                        f'UPDATE {table} SET {assignments} WHERE "id" = ? RETURNING {columns}',
                        (*changes.values(), record_id),
                    ).fetchone()
            except sqlite3.IntegrityError as error:
                return ToolFailure(
                    error=ToolError(code="invalid_record", message=str(error))
                )
        else:
            row = db.execute(
                f'SELECT {columns} FROM {table} WHERE "id" = ?', (record_id,)
            ).fetchone()
        if row is None:
            return ToolFailure(
                error=ToolError(
                    code="not_found",
                    message=f"No record in {definition.entity} with that ID",
                )
            )
        return ToolSuccess(payload=tool.record(row))
