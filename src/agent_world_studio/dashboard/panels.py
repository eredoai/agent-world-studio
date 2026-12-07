"""Page renderers for the dashboard. Each takes already-loaded bundles and only draws."""

from datetime import UTC, datetime
from pathlib import Path

import streamlit as st

from ..models import EnumField, ReferenceField
from . import theme
from .loaders import Fleet, WorldView
from .summary import (
    artifact_rows,
    category_colors,
    company_graph_dot,
    display_name,
    domain_graph_dot,
    elapsed,
    fleet_counts,
    format_duration,
    run_label,
    run_progress,
    services_graph_dot,
    stage_steps,
)

_RUN_FILTERS = ("All", "Running", "Succeeded", "Failed", "No status")
_NEVER = datetime.min.replace(tzinfo=UTC)


def runs_page(fleet: Fleet, root: Path, now: datetime) -> None:
    counts = fleet_counts(fleet.worlds)
    theme.stat_row(
        [
            ("Running", counts.running, "blue"),
            ("Succeeded", counts.succeeded, "green"),
            ("Failed", counts.failed, "red"),
            ("Need inspection", len(fleet.unreadable), "amber"),
        ]
    )
    choice = st.segmented_control("Show", _RUN_FILTERS, default="All", key="run_filter")
    shown = [
        world
        for world in fleet.worlds
        if choice in (None, "All") or run_label(world) == choice.lower()
    ]
    shown.sort(
        key=lambda world: world.run.updated_at if world.run else _NEVER, reverse=True
    )
    if shown:
        st.dataframe(
            theme.styled_rows(
                [
                    {
                        "World": display_name(world),
                        "Generation": run_label(world),
                        "Stage": world.run.stage if world.run else "No saved run",
                        "Duration": format_duration(elapsed(world.run, now))
                        if world.run
                        else "",
                        "Updated": world.run.updated_at.isoformat()
                        if world.run
                        else "",
                        "Directory": str(world.path.relative_to(root)),
                    }
                    for world in shown
                ],
                ["Generation"],
            ),
            hide_index=True,
            width="stretch",
        )
        by_path = {str(world.path.relative_to(root)): world for world in shown}
        world = by_path[st.selectbox("Inspect generation", list(by_path))]
        generation_progress(world, now)
    else:
        st.info("No generations match this filter.")
    if fleet.unreadable:
        with st.expander(f"{len(fleet.unreadable)} worlds need inspection"):
            for path, error in fleet.unreadable.items():
                st.write(str(path.relative_to(root)))
                st.error(error)
            st.caption("Select these worlds in Worlds to browse their saved files.")


def overview_page(world: WorldView) -> None:
    _status_badges(world)
    theme.kpi_row(
        [
            ("Applications", len(world.services.services) if world.services else 0),
            ("Entities", len(world.domain.entities) if world.domain else 0),
            ("Approved tools", len(world.tools.tools) if world.tools else 0),
            ("Policies", len(world.company.policies) if world.company else 0),
        ]
    )
    manifest = world.manifest
    if manifest is None:
        st.info(
            "The world manifest has not been written yet. Follow generation in Activity."
        )
        return
    identity, lifecycle = st.columns([1, 1])
    with identity:
        st.markdown("#### World contract")
        reviewed = manifest.reviewed_permissions_revision == manifest.world_revision
        st.dataframe(
            theme.styled_rows(
                [
                    {"Property": "World ID", "Value": manifest.world_id},
                    {"Property": "Saved runtime validation", "Value": manifest.status},
                    {
                        "Property": "Permission review",
                        "Value": "Reviewed for this revision"
                        if reviewed
                        else "Pending",
                    },
                    {
                        "Property": "Artifact integrity",
                        "Value": f"{len(world.changed_artifacts)} issues"
                        if world.changed_artifacts
                        else "Hashes match",
                    },
                    {"Property": "Format", "Value": str(manifest.format_version)},
                    {"Property": "Runtime", "Value": manifest.runtime_version},
                ],
                ["Value"],
            ),
            hide_index=True,
            width="stretch",
        )
        st.caption("World revision")
        st.code(manifest.world_revision, language=None, wrap_lines=True)
    with lifecycle:
        st.markdown("#### From world to evaluation")
        st.dataframe(
            [
                {
                    "Stage": "World",
                    "Contains": "Company, apps, schema, approved tools",
                    "Inspect in": "Worlds",
                },
                {
                    "Stage": "Task plans",
                    "Contains": "Families, instructions, policies, required tools",
                    "Inspect in": "Tasks",
                },
                {
                    "Stage": "Scenarios",
                    "Contains": "Concrete business rows and app seeds",
                    "Inspect in": "Environment data",
                },
                {
                    "Stage": "Verification",
                    "Contains": "Private assertions and replay evidence",
                    "Inspect in": "Verifiers",
                },
                {
                    "Stage": "Evaluation",
                    "Contains": "Scores, traces, model and harness config",
                    "Inspect in": "Evaluations",
                },
            ],
            hide_index=True,
            width="stretch",
        )
        st.caption(
            "Downstream artifacts reference immutable world revisions and have separate output directories."
        )
    with st.expander("Generation provenance"):
        st.json(
            {
                "generator": manifest.generator_version,
                "providers": manifest.provider_versions,
                "models": manifest.model_versions,
                "prompts": manifest.prompt_versions,
                "generation": manifest.generation.model_dump(mode="json"),
                "input_hashes": manifest.input_hashes,
            },
            expanded=2,
        )


