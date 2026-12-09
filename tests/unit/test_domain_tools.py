from contextlib import closing
from pathlib import Path

import pytest

from agent_world_studio.app_providers.contracts import ToolFailure, ToolSuccess
from agent_world_studio.models import DomainModel, DomainToolDefinition
from agent_world_studio.runtime.domain_store import create_domain_store
from agent_world_studio.runtime.domain_tools import (
    DomainToolRegistry,
    load_domain_tool_definitions,
)


@pytest.fixture
def atlas_domain(atlas_world_dir: Path) -> DomainModel:
    return DomainModel.model_validate_json(
        (atlas_world_dir / "domain_model.json").read_bytes()
    )


def test_registered_tools_read_search_and_update_an_order(
    atlas_world_dir: Path,
    atlas_domain: DomainModel,
) -> None:
    definitions = load_domain_tool_definitions(atlas_world_dir / "domain_tools.jsonl")
    definitions.append(
        DomainToolDefinition(
            id="orders.search",
            operation="search",
            entity="orders",
            read_fields=["id", "note"],
            filter_fields=["customer_id", "note"],
        )
    )
    tools = DomainToolRegistry(atlas_domain, definitions)
    specs = {spec.id: spec for spec in tools.tools()}
    assert specs["orders.get"].returns["properties"]["status"]["enum"] == [
        "paid",
        "shipped",
    ]
    changes = specs["orders.update_note"].parameters["properties"]["changes"]
    assert changes["type"] == "object" and changes["required"] == ["note"]
    filters = specs["orders.search"].parameters["properties"]["filters"]
    assert filters["type"] == "object"
    assert filters["properties"]["customer_id"]["type"] == "string"
    assert set(specs["orders.search"].returns["$defs"]["Record"]["properties"]) == {
        "id",
        "note",
    }

    with closing(create_domain_store(atlas_domain)) as db:
        with db:
            db.execute(
                "INSERT INTO customers (id, name) VALUES (?, ?)", ("C17", "Sam Lee")
            )
            db.execute(
                "INSERT INTO orders (id, customer_id, status) VALUES (?, ?, ?)",
                ("O81", "C17", "paid"),
            )
        assert tools.execute(db, "orders.get", {"id": "O81"}) == ToolSuccess(
            payload={"id": "O81", "status": "paid"}
        )
        assert tools.execute(
            db, "orders.search", {"filters": {"customer_id": "C17", "note": None}}
        ) == (
            ToolSuccess(
                payload={
                    "records": [{"id": "O81", "note": None}],
                    "next_after_id": None,
                }
            )
        )
        for tool, args in (
            ("orders.get", {"id": 81}),
            ("orders.search", {"filters": '{"customer_id":"C17"}'}),
            ("orders.search", {"filters": {"status": "paid"}}),
            (
                "orders.update_note",
                {"id": "O81", "changes": {"note": "rewrite", "status": "shipped"}},
            ),
        ):
            result = tools.execute(db, tool, args)
            assert (
                isinstance(result, ToolFailure)
                and result.error.code == "invalid_arguments"
            )
        assert db.execute("SELECT status, note FROM orders").fetchone() == (
            "paid",
            None,
        )
        assert tools.execute(
            db, "orders.update_note", {"id": "O81", "changes": {"note": "Checked"}}
        ) == (ToolSuccess(payload={"id": "O81", "note": "Checked"}))
        assert db.execute("SELECT status, note FROM orders").fetchone() == (
            "paid",
            "Checked",
        )
        missing = tools.execute(db, "orders.get", {"id": "O99"})
        assert isinstance(missing, ToolFailure) and missing.error.code == "not_found"


def test_search_paginates_in_id_order_with_an_unprojected_cursor(
    atlas_domain: DomainModel,
) -> None:
    definition = DomainToolDefinition(
        id="orders.search",
        operation="search",
        entity="orders",
        read_fields=["note"],
        filter_fields=["customer_id"],
    )
    tools = DomainToolRegistry(atlas_domain, [definition])
    seed = {
        "customers": [{"id": "C1", "name": "Sam Lee"}, {"id": "C2", "name": "Jo Lee"}],
        "orders": [
            {
                "id": f"O{number:02}",
                "customer_id": "C1",
                "status": "paid",
                "note": f"Note {number}",
            }
            for number in reversed(range(28))
        ]
        + [{"id": "O25x", "customer_id": "C2", "status": "paid", "note": "Other"}],
    }
    with closing(create_domain_store(atlas_domain, seed)) as db:
        filters = {"customer_id": "C1"}
        assert tools.execute(db, definition.id, {"filters": filters}) == ToolSuccess(
            payload={
                "records": [{"note": f"Note {number}"} for number in range(25)],
                "next_after_id": "O24",
            }
        )
        assert tools.execute(
            db, definition.id, {"filters": filters, "limit": 2, "after_id": "O24"}
        ) == (
            ToolSuccess(
                payload={
                    "records": [{"note": "Note 25"}, {"note": "Note 26"}],
                    "next_after_id": "O26",
                }
            )
        )
        assert tools.execute(
            db, definition.id, {"filters": filters, "after_id": "O26"}
        ) == ToolSuccess(
            payload={"records": [{"note": "Note 27"}], "next_after_id": None}
        )
        rejected = tools.execute(db, definition.id, {"filters": {}, "limit": 101})
        assert (
            isinstance(rejected, ToolFailure)
            and rejected.error.code == "invalid_arguments"
        )

        legacy = DomainToolRegistry(atlas_domain, [definition], paginate_search=False)
        assert legacy.execute(db, definition.id, {"filters": filters}) == ToolSuccess(
            payload={
                "records": [{"note": f"Note {number}"} for number in range(28)],
            }
        )


@pytest.mark.parametrize(
    ("operation", "fields", "error"),
    [
        ("update", {"write_fields": ["status"]}, "unauthorized write fields"),
        ("get", {"read_fields": ["missing"]}, "unknown fields"),
        ("search", {"write_fields": ["note"]}, "only update accepts write_fields"),
    ],
)
def test_registry_rejects_invalid_field_permissions(
    atlas_domain: DomainModel, operation: str, fields: dict[str, list[str]], error: str
) -> None:
    definition = DomainToolDefinition.model_validate(
        {
            "id": "orders.invalid",
            "entity": "orders",
            "operation": operation,
            "read_fields": ["id"],
            **fields,
        }
    )
    with pytest.raises(ValueError, match=error):
        DomainToolRegistry(atlas_domain, [definition])


def test_jsonl_loader_rejects_an_unknown_operation(tmp_path: Path) -> None:
    path = tmp_path / "domain_tools.jsonl"
    path.write_text(
        '{"id":"orders.destroy","entity":"orders","operation":"delete","read_fields":["id"]}\n',
        encoding="utf-8",
    )
    with pytest.raises(
        ValueError, match=r"domain_tools\.jsonl:1:.*DomainToolDefinition"
    ):
        load_domain_tool_definitions(path)
