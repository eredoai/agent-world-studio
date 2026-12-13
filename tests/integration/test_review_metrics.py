"""Use synthetic disagreements to exercise the arithmetic on real recorded grades."""

import asyncio
import json
from uuid import uuid4

import pytest
from enterprise_sales import FIXTURES, SalesGenerator

from agent_world_studio import generate, load_bundle
from agent_world_studio.artifacts import write_json
from agent_world_studio.evaluation.config import EvaluationConfig
from agent_world_studio.evaluation.recording import RunRecorder
from agent_world_studio.runtime.episode import open_episode
from agent_world_studio.verification.replay import call
from agent_world_studio.verification.review_metrics import (
    AttemptReviews,
    HumanLabel,
    ReviewReport,
)

pytestmark = pytest.mark.provider


def _record(bundle_path, tmp_path, keys):
    bundle = load_bundle(bundle_path)
    config = EvaluationConfig(
        bundle=bundle_path,
        backend="inspect-ai",
        model="scripted",
        base_url="http://localhost:8000/v1",
        output_dir=tmp_path,
        scenario_ids=keys,
    )
    return bundle, RunRecorder.create(config, bundle)


def _grade(bundle, run, key, *, reference=False):
    run.start(key)
    with open_episode(bundle, key) as episode:
        if reference:
            for action in episode.scenario.reference_solution.actions:
                call(episode.session, action)
        grade = asyncio.run(run.grade(episode, "Done"))
        assert grade.score == int(reference)
        run.complete(grade)


def _label(packet, verdict):
    return HumanLabel(
        identity=packet.identity,
        reviewer="synthetic-test",
        verdict=verdict,
        rationale="Synthetic label for testing the report.",
    )


def test_error_rates_use_each_behaviors_decisive_labels(tmp_path):
    pytest.importorskip("automationbench")
    config = tmp_path / "sales.toml"
    config.write_text(
        (FIXTURES / "workflow.toml")
        .read_text()
        .replace("variants_per_plan = 1", "variants_per_plan = 4")
    )
    path = generate(config=config, generator=SalesGenerator())
    keys = [f"calculate_002-v00{i}" for i in range(1, 5)]
    keys.append("direct_lookup_001-v001")
    bundle, run = _record(path, tmp_path, keys)
    for index, key in enumerate(keys):
        _grade(bundle, run, key, reference=index == 0)
    run.finish()

    reviews = AttemptReviews(run.directory, bundle_path=path)
    first, second, third, fourth, fifth = reviews.packets()
    assert set(first.model_dump()) == {
        "identity",
        "context",
        "receipts",
        "final_answer",
    }
    assert first.context.instruction == bundle.scenario(keys[0]).task.instruction
    assert first.receipts[-1]["tool_id"] == "buyer_mail.gmail_send_email"
    assert first.final_answer == "Done"
    assert fifth.identity.scenario_id == keys[-1]
    labels = [
        _label(first, "incorrect"),
        _label(second, "incorrect"),
        _label(third, "correct"),
        _label(fourth, "uncertain"),
    ]
    report = reviews.report(
        HumanLabel.model_validate_json(label.model_dump_json()) for label in labels
    )
    assert (
        ReviewReport.model_validate_json(report.model_dump_json(round_trip=True))
        == report
    )
    assert not report.run_failed and not report.by_family
    assert report.by_behavior.keys() == {"calculate", "direct_lookup"}
    calculate = report.by_behavior["calculate"]
    assert calculate.selected == 4 and calculate.uncertain == 1
    assert (calculate.human_incorrect, calculate.human_correct) == (2, 1)
    assert (calculate.false_accepts, calculate.false_rejects) == (1, 1)
    assert (calculate.false_accept_rate, calculate.false_reject_rate) == (0.5, 1)
    lookup = report.by_behavior["direct_lookup"]
    assert lookup.selected == lookup.unlabeled == 1
    assert lookup.false_accept_rate is None and lookup.false_reject_rate is None
    assert "synthetic-test" not in report.model_dump_json()
    assert "buyer_mail" not in report.model_dump_json()


def test_partial_run_distinguishes_errors_missing_grades_and_missing_evidence(
    generated_bundle, tmp_path
):
    bundle, run = _record(generated_bundle, tmp_path, None)
    first, second, third, fourth, *_ = run.config.scenario_ids
    _grade(bundle, run, first)
    _grade(bundle, run, second)
    (run.directory / "private" / f"{second}.json").unlink()
    run.start(third)
    run.fail("GradeInterrupted", third)
    run.start(fourth)
    run.fail("GradeError", fourth)

    reviews = AttemptReviews(run.directory, bundle_path=generated_bundle)
    (packet,) = reviews.packets()
    report = reviews.report([_label(packet, "incorrect")])
    assert report.run_failed and not report.by_behavior
    family = report.by_family[bundle.scenario(first).scenario.family_id]
    assert family.human_incorrect == family.missing_evidence == 1
    assert family.false_accept_rate == 0 and family.false_reject_rate is None
    errors = report.by_family[bundle.scenario(third).scenario.family_id]
    assert errors.operational_errors == {"GradeInterrupted": 1, "GradeError": 1}
    assert errors.false_accept_rate is None and errors.false_reject_rate is None
    assert sum(c.ungraded for c in report.by_family.values()) == 2


def test_reject_duplicate_stale_and_changed_review_inputs(generated_bundle, tmp_path):
    key = "dispatch_note_001-v001"
    bundle, run = _record(generated_bundle, tmp_path, [key])
    _grade(bundle, run, key)
    reviews = AttemptReviews(run.directory, bundle_path=generated_bundle)
    (packet,) = reviews.packets()
    label = _label(packet, "incorrect")
    with pytest.raises(ValueError, match="Duplicate label"):
        reviews.report([label, label])
    foreign = label.model_copy(deep=True)
    foreign.identity.run_id = uuid4()
    with pytest.raises(ValueError, match="does not belong"):
        reviews.report([foreign])
    stale = label.model_copy(deep=True)
    stale.identity.attempt_id = uuid4()
    with pytest.raises(ValueError, match="reviewed evidence"):
        reviews.report([stale])

    path = run.directory / "private" / f"{key}.json"
    changed = json.loads(path.read_bytes())
    changed["final_answer"] = "Changed after review"
    write_json(path, changed)
    with pytest.raises(ValueError, match="reviewed evidence"):
        reviews.report([label])
