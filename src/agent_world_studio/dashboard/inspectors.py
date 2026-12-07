"""Artifact and tool inspectors for the author workspace."""

import json
from pathlib import Path

import streamlit as st
from pydantic import JsonValue

from ..models import DomainToolSpec, ProviderToolSpec
from . import theme
from .artifacts import Artifact, json_collections, read_json, read_jsonl_page
from .loaders import WorldView

_PREVIEW_BYTES = 8 * 1024 * 1024
_PAGE_SIZE = 50


def tools_page(world: WorldView) -> None:
    catalog = world.tools
    if catalog is None:
        st.info(
            "The approved catalog is saved in tools.json at the runtime checkpoint."
        )
        return
    search, source_filter = st.columns([3, 1])
    query = search.text_input(
        "Search tools", placeholder="Tool name, description, entity, or service"
    )
    source = source_filter.selectbox(
        "Source", ["All sources", "Business", "Applications"]
    )
    tools = [
        tool
        for tool in catalog.tools
        if (
            source == "All sources"
            or (source == "Business") == (tool.source == "domain")
        )
        and query.casefold() in tool.model_dump_json().casefold()
    ]
    owners = sorted(
        {
            tool.entity if isinstance(tool, DomainToolSpec) else tool.service_id
            for tool in tools
        }
    )
    owner = st.selectbox("Entity or service", ["All entities and services", *owners])
    tools = [
        tool
        for tool in tools
        if owner == "All entities and services"
        or owner
        == (tool.entity if isinstance(tool, DomainToolSpec) else tool.service_id)
    ]
    st.caption(f"{len(tools)} of {len(catalog.tools)} approved tools")
    if not tools:
        st.info("No tools match these filters.")
        return
    st.dataframe(
        theme.styled_rows(
            [
                {
                    "Tool": tool.id,
                    "Source": "Business" if tool.source == "domain" else "Application",
                    "Entity / service": tool.entity
                    if isinstance(tool, DomainToolSpec)
                    else tool.service_id,
                    "Description": tool.description,
                }
                for tool in tools
            ],
            ["Source"],
        ),
        hide_index=True,
        width="stretch",
    )
    by_id = {tool.id: tool for tool in tools}
    tool = by_id[st.selectbox("Inspect tool", list(by_id))]
    theme.pill(
        "Business tool" if tool.source == "domain" else "Application tool",
        "blue" if tool.source == "domain" else "violet",
    )
    st.write(tool.description)
    if isinstance(tool, ProviderToolSpec):
        st.caption(f"Service {tool.service_id} · Native operation {tool.native_name}")
    elif world.domain is not None:
        fields = world.domain.writable_fields.get(tool.entity, [])
        st.caption(
            f"Entity {tool.entity} · Approved text edits {', '.join(fields) or 'none'}"
        )
    arguments, results = st.columns(2)
    with arguments:
        st.markdown("#### Arguments")
        st.json(tool.parameters, expanded=2)
    with results:
        st.markdown("#### Result schema")
        if tool.returns is None:
            st.caption("The provider supplied no result schema for this tool.")
        else:
            st.json(tool.returns, expanded=2)


def evaluations_page(artifacts: list[Artifact], root: Path) -> None:
    st.title("Evaluations")
    st.caption("Saved evaluation scores and traces")
    files = [artifact for artifact in artifacts if artifact.section == "Evaluations"]
    if not files:
        st.info(f"No saved evaluation artifacts under {root}.")
        return
    artifact_browser(files, root, key="Evaluations")


def artifact_browser(artifacts: list[Artifact], root: Path, *, key: str) -> None:
    query = st.text_input(
        "Find an artifact",
        placeholder="Filter by path or filename",
        key=f"{key}_search",
    )
    files = [
        artifact
        for artifact in artifacts
        if query.casefold() in artifact.name.casefold()
    ]
    if not files:
        st.info("No files match this filter.")
        return
    st.dataframe(
        theme.styled_rows(
            [
                {
                    "Path": artifact.name,
                    "Section": artifact.section,
                    "Size · bytes": artifact.size,
                }
                for artifact in files
            ],
            ["Section"],
        ),
        hide_index=True,
        width="stretch",
        height=min(280, 36 + len(files) * 35),
    )
    by_name = {artifact.name: artifact for artifact in files}
    artifact = by_name[st.selectbox("Open artifact", list(by_name), key=f"{key}_file")]
    st.caption(f"{len(files)} files · {artifact.size:,} bytes · {artifact.name}")
    _provenance(artifact.path, root)
    if artifact.section == "Verifiers":
        st.caption("Evaluator-only artifact · Author inspection")
    try:
        _file_preview(artifact, key=key)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        st.error(f"Cannot preview {artifact.name}. {error}")
        if artifact.size <= _PREVIEW_BYTES:
            try:
                text = artifact.path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                st.caption("The file cannot be decoded as UTF-8 text.")
            else:
                with st.expander("Raw text", expanded=True):
                    st.code(text, language=None, height=400)


