import json
from html import unescape
import re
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
from agent_world_studio.dashboard.artifacts import read_jsonl_page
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
    RevalidationReport,
    ScenarioSpec,
    ScenarioValidationReport,
    TaskSpec,
    VerifierSpec,
)
from agent_world_studio.task_plans import TaskPlanReport, ValueSource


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


def test_cached_seed_preview_refreshes_after_atomic_replacement(tmp_path: Path) -> None:
    rows = tmp_path / "orders.jsonl"
    rows.write_text('{"id":"old"}\n')
    assert read_jsonl_page(rows) == ([{"id": "old"}], 1)
    replacement = tmp_path / "orders.jsonl.tmp"
    replacement.write_text('{"id":"new"}\n')
    replacement.replace(rows)
    assert read_jsonl_page(rows) == ([{"id": "new"}], 1)


def dashboard(root: Path):
    from starlette.testclient import TestClient
    from agent_world_studio.dashboard.app import create_app

    return TestClient(create_app(root))


def table_rows(html: str) -> list[list[str]]:
    return [
        [
            unescape(re.sub(r"<[^>]*>", "", cell))
            for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)
        ]
        for row in re.findall(r"<tr>(.*?)</tr>", html, re.S)
    ]


def test_dashboard_shows_saved_instruction_state_and_replay(tmp_path: Path) -> None:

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
    client = dashboard(tmp_path)
    query = {"output": "bundle", "scenario": scenario.id}
    response = client.get("/scenarios", params={**query, "tab": "verifier"})
    assert response.status_code == 200
    evidence = unescape(response.text)
    assert task.instruction in evidence
    assert "no_op · Score 0" in evidence
    assert "thread_continuity" in evidence
    assert "Status stayed pending" in evidence
    assert "Expected" in evidence and '"processed"' in evidence
    assert "Observed" in evidence and '"pending"' in evidence

    data = client.get("/scenarios", params={**query, "tab": "state"})
    assert data.status_code == 200
    rows = table_rows(data.text)
    assert [
        "Rule",
        "Entity",
        "Record",
        "Date field",
        "Observed date",
        "Simulated UTC date",
    ] in rows
    assert [
        "pending_order_cutoff",
        "orders",
        "O81",
        "due_date",
        "2026-12-06",
        "2026-12-07",
    ] in rows
    assert ["Source field", "Equals", "Observed", "Branch", "Selected source"] in rows
    assert [
        "order.status",
        '"shipped"',
        '"pending"',
        "Otherwise",
        "dispatch_request.content",
    ] in rows
    assert '"id": "O81"' in unescape(data.text)
    for category, expected in [
        ("Application payloads", "message_81"),
        ("Identity mappings", "O81"),
    ]:
        response = client.get(
            "/scenarios",
            params={**query, "tab": "state", "category": category},
            headers={"HX-Request": "true", "HX-Target": "inspection"},
        )
        assert response.status_code == 200
        assert (
            'id="inspection"' in response.text and 'id="workspace"' not in response.text
        )
        assert expected in unescape(response.text)
    restored = client.get(
        "/scenarios",
        params={**query, "tab": "verifier", "replay": "no_op"},
        headers={"HX-History-Restore-Request": "true", "HX-Request": "true"},
    )
    assert (
        "<!doctype html>" in restored.text.lower()
        and "no_op · Score 0" in restored.text
    )


def test_dashboard_reports_failed_planning_attempt(tmp_path: Path) -> None:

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
    response = dashboard(tmp_path).get("/plans")
    assert response.status_code == 200
    assert re.findall(r'<p class="alert error">(.*?)</p>', response.text) == [failure]


def test_reviewed_bundle_reports_source_revision_and_named_rejection(
    tmp_path: Path,
) -> None:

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
    response = dashboard(tmp_path).get("/scenarios")
    assert response.status_code == 200
    assert source in response.text
    assert "<h3>invoice_001</h3>" in response.text
    assert reason in unescape(response.text) and "Rejection reason" in response.text

    report.attempted = 3
    report.accepted = 2
    report.revalidation = RevalidationReport(
        attempted=2, passed=1, failed=1, rejections={"invoice_003": "Replay failed"}
    )
    write_json(tmp_path / "validation_report.json", report)
    page = dashboard(tmp_path).get("/scenarios").text
    assert "<h3>Generation</h3>" in page and "<b>3</b> attempted" in page
    assert "<h3>Offline revalidation</h3>" in page and "<b>2</b> attempted" in page
    assert "<b>1</b> passed" in page and "<b>1</b> failed" in page
    assert "<code>invoice_003</code> Replay failed" in page