def company_page(world: WorldView) -> None:
    company = world.company
    if company is None:
        st.info("company.json is not written yet.", icon=":material/hourglass_top:")
        return
    scale = company.scale.model_dump(exclude_none=True) if company.scale else {}
    if scale:
        st.markdown("#### Scenario sizing guidance")
        theme.kpi_row(
            [(name.replace("_", " "), value) for name, value in scale.items()]
        )

    with st.expander("Organization map"):
        st.graphviz_chart(company_graph_dot(company))

    st.markdown("#### Departments")
    columns = st.columns(3)
    for index, department in enumerate(company.departments):
        with columns[index % 3], st.container(border=True):
            st.markdown(f"**{department.name}**")
            st.caption(department.id)
            with st.container(horizontal=True):
                for role in department.roles:
                    st.badge(role, color="violet")
            for responsibility in department.responsibilities:
                st.markdown(f"- {responsibility}")

    st.markdown("#### Business processes")
    for process in company.business_processes:
        with st.expander(process.id.replace("_", " ").title()):
            st.write(process.description)
            with st.container(horizontal=True):
                for department in process.departments:
                    st.badge(department, color="blue", icon=":material/groups:")

    st.markdown("#### Policies")
    if not company.policies:
        st.caption("No policies are saved for this company.")
    for policy in company.policies:
        st.info(f"**{policy.id}**: {policy.text}", icon=":material/gavel:")


def services_page(world: WorldView) -> None:
    services = world.services
    if services is None:
        st.info("services.json is not written yet.", icon=":material/hourglass_top:")
        return
    colors = category_colors(service.category for service in services.services)

    with st.expander("Application map"):
        st.graphviz_chart(services_graph_dot(services))
    with st.container(horizontal=True):
        for category, (badge_color, _) in colors.items():
            st.badge(category, color=badge_color)

    st.markdown("#### Services")
    columns = st.columns(2)
    for index, service in enumerate(services.services):
        with columns[index % 2], st.container(border=True):
            st.markdown(f"**{service.id}**")
            with st.container(horizontal=True):
                st.badge(service.category, color=colors[service.category][0])
                st.badge(
                    f"{service.provider} / {service.app}",
                    icon=":material/apps:",
                    color="gray",
                )
            st.write(service.purpose)
            if service.seed_schema is not None:
                with st.expander(f"{service.app} seed contract"):
                    st.json(service.seed_schema, expanded=2)

    st.markdown("#### Relationships")
    if not services.relationships:
        st.caption("No relationships were planned.")
    for relationship in services.relationships:
        st.markdown(
            f"`{relationship.source}` :gray[→] `{relationship.target}`  \n"
            f":gray[{relationship.description}]"
        )
    if services.provider_seed_schema is not None:
        with st.expander("Provider seed schema"):
            st.json(services.provider_seed_schema, expanded=1)


def domain_page(world: WorldView) -> None:
    domain = world.domain
    if domain is None:
        st.info(
            "domain_model.json is not written yet.", icon=":material/hourglass_top:"
        )
        return
    entities = domain.entities
    references = sum(
        isinstance(field, ReferenceField)
        for entity in entities.values()
        for field in entity.fields.values()
    )
    theme.kpi_row(
        [
            ("Entities", len(entities)),
            ("Fields", sum(len(entity.fields) for entity in entities.values())),
            ("References", references),
        ]
    )
    with st.expander("Relationship map"):
        st.graphviz_chart(domain_graph_dot(domain))

    st.markdown("#### Entities")
    columns = st.columns(2)
    for index, (name, entity) in enumerate(entities.items()):
        with columns[index % 2], st.container(border=True):
            st.markdown(f"**{name}**")
            st.dataframe(
                [
                    {
                        "field": field_name,
                        "type": field.type,
                        "required": "yes" if field.required else "",
                        "writable": "yes"
                        if field_name in domain.writable_fields.get(name, [])
                        else "",
                        "details": _field_details(field),
                    }
                    for field_name, field in entity.fields.items()
                ],
                hide_index=True,
            )


