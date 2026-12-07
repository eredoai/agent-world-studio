"""Read-only author workspace launched through `agws dashboard`."""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from html import escape
from urllib.parse import urlencode

import streamlit as st

from agent_world_studio.dashboard import inspectors, panels, stages, theme
from agent_world_studio.dashboard.artifacts import list_artifacts
from agent_world_studio.dashboard.loaders import Fleet, WorldView, load_fleet
from agent_world_studio.dashboard.summary import (
    display_name,
    elapsed,
    format_duration,
    run_label,
    run_progress,
)

PAGES = {
    "Worlds": ":material/public:",
    "Tasks": ":material/task_alt:",
    "Environment data": ":material/database:",
    "Verifiers": ":material/rule:",
    "Evaluations": ":material/query_stats:",
    "Activity": ":material/monitor_heart:",
    "Compare": ":material/compare_arrows:",
    "Artifacts": ":material/folder_open:",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    root = parser.parse_args(sys.argv[1:]).root.resolve()
    st.set_page_config(
        page_title="Agent World Studio", page_icon=":material/public:", layout="wide"
    )
    theme.inject_css()
    st.logo(theme.WORDMARK, size="large", icon_image=":material/public:")

    with st.sidebar:
        st.caption("Worlds & evaluation workspace")
        page = st.radio(
            "Workspace",
            list(PAGES),
            format_func=lambda name: f"{PAGES[name]} {name}",
            label_visibility="collapsed",
            key="workspace_page",
            on_change=_workspace_changed,
        )
        st.divider()
        with st.expander("Refresh settings"):
            live = st.toggle("Live updates", value=True)
            seconds = st.selectbox(
                "Refresh interval", [5, 10, 30], format_func=lambda value: f"{value}s"
            )
        st.button("Refresh", icon=":material/refresh:", width="stretch")
        with st.expander("Workspace directory"):
            st.code(str(root), language=None, wrap_lines=True)
            st.caption(
                "Use --root outputs to inspect worlds, task plans, scenarios, and evaluations together."
            )
        st.caption("Author inspection · Read-only")

    render = st.fragment(_render, run_every=seconds if live else None)
    render(root, page)


def _render(root: Path, page: str) -> None:
    if not root.is_dir():
        st.title(page)
        st.info(f"Workspace directory does not exist yet. {root}")
        return
    now = datetime.now(UTC)
    if page == "Worlds":
        selected = st.query_params.get("world")
        fleet = load_fleet(
            root, selected=(root / selected).resolve() if selected is not None else None
        )
        _worlds_page(fleet, root)
    elif page in {"Tasks", "Environment data", "Verifiers"}:
        stages.stage_page(page, root)
    elif page == "Evaluations":
        inspectors.evaluations_page(list_artifacts(root), root)
    elif page == "Activity":
        st.title("Activity")
        st.caption("Generation progress, timing, and failures")
        stage = st.radio(
            "Generation stage", ["Worlds", "Task plans", "Scenarios"], horizontal=True
        )
        if stage == "Worlds":
            panels.runs_page(load_fleet(root), root, now)
        else:
            stages.runs_page(
                root, "task_plans" if stage == "Task plans" else "evaluation_bundle"
            )
    elif page == "Compare":
        panels.compare_page(load_fleet(root), root)
    else:
        st.title("Artifacts")
        st.caption(
            "Every saved file in this workspace, including manifests, schemas, seeds, and diagnostics"
        )
        inspectors.artifact_browser(list_artifacts(root), root, key="workspace")
    st.caption(f"Updated {now.astimezone():%H:%M:%S} · {root.name}")


def _workspace_changed() -> None:
    st.query_params.pop("world", None)


def _worlds_page(fleet: Fleet, root: Path) -> None:
    by_path = {world.path: world for world in fleet.worlds}
    paths = sorted(set(by_path) | fleet.unreadable.keys())
    selected = st.query_params.get("world")
    filters = {
        "q": st.query_params.get("q", ""),
        "validation": st.query_params.get("validation", "All"),
    }
    if selected is not None:
        path = (root / selected).resolve()
        _world_detail(path, by_path.get(path), fleet, root, filters)
        return

    st.title("Worlds")
    st.caption("Browse your worlds and open one to explore its full environment")
    search, validation = st.columns([3, 1])
    query = search.text_input(
        "Find a world", value=filters["q"], placeholder="Search world name or directory"
    )
    statuses = ["All", "passed", "unverified", "failed", "skipped", "Needs inspection"]
    initial = filters["validation"] if filters["validation"] in statuses else "All"
    status = validation.selectbox("Validation", statuses, index=statuses.index(initial))
    filters = {"q": query, "validation": status}
    shown = []
    for path in paths:
        world = by_path.get(path)
        state = world.validation_status if world else "Needs inspection"
        name = display_name(world) if world else path.name
        if (
            query.casefold() in f"{name} {path.relative_to(root)}".casefold()
            and status in ("All", state)
        ):
            shown.append(path)
    st.caption(f"{len(shown)} of {len(paths)} worlds")
    if not shown:
        st.info("No worlds match these filters.")
        return
    for path in shown:
        world = by_path.get(path)
        metadata = []
        states = []
        if world:
            label = run_label(world)
            if world.run:
                states.append((f"Generation {label}", theme.STATE_COLOR[label]))
            if world.manifest:
                state = world.manifest.status
                tone = theme.STATUS_TONES[state]
                states.append((f"Runtime {state}", tone))
                metadata.append(f"Revision {world.manifest.world_revision[:12]}")
                if world.changed_artifacts:
                    states.append(
                        (f"{len(world.changed_artifacts)} integrity issues", "red")
                    )
            if world.services:
                metadata.append(
                    "Apps · "
                    + ", ".join(service.app for service in world.services.services)
                )
            if world.domain:
                metadata.append(f"{len(world.domain.entities)} entities")
            if world.tools:
                metadata.append(f"{len(world.tools.tools)} tools")
        else:
            states.append(("Needs inspection", "amber"))
            metadata.append(fleet.unreadable[path])
        relative = path.relative_to(root).as_posix()
        href = "?" + urlencode({"world": relative, **filters})
        progress = None
        if world and world.run and world.run.state != "succeeded":
            run = world.run
            duration = format_duration(elapsed(run, datetime.now(UTC)))
            progress = (
                run_progress(run),
                f"{run.stage.replace('_', ' ')} · {duration}",
                theme.STATE_COLOR[run.state],
            )
        theme.world_card(
            display_name(world) if world else path.name,
            relative,
            href,
            metadata,
            states,
            progress,
        )


def _world_detail(
    path: Path,
    world: WorldView | None,
    fleet: Fleet,
    root: Path,
    filters: dict[str, str],
) -> None:
    back = "?" + urlencode(filters)
    st.markdown(
        f'<a class="back-link" href="{escape(back, quote=True)}" target="_self">← Back to worlds</a>',
        unsafe_allow_html=True,
    )
    if world is None and path not in fleet.unreadable:
        st.title("World unavailable")
        st.info("This world is no longer in the workspace.")
        return
    st.title(display_name(world) if world else path.name)
    st.caption(path.relative_to(root).as_posix())
    if world is None:
        st.error(fleet.unreadable[path])
        st.write("The saved files remain available for inspection.")
        inspectors.artifact_browser(list_artifacts(path), path, key="unreadable")
        return
    if world.run:
        if world.run.state == "succeeded":
            with st.expander("Generation completed"):
                panels.generation_progress(world, datetime.now(UTC))
        else:
            panels.generation_progress(world, datetime.now(UTC))
    view = st.segmented_control(
        "World view",
        [
            "Overview",
            "Company",
            "Applications",
            "Schema",
            "Tools",
            "Validation",
            "Files",
        ],
        default="Overview",
        key=f"world_view_{path}",
        label_visibility="collapsed",
    )
    match view:
        case "Company":
            panels.company_page(world)
        case "Applications":
            panels.services_page(world)
        case "Schema":
            panels.domain_page(world)
        case "Tools":
            inspectors.tools_page(world)
        case "Validation":
            panels.checks_page(world)
        case "Files":
            inspectors.artifact_browser(list_artifacts(path), path, key="world_files")
        case _:
            panels.overview_page(world)


main()
