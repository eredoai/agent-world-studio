"""Author inspection of task-plan and scenario artifacts without opening a rollout."""

import json
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

import streamlit as st

from ..artifacts import artifact_revision
from ..bundle_manifest import BundleManifest
from ..chronology import ChronologyRule
from ..models import WorldManifest
from ..scenarios import (
    BundleValidationReport,
    ReferenceSolution,
    ScenarioSpec,
    ScenarioValidationReport,
    TaskSpec,
    VerifierSpec,
)
from ..task_plans import TaskPlan, TaskPlanManifest, TaskPlanReport, TaskPlans
from .artifacts import list_artifacts, output_folders, saved_kind
from .inspectors import artifact_browser
from .loaders import (
    BundleError,
    artifact_states,
    discover_worlds,
    load_world,
    read_model,
)
from .theme import kpi_row

StageKind = Literal["task_plans", "evaluation_bundle"]


def stage_outputs(root: Path, kind: StageKind) -> list[Path]:
    """Find published artifacts and failed attempts that only have a stage report."""
    paths = []
    report_kind = (
        "task_plan_validation" if kind == "task_plans" else "scenario_bundle_validation"
    )
    resolved_root = root.resolve()
    for folder, files, manifest_kind, has_scenarios in output_folders(root):
        if (kind == "task_plans" and "tasks.json" in files) or (
            kind == "evaluation_bundle" and has_scenarios
        ):
            paths.append(folder)
        elif manifest_kind == kind:
            paths.append(folder)
        elif "validation_report.json" in files:
            if (
                saved_kind(folder / "validation_report.json", resolved_root)
                == report_kind
            ):
                paths.append(folder)
    return sorted(paths)


def _output_picker(root: Path, kind: StageKind) -> Path | None:
    names = [path.relative_to(root).as_posix() for path in stage_outputs(root, kind)]
    label = "Task-plan output" if kind == "task_plans" else "Scenario bundle"
    if not names:
        st.info(f"No {label.lower()}s found in {root}.")
        return None
    return root / st.selectbox(label, names, key=f"stage_output_{kind}_{root}")


def runs_page(root: Path, kind: StageKind) -> None:
    if (path := _output_picker(root, kind)) is None:
        return
    try:
        model = TaskPlanReport if kind == "task_plans" else BundleValidationReport
        report = read_model(path / "validation_report.json", model)
    except (BundleError, OSError) as error:
        st.error(f"Cannot read generation report. {error}")
        return
    if report is None:
        st.info("No generation report has been published.")
        return
    _generation_report(report)


def stage_page(section: str, root: Path) -> None:
    st.title(section)
    try:
        if section == "Tasks":
            view = st.radio(
                "Task view",
                ["Families and plans", "Scenario instructions"],
                horizontal=True,
            )
            if view == "Families and plans":
                if (path := _output_picker(root, "task_plans")) is not None:
                    _plans(path, root)
                return
        if (path := _output_picker(root, "evaluation_bundle")) is not None:
            _scenarios(path, root, section)
    except (BundleError, OSError) as error:
        st.error(f"Cannot inspect saved output. {error}")


def _generation_report(report: TaskPlanReport | BundleValidationReport) -> None:
    st.caption(f"Generation validation · {report.status}")
    kpi_row(
        [
            ("Attempted", report.attempted),
            ("Accepted", report.accepted),
            ("Rejected", report.rejected),
        ]
    )
    pending = report.attempted - report.accepted - report.rejected
    if pending > 0:
        st.caption(f"Attempts without a recorded outcome · {pending}")
    if isinstance(report, BundleValidationReport):
        if report.source_bundle_revision:
            st.caption(f"Source bundle revision · {report.source_bundle_revision}")
        if report.chronology:
            with st.expander("Bundle chronology rules"):
                _chronology_rules(report.chronology)
    for error in report.errors:
        st.error(error)
    for warning in report.warnings:
        st.warning(warning)
    if report.rejections:
        with st.expander("Rejected candidates", expanded=report.status == "failed"):
            if isinstance(report, TaskPlanReport):
                rows = [
                    item.model_dump(exclude_none=True) for item in report.rejections
                ]
            else:
                rows = [
                    {"Scenario": name, "Reason": reason}
                    for name, reason in report.rejections.items()
                ]
            st.dataframe(rows, hide_index=True)
    details = st.expander("Generation report", on_change="rerun")
    if details.open:
        details.json(report.model_dump(mode="json"), expanded=2)


