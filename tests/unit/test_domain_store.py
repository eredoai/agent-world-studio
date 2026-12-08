import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from agent_world_studio.models import DomainModel
from agent_world_studio.runtime.domain_store import create_domain_store


def test_fixture_tables_enforce_references_and_unique_ids(
    atlas_world_dir: Path,
) -> None:
    domain = DomainModel.model_validate_json(
        (atlas_world_dir / "domain_model.json").read_bytes()
    )

    with closing(create_domain_store(domain)) as db:
        db.execute("INSERT INTO customers (id, name) VALUES (?, ?)", ("C17", "Sam Lee"))
        insert_order = "INSERT INTO orders (id, customer_id, status) VALUES (?, ?, ?)"
        db.execute(insert_order, ("O81", "C17", "paid"))

        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute(insert_order, ("O82", "missing", "paid"))
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            db.execute(insert_order, ("O81", "C17", "paid"))
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
            db.execute(insert_order, ("O82", None, "paid"))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            db.execute(insert_order, ("O82", "C17", "unlisted"))

        assert db.execute(
            "SELECT id, customer_id, status, note FROM orders"
        ).fetchall() == [("O81", "C17", "paid", None)]


def test_sqlite_types_and_enum_text_are_preserved() -> None:
    enum_value = "supplier's choice\0✓"
    domain = DomainModel.model_validate(
        {
            "entities": {
                "group": {
                    "fields": {
                        "select": {
                            "type": "enum",
                            "required": False,
                            "values": [enum_value],
                        },
                        "active": {"type": "boolean", "required": True},
                        "amount": {"type": "number", "required": True},
                        "quantity": {"type": "integer", "required": True},
                    }
                }
            }
        }
    )

    with closing(create_domain_store(domain)) as db:
        insert = 'INSERT INTO "group" (id, "select", active, amount, quantity) VALUES (?, ?, ?, ?, ?)'
        db.execute(insert, ("A", enum_value, True, 2.5, 3))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            db.execute(insert, ("B", None, 2, 2.5, 3))
        with pytest.raises(sqlite3.IntegrityError, match="INTEGER"):
            db.execute(insert, ("B", None, False, 2.5, 3.5))
        assert db.execute(
            'SELECT "select", active, amount, quantity FROM "group"'
        ).fetchall() == [(enum_value, 1, 2.5, 3)]


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("string", 42),
        ("integer", "007"),
        ("integer", True),
        ("boolean", "1"),
        ("boolean", 1),
        ("number", float("inf")),
        ("number", 2**53 + 1),
        ("integer", 2**63),
    ],
)
def test_rejects_lossy_or_coercive_seed_values(kind, value):
    domain = DomainModel.model_validate(
        {"entities": {"items": {"fields": {"value": {"type": kind, "required": True}}}}}
    )
    with pytest.raises(ValueError, match="value"):
        create_domain_store(domain, {"items": [{"id": "a", "value": value}]})


def test_identifier_and_required_text_have_distinct_contracts(atlas_world_dir):
    domain = DomainModel.model_validate_json(
        (atlas_world_dir / "domain_model.json").read_bytes()
    )
    for invalid in ("", "  "):
        with pytest.raises(ValueError, match="nonblank string id"):
            create_domain_store(domain, {"customers": [{"id": invalid, "name": ""}]})
    with closing(
        create_domain_store(domain, {"customers": [{"id": "A", "name": ""}]})
    ) as db:
        assert db.execute("SELECT name FROM customers").fetchone() == ("",)
