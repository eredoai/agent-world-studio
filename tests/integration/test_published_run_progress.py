import asyncio
import json
from pathlib import Path
from shutil import copytree

import pytest
from starlette.testclient import TestClient

from agent_world_studio.artifacts import write_json
from agent_world_studio.dashboard.app import create_app
from agent_world_studio.evaluation.config import EvaluationConfig
from agent_world_studio.evaluation.recording import RunRecorder
from agent_world_studio.publication.catalog import Catalog, Company
from agent_world_studio.runtime.bundle import load_bundle
from agent_world_studio.runtime.episode import open_episode


@pytest.mark.provider
def test_native_worker_progress_is_visible_in_both_dashboards(
    generated_bundle: Path, tmp_path: Path
) -> None:
    bundle = load_bundle(generated_bundle)
    company = Company(
        id=bundle.world.company.company_id,
        name=bundle.world.company.name,
        bundle_revision=bundle.manifest.bundle_revision,
    )
    copytree(generated_bundle, company.bundle(tmp_path))
    write_json(
        tmp_path / "catalog.json", Catalog(backends=["halo"], companies=[company])
    )
    (tmp_path / "setup.txt").write_text("private configuration")
    (tmp_path / "results").mkdir()
    (tmp_path / "results/linked.txt").symlink_to(tmp_path / "setup.txt")
    author = TestClient(create_app(tmp_path))
    recipient = TestClient(create_app(tmp_path, published=True))
    local = TestClient(create_app(tmp_path, published=True, reviewer=True))
    assert "No evaluation runs" in recipient.get("/evaluations").text
    assert company.name in recipient.get("/").text
    assert recipient.get("/activity").status_code == 404
    assert author.get("/activity").status_code == 200
    assert recipient.get("/download", params={"file": "setup.txt"}).status_code == 404
    files = recipient.get("/files").text
    assert "setup.txt" not in files and "linked.txt" not in files

    key = bundle.manifest.scenario_ids[0]
    run = RunRecorder.create(
        EvaluationConfig(
            bundle=company.bundle(tmp_path),
            backend="halo",
            scenario_ids=[key],
            model="scripted",
            base_url="http://localhost:8000/v1",
            output_dir=tmp_path / "results",
        ),
        bundle,
    )
    worker = RunRecorder.open(run.directory)
    worker.start(key)
    query = {"run": run.directory.relative_to(tmp_path).as_posix()}
    initial = recipient.get("/evaluations", params=query).text
    assert "0 / 1 graded" in initial
    assert initial.count('hx-trigger="every 2s"') == 1
    assert 'hx-target="#evaluation-progress"' in initial
    assert 'hx-select="#evaluation-progress"' in initial
    with open_episode(bundle, key) as episode:
        grade = asyncio.run(worker.grade(episode, ""))
        scored = grade.model_dump(mode="json")
    with pytest.raises(ValueError, match="assertion IDs"):
        worker.complete(scored | {"assertions": {"unrelated": False}, "score": 0})
    worker.complete(scored)
    detail_query = query | {"evidence": key}
    assert "Review assertion evidence" in local.get("/evaluations", params=query).text
    assert "Expected" in local.get("/evaluations", params=detail_query).text
    assert local.get("/activity").status_code == 404
    for app in (recipient, author):
        body = app.get("/evaluations", params=query).text
        assert "1 / 1 graded" in body and key in body and "Running" in body
        assert all(assertion in body for assertion in scored["assertions"])
    worker.finish()
    assert json.loads((run.directory / "results.json").read_bytes())["episodes"] == [
        scored
    ]
    for app in (recipient, author):
        body = app.get(
            "/evaluations",
            params=query,
            headers={"HX-Request": "true", "HX-Target": "evaluation-progress"},
        ).text
        assert "Completed" in body and f"{key} · Score {grade.score}" in body
        assert 'hx-trigger="every 2s"' not in body
        assert "Completed" in body.split('id="run-table"')[1]

    private = run.directory / "private" / f"{key}.json"
    evidence = json.loads(private.read_bytes())
    review = author.get("/evaluations", params=detail_query)
    assert review.headers["cache-control"] == "no-store"
    assert evidence["attempt_id"] in review.text and evidence["run_id"] in review.text
    assert "Expected" in review.text and "Observed" in review.text
    assert all(check in review.text for check in grade.assertions)
    assert any(grade.assertions.values()) and not all(grade.assertions.values())
    assert recipient.get("/evaluations", params=detail_query).status_code == 404
    assert (
        "Review assertion evidence"
        not in recipient.get("/evaluations", params=query).text
    )
    assert "Review assertion evidence" in author.get("/evaluations", params=query).text

    marker = "private-review-only"
    evidence["result"]["assertions"][0]["evidence"] = marker
    write_json(private, evidence)
    alias = run.directory / "linked.json"
    alias.symlink_to(private)
    assert marker in author.get("/evaluations", params=detail_query).text
    assert marker in local.get("/evaluations", params=detail_query).text
    for tab in ("traces", "overview", "compare", "reports", "runs"):
        for app in (author, recipient, local):
            page = app.get("/evaluations", params=query | {"tab": tab})
            assert page.status_code == 200
            assert marker not in page.text
    assert "Business Evals" in recipient.get("/").text
    assert "Agent World Studio" in author.get("/").text
    for app in (author, recipient, local):
        assert marker not in app.get("/evaluations", params=query).text
        for target in (private, alias):
            name = target.relative_to(tmp_path).as_posix()
            assert app.get("/download", params={"file": name}).status_code == 404
            assert marker not in app.get("/files", params={"file": name}).text
            assert name not in app.get("/evaluations", params={"artifacts": 1}).text
    write_json(private, evidence | {"attempt_id": evidence["run_id"]})
    invalid = author.get("/evaluations", params=detail_query).text
    assert "Invalid private grading evidence" in invalid and marker not in invalid
    private.unlink()
    assert "Missing grading evidence" in author.get("/evaluations", params=query).text
    assert (
        "Missing grading evidence"
        in author.get("/evaluations", params=detail_query).text
    )

    failed = RunRecorder.create(run.config, bundle)
    failed.start(key)
    failed.fail("ModelTimeout", key)
    with pytest.raises(ValueError, match="runner failure"):
        failed.finish()
    assert not (failed.directory / "results.json").exists()
    body = recipient.get(
        "/evaluations",
        params={"run": failed.directory.relative_to(tmp_path).as_posix()},
    ).text
    assert "Failed" in body and "ModelTimeout" in body and key in body
