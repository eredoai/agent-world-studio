"""Check the trusted metadata boundary independently of the native launchers."""

import json
from types import SimpleNamespace

import pytest

from agent_world_studio.evaluation.config import EvaluationConfig
from agent_world_studio.evaluation.environment import Sampling
from agent_world_studio.evaluation.recording import RunRecorder
from agent_world_studio.evaluation.results import SavedConfig, ScoredEpisode
from agent_world_studio.runtime.bundle import load_bundle


@pytest.mark.provider
def test_recorded_sampling_excludes_credentials_and_checks_provider(
    generated_bundle, tmp_path, monkeypatch
):
    bundle = load_bundle(generated_bundle)
    key = bundle.manifest.scenario_ids[0]
    monkeypatch.setenv("EVAL_API_KEY", "private-key")
    options = SimpleNamespace(
        temperature=0.25,
        top_p=0.9,
        seed=12,
        max_tokens=123,
        extra_headers={"Authorization": "Bearer private-key"},
    )
    run = RunRecorder.create(
        EvaluationConfig(
            bundle=generated_bundle,
            scenario_ids=[key],
            backend="inspect-ai",
            base_url="http://localhost:8000/v1",
            model="scripted",
            output_dir=tmp_path,
        ),
        bundle,
        sampling=Sampling.model_validate(options, from_attributes=True),
        limits={"max_turns": 4, "timeout_seconds": 32.5, "max_concurrency": 2},
    )
    raw = (run.directory / "config.json").read_text()
    assert "private-key" not in raw
    saved = json.loads(raw)
    assert saved["environment"]["runner"]["sampling"] == {
        "temperature": 0.25,
        "top_p": 0.9,
        "seed": 12,
        "max_tokens": 123,
    }
    assert saved["max_turns"] == 4 and saved["timeout_seconds"] == 32.5
    assert saved["max_concurrency"] == 2
    grade = ScoredEpisode(
        scenario_id=key,
        bundle_revision=bundle.manifest.bundle_revision,
        score=0,
        assertions=dict.fromkeys(run.config.assertion_ids[key], False),
        runtime_version=bundle.manifest.runtime_version,
        runtime_revision=run.config.runtime_revision,
        provider_versions={"automationbench": "wrong"},
    )
    with pytest.raises(ValueError, match="provider version"):
        grade.check_identity(RunRecorder.open(run.directory).config, key)
    del saved["environment"]
    assert SavedConfig.model_validate(saved).environment is None
