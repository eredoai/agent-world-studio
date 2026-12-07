"""Read-only inspection of saved artifacts, including contracts from later stages."""

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import JsonValue


@dataclass(frozen=True)
class Artifact:
    path: Path
    name: str
    section: str
    size: int


def artifact_section(path: Path) -> str:
    """Classify the documented artifact paths without interpreting future schemas."""
    if "seed_data" in path.parts:
        return "Environment data"
    if (
        path.name in {"verifier.json", "reference_solution.json"}
        or "negative_tests" in path.parts
    ):
        return "Verifiers"
    if "evaluations" in path.parts:
        return "Evaluations"
    if path.name in {
        "tasks.json",
        "task.json",
        "scenario.json",
        "families.jsonl",
        "plans.jsonl",
    }:
        return "Tasks"
    return "World artifacts"


def list_artifacts(root: Path) -> list[Artifact]:
    """Inventory regular files contained in the selected workspace."""
    root = root.resolve()
    if not root.is_dir():
        return []
    return [
        Artifact(
            path,
            path.relative_to(root).as_posix(),
            artifact_section(path),
            path.stat().st_size,
        )
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and path.resolve().is_relative_to(root)
        and not any(part.startswith(".") for part in path.relative_to(root).parts)
    ]


def read_json(path: Path) -> JsonValue:
    return json.loads(path.read_bytes())


def read_jsonl_page(
    path: Path,
    *,
    query: str = "",
    page: int = 0,
    page_size: int = 50,
) -> tuple[list[JsonValue], int]:
    """Scan JSONL without retaining the whole dataset. Report corrupt lines explicitly."""
    rows: list[JsonValue] = []
    total = 0
    start = page * page_size
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"{path.name}, line {line_number}: {error.msg}"
                ) from error
            if query.casefold() not in json.dumps(value, ensure_ascii=False).casefold():
                continue
            if start <= total < start + page_size:
                rows.append(value)
            total += 1
    return rows, total


def json_collections(value: JsonValue) -> dict[str, list[JsonValue]]:
    """Expose nested provider collections by their actual JSON paths."""
    if isinstance(value, list):
        return {"$": value}
    collections: dict[str, list[JsonValue]] = {}

    def visit(item: JsonValue, path: str) -> None:
        if isinstance(item, list):
            collections[path] = item
        elif isinstance(item, dict):
            if item and all(isinstance(child, dict) for child in item.values()):
                collections[path] = [
                    {"Record key": name, "Value": child} for name, child in item.items()
                ]
            for name, child in item.items():
                visit(child, f"{path}.{name}")

    visit(value, "$")
    return collections
