"""Exercise the real publisher and locked launchers with recorded sales responses."""

import json
import subprocess
from pathlib import Path

import pytest
from enterprise_sales import FIXTURES, SalesGenerator

from agent_world_studio import generate, load_bundle, revalidate_scenarios
from agent_world_studio.artifacts import (
    artifact_revision,
    digest_json,
    hash_file,
    write_json,
)
from agent_world_studio.publication.catalog import Catalog
from agent_world_studio.publication.publisher import publish
from agent_world_studio.verification.independent import Reviewer, review_scenario
from review_sales import _assess, _compare


def _bundle(root: Path, name: str) -> Path:
    config = root / f"{name}.toml"
    config.write_text(
        (FIXTURES / "general.toml").read_text().replace("Meridian Sales", name)
    )
    return generate(config=config, output_dir=root / name, generator=SalesGenerator())


def _launch(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["uv", "run", "--locked", "--offline", "python", "eval.py", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_release_replays_and_disambiguates_relocated_collection(tmp_path):
    bundles = [_bundle(tmp_path, name) for name in ("North", "South")]
    root = publish(bundles, tmp_path / "published", backends=["halo"])
    root = root.rename(tmp_path / "moved")
    report = json.loads((root / "replay_report.json").read_bytes())
    studio = root / "runtime/src/agent_world_studio"
    assert report["runtime_revision"] == artifact_revision(
        {p.relative_to(studio).as_posix(): hash_file(p) for p in studio.rglob("*.py")}
    )
    assert report["lockfile_sha256"] == hash_file(root / "uv.lock")
    assert set(report["companies"]) == {"north", "south"}
    key = "summarize_001-v001"
    for company in Catalog.load(root).companies:
        checks = report["companies"][company.id]
        assert checks["bundle_revision"] == company.bundle_revision
        assert set(checks["scenarios"]) == {key, "execute_dependent_steps_002-v001"}
        summary = checks["scenarios"][key]
        assert [(r["case"], r["score"]) for r in summary["controls"]] == [
            ("reference", 1),
            ("no_op", 0),
            ("wrong_outcome", 0),
        ]
        assert any(
            "Reused saved rubric decision" in line for line in summary["evidence"]
        )
        assert any(
            "Matched saved authoring decision" in line for line in summary["evidence"]
        )
        assert any(
            "Omitting linked_receipt" in line
            for line in checks["scenarios"]["execute_dependent_steps_002-v001"][
                "evidence"
            ]
        )

    ambiguous = _launch(
        root,
        "evaluate",
        "--task",
        key,
        "--model",
        "unused",
        "--endpoint",
        "http://127.0.0.1:1",
    )
    assert ambiguous.returncode == 1, ambiguous.stderr
    assert "Ambiguous task" in ambiguous.stderr and "--company" in ambiguous.stderr
    assert not ambiguous.stdout
    assert list((root / "results").iterdir()) == [root / "results/.gitkeep"]

    scoped = _launch(root, "--company", "north", "controls", "--task", key)
    assert scoped.returncode == 0, scoped.stderr
    assert f"north (tasks=1): {key}" in scoped.stderr
    result = json.loads(scoped.stdout)
    assert result["company"] == "north"
    assert list(result["controls"]) == [key]

    both = _launch(root, "controls")
    assert both.returncode == 0, both.stderr
    assert set(json.loads(both.stdout)) == {"north", "south"}
    assert all(f"{name} (tasks=2)" in both.stderr for name in ("north", "south"))

    manifest = root / "companies/north/bundle/manifest.json"
    write_json(
        manifest, json.loads(manifest.read_bytes()) | {"bundle_revision": "0" * 64}
    )
    wrong = _launch(root, "controls")
    assert wrong.returncode == 1 and "Unexpected bundle revision" in wrong.stderr


def test_publication_rejects_tampering_and_rehashed_replay_drift(tmp_path, capfd):
    bundle = _bundle(tmp_path, "North")
    destination = tmp_path / "published"
    path = bundle / "scenarios/execute_dependent_steps_002-v001/validation_report.json"
    report = json.loads(path.read_bytes())
    # Keep the negative score valid but falsify one preservation assertion.
    negative = next(r for r in report["replays"] if r["case"] == "wrong_outcome")
    preservation = next(
        a for a in negative["assertions"] if a["id"] == "unrelated_state"
    )
    assert preservation["passed"]
    preservation["passed"] = False
    write_json(path, report)
    with pytest.raises(ValueError, match="artifact hashes"):
        publish([bundle], destination, backends=["halo"])
    assert not destination.exists()

    manifest = bundle / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["artifact_hashes"][path.relative_to(bundle).as_posix()] = hash_file(path)
    data["bundle_revision"] = artifact_revision(data["artifact_hashes"])
    write_json(manifest, data)
    load_bundle(bundle)
    with pytest.raises(ValueError, match="Packaged runtime replay failed"):
        publish([bundle], destination, backends=["halo"])
    assert "Replay outcomes changed for north/" in capfd.readouterr().err
    assert not destination.exists()


def test_review_filtered_release_preserves_only_review_digest(tmp_path):
    source = _bundle(tmp_path, "North")
    bundle = load_bundle(source)
    key = "summarize_001-v001"
    reviews = tmp_path / "private"
    reviewer = Reviewer(kind="script", name="private-reviewer-47f91")
    decision = review_scenario(
        bundle.world,
        bundle.scenario(key),
        assess=_assess,
        assessor=reviewer,
        compare=_compare,
        comparator=reviewer,
        output_dir=reviews / key,
    )
    reviewed = revalidate_scenarios(
        bundle_path=source, require_reviews=reviews, output_dir=tmp_path / "reviewed"
    )
    root = publish([reviewed], tmp_path / "published", backends=["halo"])
    report = json.loads((root / "replay_report.json").read_bytes())["companies"][
        "north"
    ]
    assert set(report["scenarios"]) == {key}
    coverage = report["coverage"]["scenarios"]
    assert coverage["published"] == 1
    assert coverage["revalidation"]["review_digests"] == {
        key: digest_json(decision.model_dump(mode="json"))
    }
    released = root / "companies/north/bundle"
    assert set(load_bundle(released).manifest.scenario_ids) == {key}
    assert reviewer.name not in json.dumps(report)
    assert all(
        reviewer.name.encode() not in path.read_bytes()
        for path in released.rglob("*")
        if path.is_file()
    )
