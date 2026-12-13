import json
from datetime import UTC, datetime, timedelta
from html import unescape
from pathlib import Path
from shutil import copytree

import pytest

from agent_world_studio.artifacts import write_json
from agent_world_studio.dashboard.artifacts import read_jsonl_page
from agent_world_studio.dashboard.loaders import (
    BundleError,
    discover_worlds,
    load_fleet,
    load_world,
)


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


@pytest.mark.parametrize(
    ("category", "status"),
    [("GradeError", "Grade error"), ("GradeInterrupted", "Interrupted")],
)
def test_attempt_heartbeat_recovery_and_unscored_failure(
    tmp_path: Path, category: str, status: str
) -> None:
    run = tmp_path / "run"
    progress = run / "progress"
    progress.mkdir(parents=True)
    old = (datetime.now(UTC) - timedelta(seconds=91)).isoformat()
    write_json(
        run / "config.json",
        {
            "backend": "inspect-ai",
            "bundle": str(tmp_path / "bundle"),
            "scenario_ids": ["reply"],
            "model": "luna",
            "base_url": "http://localhost/v1",
            "output_dir": str(tmp_path),
            "started_at": old,
            "assertion_ids": {"reply": ["sent_email"]},
        },
    )
    write_json(progress / "reply.start.json", {"started_at": old})
    client = dashboard(tmp_path)
    url = "/evaluations?run=run"
    assert "Stale" in client.get(url).text
    now = datetime.now(UTC).isoformat()
    heartbeat = progress / "reply.heartbeat.json"
    write_json(heartbeat, {"updated_at": now})
    active = client.get(url).text
    assert "Running" in active and "Stale" not in active
    write_json(heartbeat, {"updated_at": old})
    stale = client.get(url).text
    assert "Stale" in stale and "Last seen" in stale
    assert 'hx-trigger="every 2s"' in stale
    write_json(progress / "reply.failure.json", {"failed_at": now, "error": category})
    write_json(run / "failure.json", {"error": category})
    failed = client.get(url).text
    assert status in failed and "Stale" not in failed
    assert "0 / 1 graded" in failed and "Score 0" not in failed
    assert 'hx-trigger="every 2s"' not in failed


def test_comparison_pairs_only_matching_tasks_and_revisions(tmp_path: Path) -> None:
    def save_run(name: str, runtime: str, scores: dict[str, int]) -> None:
        folder = tmp_path / name
        folder.mkdir()
        settings = dict(backend="inspect-ai", model="fixture", bundle_revision="b" * 64)
        write_json(
            folder / "config.json",
            {
                **settings,
                "bundle": str(tmp_path / "bundle"),
                "base_url": "http://localhost/v1",
                "output_dir": str(tmp_path),
                "runtime_revision": runtime,
                "scenario_ids": list(scores),
            },
        )
        write_json(
            folder / "results.json",
            {
                **settings,
                "harness": "generate",
                "directory": str(folder),
                "episodes": [
                    dict(
                        scenario_id=key,
                        score=score,
                        assertions={"sent_email": bool(score)},
                        bundle_revision=settings["bundle_revision"],
                        runtime_revision=runtime,
                        runtime_version="0.1",
                        provider_versions={},
                    )
                    for key, score in scores.items()
                ],
            },
        )

    save_run("baseline", "a" * 64, {"shared": 1, "old": 0})
    save_run("new", "a" * 64, {"new": 1, "shared": 0})
    save_run("other", "c" * 64, {"shared": 1})
    client = dashboard(tmp_path)
    query = {"run": "new", "tab": "compare"}
    comparison = client.get(
        "/evaluations", params=query | {"baseline": "baseline"}
    ).text
    assert "Regressed" in comparison and "-100.0 pp" in comparison
    mismatch = client.get("/evaluations", params=query | {"baseline": "other"}).text
    assert "No paired traces" in mismatch
    for tab in ("overview", "reports"):
        html = client.get("/evaluations", params=query | {"tab": tab}).text
        assert "sent_email" in html and "trace=shared" in html
