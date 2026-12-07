import json
from datetime import UTC, date, datetime
from pathlib import Path
from shutil import copytree

import pytest

from agent_world_studio.artifacts import artifact_revision, write_json
from agent_world_studio.chronology import (
    ChronologyObservation,
    ChronologyRule,
    DateWhen,
)
from agent_world_studio.dashboard.artifacts import list_artifacts, read_jsonl_page
from agent_world_studio.dashboard.loaders import (
    BundleError,
    discover_worlds,
    load_fleet,
    load_world,
)
from agent_world_studio.scenarios import (
    AssertionResult,
    BundleValidationReport,
    EmailSent,
    FieldEquals,
    PreserveUnrelated,
    RealizedBranch,
    ReplayResult,
    ScenarioSpec,
    ScenarioValidationReport,
    TaskSpec,
    VerifierSpec,
)
from agent_world_studio.task_plans import ValueSource


def test_failed_run_without_manifest_preserves_validation_status(
    tmp_path: Path,
) -> None:
    write_json(
        tmp_path / "run_status.json",
        {
            "state": "failed",
            "stage": "services",
            "started_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:03Z",
            "errors": ["provider unavailable"],
        },
    )
    write_json(
        tmp_path / "validation_report.json",
        {"status": "failed", "errors": ["provider unavailable"]},
    )
    fleet = load_fleet(tmp_path)
    assert fleet.worlds[0].validation_status == "failed"


def test_dashboard_rejects_invalid_manifest_revision_and_missing_hash(
    tmp_path: Path, atlas_world_dir: Path
) -> None:
    world = copytree(atlas_world_dir, tmp_path / "world")
    manifest = json.loads((world / "manifest.json").read_bytes())
    manifest["status"] = "passed"
    manifest["world_revision"] = "0" * 64
    write_json(world / "manifest.json", manifest)
    with pytest.raises(BundleError, match="World revision"):
        load_world(world)
    del manifest["artifact_hashes"]["tools.json"]
    write_json(world / "manifest.json", manifest)
    with pytest.raises(BundleError, match="required hashes.*tools.json"):
        load_world(world)


def test_world_discovery_excludes_stage_outputs_and_private_seed_manifests(
    tmp_path: Path,
) -> None:
    world = tmp_path / "scenarios" / "handwritten"
    world.mkdir(parents=True)
    write_json(world / "manifest.json", {"kind": "world"})
    bundle = tmp_path / "bundle"
    seed = bundle / "scenarios" / "case" / "seed_data" / "applications"
    seed.mkdir(parents=True)
    write_json(bundle / "manifest.json", {"kind": "evaluation_bundle"})
    write_json(seed / "manifest.json", {"kind": "world"})
    plans = tmp_path / "plans"
    plans.mkdir()
    (plans / "manifest.json").write_text("{")
    (plans / "tasks.json").touch()
    assert discover_worlds(tmp_path) == [world]


def test_inventory_only_lists_published_workspace_files(tmp_path: Path) -> None:
    (tmp_path / "tasks.json.tmp").touch()
    (tmp_path / ".pending-stage").touch()
    (tmp_path / "tasks.json").touch()
    assert [item.name for item in list_artifacts(tmp_path)] == ["tasks.json"]


def test_cached_seed_preview_refreshes_after_atomic_replacement(tmp_path: Path) -> None:
    rows = tmp_path / "orders.jsonl"
    rows.write_text('{"id":"old"}\n')
    assert read_jsonl_page(rows) == ([{"id": "old"}], 1)
    replacement = tmp_path / "orders.jsonl.tmp"
    replacement.write_text('{"id":"new"}\n')
    replacement.replace(rows)
    assert read_jsonl_page(rows) == ([{"id": "new"}], 1)


def _open_stage(workspace: str, name: str) -> None:
    from pathlib import Path
    from agent_world_studio.dashboard.stages import stage_page

    stage_page(name, Path(workspace))