def test_dashboard_opens_plans_in_the_selected_family() -> None:

    root = Path(__file__).parents[1] / "fixtures" / "task_plans"
    response = dashboard(root).get("/plans", params={"family": "dispatch_status"})
    assert response.status_code == 200
    assert re.search(
        r'<a[^>]+aria-current="true"[^>]*>\s*dispatch_status_001\s*</a>', response.text
    )


def test_published_plan_with_lost_assets_reports_integrity_error(
    tmp_path: Path,
) -> None:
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
    response = dashboard(tmp_path).get("/plans")
    assert response.status_code == 200
    assert "tasks.json is missing" in response.text


def test_world_route_preserves_search_and_excludes_other_revisions(
    tmp_path: Path, atlas_world_dir: Path
) -> None:
    world = copytree(atlas_world_dir, tmp_path / "atlas")
    report = TaskPlanReport(world_id="other", world_revision="f" * 64, status="failed")
    (tmp_path / "other-plans").mkdir()
    write_json(tmp_path / "other-plans" / "validation_report.json", report)
    client = dashboard(tmp_path)
    page = client.get(
        "/", params={"world": world.name, "q": "Atlas", "validation": "passed"}
    )
    assert page.status_code == 200
    assert 'href="/?q=Atlas&amp;validation=passed"' in page.text
    assert "other-plans" not in page.text
    scoped = client.get("/plans", params={"world": world.name})
    assert "No matching outputs" in scoped.text
    assert "other-plans" in client.get("/plans").text


def test_artifact_preview_and_download_are_scoped(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    content = '<script>alert("record")</script>'
    (root / "log.txt").write_text(content)
    (root / "log.txt.tmp").touch()
    (root / ".pending-stage").touch()
    (tmp_path / "outside.txt").write_text("outside")
    (root / "outside-link.txt").symlink_to(tmp_path / "outside.txt")
    client = dashboard(root)
    response = client.get("/files", params={"file": "log.txt"})
    assert content not in response.text and content in unescape(response.text)
    assert "log.txt.tmp" not in response.text and ".pending-stage" not in response.text
    assert client.get("/download", params={"file": "log.txt"}).text == content
    assert client.get("/download", params={"file": "../outside.txt"}).status_code == 404
    assert (
        client.get("/download", params={"file": "outside-link.txt"}).status_code == 404
    )


def test_dashboard_distinguishes_scored_and_failed_runs(tmp_path: Path) -> None:
    config = {
        "backend": "inspect-ai",
        "bundle": str(tmp_path / "bundle"),
        "scenario_ids": ["reply"],
        "model": "luna",
        "base_url": "http://localhost/v1",
        "output_dir": str(tmp_path / "runs"),
    }
    for name in ["finished", "interrupted", "incomplete"]:
        run = tmp_path / "runs" / name
        run.mkdir(parents=True)
        write_json(run / "config.json", config)
    rev = "a" * 64
    passed = tmp_path / "runs/finished"
    write_json(
        passed / "results.json",
        {
            "backend": "inspect-ai",
            "model": "luna",
            "harness": "generate",
            "directory": str(passed),
            "bundle_revision": rev,
            "episodes": [
                {
                    "scenario_id": "reply",
                    "bundle_revision": rev,
                    "score": 0,
                    "assertions": {"sent_email": False},
                    "runtime_version": "0.1",
                    "provider_versions": {},
                }
            ],
        },
    )
    write_json(tmp_path / "runs/interrupted/failure.json", {"error": "ModelTimeout"})
    broken = tmp_path / "runs/inspect-ai-broken"
    broken.mkdir()
    (broken / "config.json").write_text("{")
    other = tmp_path / "unrelated"
    other.mkdir()
    write_json(other / "config.json", {"color": "blue"})
    write_json(other / "results.json", {"colors": ["blue"]})
    client = dashboard(tmp_path)
    listing = client.get("/evaluations").text
    assert "0 / 1" in listing and "Failed" in listing and "No result" in listing
    assert "Unreadable" in listing and "unrelated" not in listing
    assert (
        "config.json"
        in client.get("/evaluations", params={"run": "runs/inspect-ai-broken"}).text
    )
    files = client.get("/evaluations", params={"artifacts": 1}).text
    assert (
        "runs/finished/results.json" in files
        and "runs/interrupted/failure.json" in files
    )
    assert "unrelated/config.json" not in files
    details = client.get("/evaluations", params={"run": "runs/finished"}).text
    assert "reply · Score 0" in details and "sent_email" in details and rev in details
    assert (
        "ModelTimeout"
        in client.get("/evaluations", params={"run": "runs/interrupted"}).text
    )
    assert (
        "unavailable" in client.get("/evaluations", params={"run": "../elsewhere"}).text
    )
