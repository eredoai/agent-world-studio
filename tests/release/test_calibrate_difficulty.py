"""Exercise holdout aggregation with real grades from recorded Atlas scenarios."""

import asyncio
import json

import pytest
from calibrate_difficulty import Holdout, calibration_report

from agent_world_studio import load_bundle
from agent_world_studio.artifacts import write_json
from agent_world_studio.evaluation.config import EvaluationConfig
from agent_world_studio.evaluation.environment import Sampling
from agent_world_studio.evaluation.recording import RunRecorder
from agent_world_studio.runtime.episode import open_episode
from agent_world_studio.verification.replay import call

pytestmark = pytest.mark.provider


@pytest.fixture
def atlas(generated_bundle, tmp_path):
    bundle = load_bundle(generated_bundle)
    holdout = Holdout(
        company=bundle.world.company.company_id,
        bundle_revision=bundle.manifest.bundle_revision,
        scenario_ids=bundle.manifest.scenario_ids[:4],
        minimum_cases=2,
    )

    def record(*, model="scripted", temperature=0, passed=(), interrupted=False):
        config = EvaluationConfig(
            bundle=generated_bundle,
            backend="inspect-ai",
            model=model,
            base_url="http://localhost:8000/v1",
            output_dir=tmp_path,
        )
        run = RunRecorder.create(
            config, bundle, sampling=Sampling(temperature=temperature)
        )
        for i, key in enumerate(run.config.scenario_ids):
            run.start(key)
            if interrupted and i == 2:
                run.fail("GradeInterrupted", key)
                break
            with open_episode(bundle, key) as episode:
                if i in passed:
                    for action in episode.scenario.reference_solution.actions:
                        call(episode.session, action)
                score = asyncio.run(run.grade(episode, "private-answer"))
                assert score.score == int(i in passed)
                run.complete(score)
        if not interrupted:
            run.finish()
        return run.directory

    return generated_bundle, holdout, record


def test_holdout_uses_only_selected_attempts_and_separates_settings(atlas):
    path, holdout, record = atlas
    runs = [
        record(passed=[0, 2, 4, 5]),
        record(passed=[0, 1]),
        record(model="another-solver"),
        record(temperature=0.5),
    ]
    report = calibration_report(path, holdout, runs)
    assert "private-answer" not in json.dumps(report)
    assert "localhost" not in json.dumps(report)
    primary, other, changed = report["groups"]
    assert len(primary["runs"]) == 2
    assert primary["comparison_settings_sha256"] == other["comparison_settings_sha256"]
    assert (
        primary["comparison_settings_sha256"] != changed["comparison_settings_sha256"]
    )
    assert other["solver"] == "another-solver"
    assert primary["targets_with_rates"] == ["easy", "medium"]
    features = primary["by_feature"]
    assert features["target"]["medium"]["success_rate"] == 0.75
    assert features["target"]["easy"]["success_rate"] == 0.25
    assert features["target"]["easy"]["graded_cases"] == 2
    assert features["target"]["easy"]["graded"] == 4
    assert features["systems"]["2"]["success_rate"] == 0.5
    assert features["unbound_domain_rows"]["1"]["cases"] == 2
    assert other["by_feature"]["target"]["medium"]["success_rate"] == 0


def test_holdout_excludes_incomplete_and_insufficient_groups(atlas):
    path, holdout, record = atlas
    interrupted = record(interrupted=True)
    key = holdout.scenario_ids[0]
    (interrupted / "private" / f"{key}.json").unlink()
    (group,) = calibration_report(path, holdout, [interrupted])["groups"]
    assert set(group["runs"].values()) == {"failed"}
    assert group["targets_with_rates"] == []
    targets = group["by_feature"]["target"]
    assert targets["medium"]["missing_evidence"] == 1
    assert targets["easy"]["operational_error"] == targets["easy"]["ungraded"] == 1
    assert targets["easy"]["graded"] == 0
    assert targets["medium"]["success_rate"] is None
    assert targets["medium"]["issues"] == ["incomplete_attempts", "insufficient_cases"]

    holdout.minimum_cases = 3
    (group,) = calibration_report(path, holdout, [record(), record()])["groups"]
    row = group["by_feature"]["target"]["easy"]
    assert row["graded"] == 4 and row["graded_cases"] == 2
    assert row["issues"] == ["insufficient_cases"] and row["success_rate"] is None


def test_holdout_rejects_wrong_bundle_duplicate_runs_and_wrong_grade_identity(atlas):
    path, holdout, record = atlas
    run = record()
    with pytest.raises(ValueError, match="logical run"):
        calibration_report(path, holdout, [run, run])
    foreign = holdout.model_copy(update={"bundle_revision": "0" * 64})
    with pytest.raises(ValueError, match="declared holdout"):
        calibration_report(path, foreign, [run])
    grade_path = run / "private" / f"{holdout.scenario_ids[0]}.json"
    grade = json.loads(grade_path.read_bytes())
    grade["attempt_id"] = grade["run_id"]
    write_json(grade_path, grade)
    with pytest.raises(ValueError, match="Private diagnostics disagree"):
        calibration_report(path, holdout, [run])
