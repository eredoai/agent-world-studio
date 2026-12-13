import asyncio
from io import StringIO

import pytest

from agent_world_studio import load_bundle
from agent_world_studio.evaluation.config import EvaluationConfig
from agent_world_studio.evaluation.evidence import read_private_grade
from agent_world_studio.evaluation.recording import RunRecorder
from agent_world_studio.evaluation.resume import resume_attempts
from agent_world_studio.evaluation.run import evaluate
from agent_world_studio.runtime.episode import open_episode

pytestmark = pytest.mark.provider


def test_resume_keeps_only_completed_attempts_in_original_order(
    generated_bundle, tmp_path
):
    bundle = load_bundle(generated_bundle)
    first, second = bundle.manifest.scenario_ids[:2]
    config = EvaluationConfig(
        bundle=generated_bundle,
        backend="inspect-ai",
        model="scripted",
        base_url="http://localhost:8000/v1",
        output_dir=tmp_path,
        scenario_ids=[first, second],
    )

    def complete(run, key):
        run.start(key)
        with open_episode(bundle, key) as episode:
            grade = asyncio.run(run.grade(episode, ""))
        run.complete(grade)
        return read_private_grade(run.directory, run.config, grade)

    original = RunRecorder.create(config, bundle)
    earlier = complete(original, second)
    original.start(first)
    original.fail("GradeInterrupted", first)

    changed = config.model_copy(update={"model": "other"})
    with pytest.raises(ValueError, match="different evaluation inputs"):
        evaluate(changed, resume_from=original.directory)

    resumed = RunRecorder.create(config, bundle)
    assert resume_attempts(resumed, original.directory) == [first]
    assert not (resumed.directory / "progress" / f"{first}.start.json").exists()
    assert not (resumed.directory / "results.json").exists()
    current = complete(resumed, first)
    assert current.run_id == earlier.run_id
    assert current.attempt_id != earlier.attempt_id
    # A crash after the last grade but before final publication needs no solver.
    log = StringIO()
    result = evaluate(config, resume_from=resumed.directory, progress=log)
    assert "Evaluation finished" in log.getvalue()
    assert "2/2 graded | 0 passed | 2 incorrect" in log.getvalue()
    assert "0/2 graded" not in log.getvalue()
    final = RunRecorder.open(result["directory"])
    assert final.config.resumed_from == resumed.directory
    assert [(s["scenario_id"], s["score"]) for s in result["episodes"]] == [
        (first, 0),
        (second, 0),
    ]
    episodes = final.finish().episodes
    assert read_private_grade(final.directory, final.config, episodes[1]) == earlier
    assert read_private_grade(final.directory, final.config, episodes[0]) == current
    assert not (original.directory / "results.json").exists()
    with pytest.raises(ValueError, match="completed evaluation"):
        evaluate(config, resume_from=final.directory)

    (original.directory / "private" / f"{second}.json").unlink()
    with pytest.raises(ValueError, match="Incomplete private evidence"):
        evaluate(config, resume_from=original.directory)