def test_dashboard_shows_saved_instruction_state_and_replay(tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    scenario = ScenarioSpec(
        id="order_review",
        family_id="orders",
        task_plan_id="update_order",
        world_revision="a" * 64,
        state_revision="b" * 64,
        verifier_revision="c" * 64,
        clock=datetime(2026, 12, 7, tzinfo=UTC),
        chronology=[
            ChronologyRule(
                id="pending_order_cutoff",
                entity="orders",
                when=DateWhen(field="status", equals="pending"),
                date_field="due_date",
                relation="before_clock_date",
            )
        ],
        branch=RealizedBranch(
            source=ValueSource(role="order", field="status"),
            equals="shipped",
            observed="pending",
            matches=False,
            selected_source=ValueSource(role="dispatch_request", field="content"),
        ),
    )
    task = TaskSpec(
        scenario_id=scenario.id,
        family_id=scenario.family_id,
        task_plan_id=scenario.task_plan_id,
        instruction="Update order O81 and reply to the dispatch request in its original email thread.",
        difficulty="medium",
        allowed_tool_ids=["orders.get", "orders.update", "company_email.reply"],
        required_tool_ids=["orders.update", "company_email.reply"],
    )
    path = tmp_path / "bundle" / "scenarios" / scenario.id
    seed = path / "seed_data" / "domain"
    seed.mkdir(parents=True)
    (seed / "orders.jsonl").write_text(
        '{"id":"O81","status":"pending","due_date":"2026-12-06"}\n'
    )
    applications = seed.parent / "applications"
    applications.mkdir()
    write_json(applications / "provider.json", {"messages": [{"id": "message_81"}]})
    write_json(seed.parent / "references.json", {"order": "O81"})
    write_json(path / "task.json", task)
    write_json(path / "scenario.json", scenario)
    write_json(
        path / "verifier.json",
        VerifierSpec(
            provider="automationbench",
            policy_assertions={"thread_continuity": "reply_sent"},
            assertions=[
                FieldEquals(
                    id="updated",
                    entity="orders",
                    record_id="O81",
                    field="status",
                    expected="processed",
                ),
                EmailSent(
                    id="reply_sent",
                    recipient="dispatch@example.test",
                    body="Processed",
                    reply_to_message_id="message_81",
                ),
                PreserveUnrelated(id="preserved"),
            ],
        ),
    )
    write_json(
        path / "validation_report.json",
        ScenarioValidationReport(
            status="passed",
            chronology=[
                ChronologyObservation(
                    rule_id="pending_order_cutoff",
                    entity="orders",
                    record_id="O81",
                    date_field="due_date",
                    observed_date=date(2026, 12, 6),
                    clock_date=date(2026, 12, 7),
                )
            ],
            replays=[
                ReplayResult(
                    case="no_op",
                    score=0,
                    assertions=[
                        AssertionResult(
                            id="updated",
                            passed=False,
                            evidence="Status stayed pending",
                            expected="processed",
                            observed="pending",
                        )
                    ],
                ),
            ],
        ),
    )
    evidence = AppTest.from_function(
        _open_stage, default_timeout=60, args=(str(tmp_path), "Verifiers")
    ).run()
    assert not evidence.exception
    assert evidence.text[0].value == task.instruction
    assert "no_op · Score 0" in [item.label for item in evidence.expander]
    assert any(
        "thread_continuity" in table.value.to_string() for table in evidence.dataframe
    )
    assert any(
        "Status stayed pending" in table.value.to_string()
        for table in evidence.dataframe
    )
    data = AppTest.from_function(
        _open_stage, default_timeout=60, args=(str(tmp_path), "Environment data")
    ).run()
    assert not data.exception
    assert any("O81" in table.value.to_string() for table in data.dataframe)
    observations = next(
        table.value for table in data.dataframe if "Observed date" in table.value
    )
    assert observations.iloc[0].to_dict() == {
        "Rule": "pending_order_cutoff",
        "Entity": "orders",
        "Record": "O81",
        "Date field": "due_date",
        "Observed date": "2026-12-06",
        "Simulated UTC date": "2026-12-07",
    }
    branch = next(
        table.value for table in data.dataframe if "Selected source" in table.value
    )
    assert branch.iloc[0].to_dict() == {
        "Source field": "order.status",
        "Equals": '"shipped"',
        "Observed": '"pending"',
        "Branch": "Otherwise",
        "Selected source": "dispatch_request.content",
    }
    data.radio[0].set_value("Application payloads").run()
    assert not data.exception
    assert any("message_81" in table.value.to_string() for table in data.dataframe)
    data.radio[0].set_value("Identity mappings").run()
    assert not data.exception
    assert any("O81" in item.value for item in data.json)


def test_dashboard_reports_failed_planning_attempt(tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest
    from agent_world_studio.task_plans import TaskPlanReport

    failure = "Missing the required messaging tool"
    report = TaskPlanReport(
        world_id="atlas",
        world_revision="a" * 64,
        status="failed",
        attempted=1,
        rejected=1,
        errors=[failure],
    )
    write_json(tmp_path / "validation_report.json", report)
    screen = AppTest.from_function(
        _open_stage, default_timeout=60, args=(str(tmp_path), "Tasks")
    ).run()
    assert not screen.exception
    assert [item.value for item in screen.error] == [failure]


def test_reviewed_bundle_reports_source_revision_and_named_rejection(
    tmp_path: Path,
) -> None:
    from streamlit.testing.v1 import AppTest

    source = "a" * 64
    reason = "Chronology rule 'overdue_cutoff' failed for invoice I81"
    report = BundleValidationReport(
        status="failed",
        attempted=1,
        accepted=0,
        rejected=1,
        families=[],
        rejections={"invoice_001": reason},
        source_bundle_revision=source,
        seed=42,
        model_versions={},
        prompt_versions={},
    )
    write_json(tmp_path / "validation_report.json", report)
    screen = AppTest.from_function(
        _open_stage, default_timeout=60, args=(str(tmp_path), "Environment data")
    ).run()
    assert not screen.exception
    assert any(source in item.value for item in screen.caption)
    reasons = next(table.value for table in screen.dataframe if "Reason" in table.value)
    assert reasons.iloc[0].to_dict() == {"Scenario": "invoice_001", "Reason": reason}


def test_dashboard_opens_plans_in_the_selected_family() -> None:
    from streamlit.testing.v1 import AppTest

    root = Path(__file__).parents[1] / "fixtures" / "task_plans"
    screen = AppTest.from_function(
        _open_stage, default_timeout=60, args=(str(root), "Tasks")
    ).run()
    assert not screen.exception
    family = next(
        widget for widget in screen.selectbox if widget.label == "Task family"
    )
    family.select("dispatch_status").run()
    assert not screen.exception
    plan = next(widget for widget in screen.selectbox if widget.label == "Task plan")
    assert plan.value == "dispatch_status_001"


def test_published_plan_with_lost_assets_reports_integrity_error(
    tmp_path: Path,
) -> None:
    from streamlit.testing.v1 import AppTest
    from agent_world_studio.task_plans import TaskPlanManifest

    hashes = {"tasks.json": "1" * 64, "validation_report.json": "2" * 64}
    write_json(
        tmp_path / "manifest.json",
        TaskPlanManifest(
            world_id="atlas",
            world_revision="a" * 64,
            task_plans_revision=artifact_revision(hashes),
            artifact_hashes=hashes,
            model_versions={},
            prompt_versions={},
            generation={},
            status="passed",
        ),
    )
    screen = AppTest.from_function(
        _open_stage, default_timeout=60, args=(str(tmp_path), "Tasks")
    ).run()
    assert not screen.exception
    assert "tasks.json is missing" in screen.error[0].value