def _check_hashes(path: Path, hashes: dict[str, str]) -> None:
    for name, state in artifact_states(path, hashes).items():
        if state != "ok":
            raise BundleError(f"{name} is {state} compared with the saved manifest")


def _chronology_rules(rules: list[ChronologyRule]) -> None:
    st.dataframe(
        [
            {
                "Rule": rule.id,
                "Entity": rule.entity,
                "When field": rule.when.field,
                "Equals": json.dumps(rule.when.equals, ensure_ascii=False),
                "Date field": rule.date_field,
                "Requirement": "Earlier than the simulated UTC date",
            }
            for rule in rules
        ],
        hide_index=True,
    )


def _plans(path: Path, root: Path) -> None:
    manifest = read_model(path / "manifest.json", TaskPlanManifest)
    if manifest is not None:
        if (
            set(manifest.artifact_hashes) != {"tasks.json", "validation_report.json"}
            or artifact_revision(manifest.artifact_hashes)
            != manifest.task_plans_revision
        ):
            raise BundleError(
                "Task-plan manifest has an inconsistent revision or artifact inventory"
            )
        _check_hashes(path, manifest.artifact_hashes)
        st.caption(f"World {manifest.world_id} · {manifest.world_revision}")
        st.caption(f"Task-plan revision {manifest.task_plans_revision}")
    else:
        st.info("This attempt has no published task-plan manifest.")
    report = read_model(path / "validation_report.json", TaskPlanReport)
    if report is not None:
        _generation_report(report)
    plans = read_model(path / "tasks.json", TaskPlans)
    if plans is None:
        return
    families = {family.id: family for family in plans.families}
    family = families[st.selectbox("Task family", list(families), key=f"family_{path}")]
    st.caption(f"Family brief · {family.business_process_id}")
    st.write(family.description)
    with st.expander("Family requirements and parameters"):
        st.json(family.model_dump(mode="json", exclude={"plans"}), expanded=2)
    by_id = {plan.id: plan for plan in family.plans}
    plan = by_id[st.selectbox("Task plan", list(by_id), key=f"plan_{path}_{family.id}")]
    st.write(plan.instruction_template)
    st.caption(f"Target difficulty · {plan.difficulty_target}")
    st.write("Required tools", plan.required_tool_ids)
    if plan.policy_ids:
        st.write("Policies", plan.policy_ids)
    if report is not None:
        with st.expander("Plan coverage and diversity"):
            if signature := report.signatures.get(plan.id):
                st.text(signature)
            structures = report.coverage.get("distinct_structures")
            if isinstance(structures, int):
                st.metric("Distinct plan structures", structures)
            for key, label in (
                ("tools", "Required tool IDs in accepted plans"),
                ("capabilities", "Model-declared target capabilities"),
            ):
                counts = report.coverage.get(key)
                if isinstance(counts, dict) and counts:
                    st.write(label)
                    st.dataframe(
                        [
                            {"Name": name, "Plans": count}
                            for name, count in counts.items()
                        ],
                        hide_index=True,
                    )
            if report.near_duplicates:
                st.write("Similar plan groups", report.near_duplicates)
    with st.expander("Bindings, permitted tools and outcome requirements"):
        st.json(plan.model_dump(mode="json"), expanded=2)
    if manifest is not None:
        details = st.expander("Source policies and approved tools", on_change="rerun")
        if details.open:
            with details:
                _plan_source(root, manifest, plan)