def checks_page(world: WorldView) -> None:
    st.markdown("#### Validation report")
    validation = world.validation
    if validation is None:
        st.info(
            "validation_report.json is not written yet.",
            icon=":material/hourglass_top:",
        )
    else:
        st.badge(
            validation.status.title(),
            icon=theme.VALIDATION_ICON[validation.status],
            color=theme.VALIDATION_COLOR[validation.status],
        )
        if validation.status == "unverified":
            st.caption(
                "This checkpoint has no passed runtime validation. Its recorded checks are listed below."
            )
        for item in validation.evidence:
            st.markdown(f":green[✔] {item}")
        for item in validation.warnings:
            st.markdown(f":orange[▲] {item}")
        for item in validation.errors:
            st.markdown(f":red[✖] {item}")

    st.markdown("#### Bundle contents")
    st.dataframe(
        theme.styled_rows(
            [{"File": row.name, "State": row.state} for row in artifact_rows(world)],
            ["State"],
        ),
        hide_index=True,
        width="stretch",
    )
    if world.manifest is None:
        st.caption("Save manifest.json to enable hash verification.")
    elif world.changed_artifacts:
        changed = ", ".join(world.changed_artifacts)
        st.error(f"Missing or changed since the manifest was written: {changed}")
    else:
        st.success(
            f"All {len(world.artifact_states)} hashed artifacts match the manifest."
        )


def compare_page(fleet: Fleet, root: Path) -> None:
    st.title("Compare worlds")
    candidates = {
        str(world.path.relative_to(root)): world
        for world in fleet.worlds
        if world.company is not None and world.services is not None
    }
    if len(candidates) < 2:
        st.info("Comparing needs two bundles that have a company and services.")
        return
    labels = list(candidates)
    left_picker, right_picker = st.columns(2)
    left = candidates[
        left_picker.selectbox("Left", labels, index=0, key="compare_left")
    ]
    right = candidates[
        right_picker.selectbox("Right", labels, index=1, key="compare_right")
    ]
    assert left.company and left.services and right.company and right.services

    for column, world in zip(st.columns(2), (left, right), strict=True):
        with column, st.container(border=True):
            assert world.company and world.services
            st.markdown(f"### {world.company.name}")
            st.caption(
                f"{len(world.company.departments)} departments, "
                f"{len(world.company.business_processes)} processes"
            )
            st.dataframe(
                [
                    {"category": s.category, "app": s.app, "purpose": s.purpose}
                    for s in world.services.services
                ],
                hide_index=True,
            )

    left_apps = {(s.category, s.app) for s in left.services.services}
    right_apps = {(s.category, s.app) for s in right.services.services}
    st.markdown("#### Application overlap")
    shared, only_left, only_right = st.columns(3)
    for column, title, apps, color in (
        (shared, "Shared", left_apps & right_apps, "green"),
        (only_left, "Only on the left", left_apps - right_apps, "blue"),
        (only_right, "Only on the right", right_apps - left_apps, "violet"),
    ):
        with column, st.container(border=True):
            st.markdown(f"**{title}**")
            if not apps:
                st.caption("None")
            for category, app in sorted(apps):
                st.badge(f"{category}: {app}", color=color)

    shared_processes = {p.id for p in left.company.business_processes} & {
        p.id for p in right.company.business_processes
    }
    st.caption(
        f"Business processes in common: {', '.join(sorted(shared_processes)) or 'none'}"
    )


def _status_badges(world: WorldView) -> None:
    label = run_label(world)
    with st.container(horizontal=True):
        st.badge(
            label.capitalize(),
            icon=theme.STATE_ICON[label],
            color=theme.STATE_COLOR[label],
        )
        if world.manifest is not None:
            status = world.manifest.status
            st.badge(
                f"World {status}",
                icon=theme.VALIDATION_ICON[status],
                color=theme.VALIDATION_COLOR[status],
            )
            if world.changed_artifacts:
                st.badge(
                    f"{len(world.changed_artifacts)} artifacts changed",
                    icon=":material/warning:",
                    color="red",
                )
            else:
                st.badge("Integrity OK", icon=":material/verified:", color="green")


def generation_progress(world: WorldView, now: datetime) -> None:
    _timing(world, now)
    if world.run is not None:
        _stepper(world)
        st.caption("Progress follows generation stages.")
        for error in world.run.errors:
            st.error(error)


def _timing(world: WorldView, now: datetime) -> None:
    run = world.run
    if run is None:
        st.caption("No run status was recorded for this bundle.")
        return
    duration = format_duration(elapsed(run, now))
    if run.state == "running":
        st.markdown(f":blue[**Running for {duration}**]")
        st.caption(f"Updated {format_duration(now - run.updated_at)} ago")
    elif run.state == "succeeded":
        st.markdown(f":green[**Finished in {duration}**]")
    else:
        st.markdown(f":red[**Failed after {duration}**]")
    st.caption(f"Started {run.started_at.astimezone():%b %d, %H:%M:%S}")


def _stepper(world: WorldView) -> None:
    assert world.run is not None
    steps = stage_steps(world.run, world.files)
    for column, step in zip(st.columns(len(steps)), steps, strict=True):
        column.badge(
            step.label,
            icon=theme.STEP_ICON[step.state],
            color=theme.STEP_COLOR[step.state],
        )
    st.progress(run_progress(world.run))


def _field_details(field: object) -> str:
    if isinstance(field, ReferenceField):
        return f"→ {field.target}"
    if isinstance(field, EnumField):
        return " | ".join(field.values)
    return ""