def _provenance(path: Path, root: Path) -> None:
    manifests: list[Path] = []
    for parent in path.parents:
        if not parent.is_relative_to(root):
            break
        manifest = parent / "manifest.json"
        if manifest.is_file() and manifest.resolve().is_relative_to(root):
            manifests.append(manifest)
    if not manifests:
        return
    details = st.expander("Source manifests and revisions", on_change="rerun")
    if details.open:
        for manifest in manifests:
            try:
                details.caption(manifest.relative_to(root).as_posix())
                details.json(read_json(manifest), expanded=2)
            except (OSError, UnicodeDecodeError, ValueError) as error:
                details.warning(f"Cannot read provenance from {manifest.name}. {error}")


def _file_preview(artifact: Artifact, *, key: str) -> None:
    path = artifact.path
    st.download_button(
        "Download file",
        path.read_bytes,
        file_name=path.name,
        key=f"{key}_{artifact.name}_download",
        on_click="ignore",
    )
    if artifact.size > _PREVIEW_BYTES and path.suffix != ".jsonl":
        st.info(
            "This file exceeds the 8 MiB interactive preview limit. Download the complete file to inspect it."
        )
        return
    if path.suffix == ".jsonl":
        query = st.text_input("Search records", key=f"{key}_{artifact.name}_records")
        # A new query starts a new page to avoid hiding matches on a previous page number.
        page = st.number_input(
            "Page", min_value=1, step=1, key=f"{key}_{artifact.name}_{query}_page"
        )
        rows, total = read_jsonl_page(path, query=query, page=int(page) - 1)
        st.caption(f"{total:,} matching records · {_PAGE_SIZE} per page")
        _records(rows, key=f"{key}_rows")
        return
    if path.suffix == ".json":
        value = read_json(path)
        table, raw = st.tabs(["Explore", "JSON"])
        with table:
            collections = json_collections(value)
            if collections:
                name = st.selectbox(
                    "Collection",
                    list(collections),
                    key=f"{key}_{artifact.name}_collection",
                )
                _collection(collections[name], key=f"{key}_{artifact.name}_{name}")
            else:
                st.json(value, expanded=2)
        with raw:
            st.json(value, expanded=2)
        return
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        st.info(
            "Binary artifact. Use Download file to inspect it with its native application."
        )
        return
    st.code(text, language=None, height=440)


def _collection(rows: list[JsonValue], *, key: str) -> None:
    query = st.text_input("Search records", key=f"{key}_records")
    filtered = [
        row
        for row in rows
        if query.casefold() in json.dumps(row, ensure_ascii=False).casefold()
    ]
    pages = max(1, (len(filtered) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = int(
        st.number_input(
            "Page", min_value=1, max_value=pages, step=1, key=f"{key}_{query}_page"
        )
    )
    st.caption(f"{len(filtered):,} matching records · Page {page} of {pages}")
    start = (page - 1) * _PAGE_SIZE
    _records(filtered[start : start + _PAGE_SIZE], key=key)


def _records(rows: list[JsonValue], *, key: str) -> None:
    if not rows:
        st.info("No records on this page.")
        return
    if all(isinstance(row, dict) for row in rows):
        # Normalize only the table projection. The record inspector preserves native JSON types.
        table = []
        for row in rows:
            table.append(
                {
                    name: json.dumps(value, ensure_ascii=False)
                    if isinstance(value, (dict, list))
                    else str(value)
                    for name, value in row.items()
                }
            )
        status_columns = [
            name
            for name in table[0]
            if name.casefold() in {"status", "state", "result", "source"}
        ]
        st.dataframe(
            theme.styled_rows(table, status_columns), hide_index=True, width="stretch"
        )
    labels = [
        str(row.get("id", index + 1)) if isinstance(row, dict) else str(index + 1)
        for index, row in enumerate(rows)
    ]
    index = st.selectbox(
        "Inspect record",
        range(len(rows)),
        key=f"{key}_record",
        format_func=labels.__getitem__,
    )
    st.json(json.dumps(rows[index], ensure_ascii=False), expanded=3)