def _plan_source(root: Path, manifest: TaskPlanManifest, plan: TaskPlan) -> None:
    for path in discover_worlds(root):
        try:
            source = read_model(path / "manifest.json", WorldManifest)
        except BundleError as error:
            st.warning(
                f"Cannot inspect source candidate {path.relative_to(root)}. {error}"
            )
            continue
        if source is None or source.world_revision != manifest.world_revision:
            continue
        world = load_world(path)
        if world.changed_artifacts:
            st.warning(
                f"Changed source artifacts: {', '.join(world.changed_artifacts)}"
            )
            continue
        query = urlencode({"world": path.relative_to(root).as_posix()})
        st.markdown(f"[Open source world](?{query})")
        if world.company:
            for rule in world.company.policies:
                if rule.id in plan.policy_ids:
                    st.write(f"{rule.id} · {rule.text}")
        if world.tools:
            st.json(
                [
                    tool.model_dump(mode="json")
                    for tool in world.tools.tools
                    if tool.id in plan.required_tool_ids
                ],
                expanded=1,
            )
        return
    st.info(f"The referenced world revision is unavailable under {root}.")


def _scenarios(bundle: Path, root: Path, section: str) -> None:
    manifest = read_model(bundle / "manifest.json", BundleManifest)
    if manifest is None:
        st.warning("This attempt has no published evaluation bundle manifest.")
    else:
        if artifact_revision(manifest.artifact_hashes) != manifest.bundle_revision:
            raise BundleError(
                "Saved bundle revision does not match its artifact hashes"
            )
        if (
            report_hash := manifest.artifact_hashes.get("validation_report.json")
        ) is None:
            raise BundleError("Bundle manifest is missing its validation report hash")
        _check_hashes(bundle, {"validation_report.json": report_hash})
        st.caption(f"Bundle revision · {manifest.bundle_revision}")
        st.caption(f"Task-plan revision · {manifest.task_plans_revision}")
        if (bundle / "world" / "manifest.json").is_file():
            query = urlencode(
                {"world": (bundle / "world").relative_to(root).as_posix()}
            )
            st.markdown(f"[Open source world](?{query})")
    report = read_model(bundle / "validation_report.json", BundleValidationReport)
    if report is not None:
        _generation_report(report)
    scenarios_dir = bundle / "scenarios"
    ids = sorted(
        path.parent.name
        for path in scenarios_dir.glob("*/scenario.json")
        if path.resolve().is_relative_to(bundle)
    )
    if manifest is not None and ids != sorted(manifest.scenario_ids):
        raise BundleError(
            "Saved scenario inventory differs from its published manifest"
        )
    if not ids:
        st.info("No materialized scenarios are available.")
        return
    selected = st.selectbox("Scenario", ids, key="inspected_scenario")
    path = scenarios_dir / selected
    if manifest is not None:
        prefix = f"scenarios/{selected}/"
        hashes = {
            name.removeprefix(prefix): digest
            for name, digest in manifest.artifact_hashes.items()
            if name.startswith(prefix)
        }
        if {artifact.name for artifact in list_artifacts(path)} != hashes.keys():
            raise BundleError(
                f"Saved files for {selected} differ from the published inventory"
            )
        _check_hashes(path, hashes)
    scenario = read_model(path / "scenario.json", ScenarioSpec)
    task = read_model(path / "task.json", TaskSpec)
    if scenario is None or task is None:
        st.warning("The saved scenario or task instruction is missing.")
        return
    if manifest is not None and scenario.world_revision != manifest.world_revision:
        raise BundleError(f"Scenario {selected} refers to a different world revision")
    if (scenario.id, scenario.family_id, scenario.task_plan_id) != (
        task.scenario_id,
        task.family_id,
        task.task_plan_id,
    ) or selected != scenario.id:
        raise BundleError(f"Scenario and task identities disagree in {selected}")
    st.caption(
        f"Family {scenario.family_id} · Plan {scenario.task_plan_id} · {task.difficulty}"
    )
    st.subheader("Agent instruction")
    st.text(task.instruction)
    with st.expander("Task tools and revisions"):
        st.write("Required tools", task.required_tool_ids)
        st.write("Allowed tools", task.allowed_tool_ids)
        st.json(
            scenario.model_dump(
                mode="json",
                exclude={"parameters", "sampling", "branch", "clock", "chronology"},
            )
        )
    if section == "Verifiers":
        _verifier(path)
    elif section == "Environment data":
        _initial_state(path, scenario)


