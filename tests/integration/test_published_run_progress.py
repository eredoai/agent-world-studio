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
    assert "0 / 1 graded" in recipient.get("/evaluations", params=query).text
    with open_episode(bundle, key) as episode:
        grade = episode.grade()
        scored = episode.diagnostics(grade) | {"score": grade.score}
    with pytest.raises(ValueError, match="assertion IDs"):
        worker.complete(scored | {"assertions": {"unrelated": False}, "score": 0})
    worker.complete(scored)
    for app in (recipient, author):
        body = app.get("/evaluations", params=query).text
        assert "1 / 1 graded" in body and key in body and "Running" in body
        assert all(assertion in body for assertion in scored["assertions"])
    worker.finish()
    assert json.loads((run.directory / "results.json").read_bytes())["episodes"] == [
        scored
    ]
    for app in (recipient, author):
        body = app.get("/evaluations", params=query).text
        assert "Completed" in body and f"{key} · Score {grade.score}" in body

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