def _initial_state(path: Path, scenario: ScenarioSpec) -> None:
    seed = path / "seed_data"
    if not seed.resolve().is_relative_to(path):
        raise BundleError("Scenario seed directory resolves outside the scenario")
    st.subheader("Initial state")
    if scenario.clock is not None:
        st.caption(f"Simulated clock · {scenario.clock.isoformat()}")
    if scenario.chronology:
        with st.expander("Scenario chronology checks"):
            _chronology_rules(scenario.chronology)
            checks = read_model(
                path / "validation_report.json", ScenarioValidationReport
            )
            if checks is None:
                st.warning("The scenario validation report is missing.")
            elif checks.chronology:
                st.dataframe(
                    [
                        {
                            "Rule": item.rule_id,
                            "Entity": item.entity,
                            "Record": item.record_id,
                            "Date field": item.date_field,
                            "Observed date": item.observed_date.isoformat(),
                            "Simulated UTC date": item.clock_date.isoformat(),
                        }
                        for item in checks.chronology
                    ],
                    hide_index=True,
                )
            else:
                st.caption("No matching row observations were recorded.")
    if branch := scenario.branch:
        st.write("Realized conditional branch")
        st.dataframe(
            [
                {
                    "Source field": f"{branch.source.role}.{branch.source.field}",
                    "Equals": json.dumps(branch.equals, ensure_ascii=False),
                    "Observed": json.dumps(branch.observed, ensure_ascii=False),
                    "Branch": "Matched" if branch.matches else "Otherwise",
                    "Selected source": f"{branch.selected_source.role}.{branch.selected_source.field}",
                }
            ],
            hide_index=True,
        )
    if scenario.parameters or scenario.sampling:
        with st.expander("Scenario parameters and sampling"):
            if scenario.parameters:
                st.write("Parameter values")
                st.json(scenario.parameters)
            if scenario.sampling:
                st.write("Sampling rules and field bindings")
                st.json(scenario.sampling)
    records = list_artifacts(seed)
    groups = {
        "Business rows": [file for file in records if file.name.startswith("domain/")],
        "Application payloads": [
            file for file in records if file.name.startswith("applications/")
        ],
        "Identity mappings": [
            file for file in records if file.name == "references.json"
        ],
    }
    category = st.radio("Seed data", list(groups), horizontal=True)
    if groups[category]:
        artifact_browser(groups[category], seed, key=f"seed_{path}_{category}")
    else:
        st.info(f"No saved {category.lower()} for this scenario.")


def _verifier(path: Path) -> None:
    st.caption("Evaluator-only assertions, reference actions and replay evidence")
    verifier = read_model(path / "verifier.json", VerifierSpec)
    if verifier is None:
        st.warning("The scenario verifier is missing.")
        return
    st.subheader("Required assertions")
    st.caption(f"Scoring · {verifier.scoring}")
    for assertion in verifier.assertions:
        with st.expander(f"{assertion.id} · {assertion.type}"):
            st.json(assertion.model_dump(mode="json"))
    if verifier.policy_assertions:
        st.subheader("Scored policies")
        st.dataframe(
            [
                {"World policy": policy, "Required assertion": assertion}
                for policy, assertion in verifier.policy_assertions.items()
            ],
            hide_index=True,
        )
    validation = read_model(path / "validation_report.json", ScenarioValidationReport)
    if validation is None:
        st.warning("Replay evidence is missing.")
    else:
        st.subheader("Replay evidence")
        st.caption(f"Saved scenario validation · {validation.status}")
        for note in validation.evidence:
            st.write(note)
        for replay in validation.replays:
            with st.expander(f"{replay.case} · Score {replay.score}"):
                st.dataframe(
                    [
                        {
                            "Assertion": item.id,
                            "Passed": item.passed,
                            "Evidence": item.evidence,
                            "Expected": json.dumps(item.expected, ensure_ascii=False),
                            "Observed": json.dumps(item.observed, ensure_ascii=False),
                        }
                        for item in replay.assertions
                    ],
                    hide_index=True,
                )
        for error in validation.errors:
            st.error(error)
        for warning in validation.warnings:
            st.warning(warning)
    reference = read_model(path / "reference_solution.json", ReferenceSolution)
    if reference is not None:
        with st.expander("Private reference and negative actions"):
            st.json(reference.model_dump(mode="json"), expanded=2)
