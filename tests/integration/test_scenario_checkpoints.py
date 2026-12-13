"""Generation should retain completed work and keep its output independent of scheduling."""

import asyncio
import json
import tomllib
from pathlib import Path

import pytest
import tomli_w
from scenario_fixtures import FixtureGenerator

from agent_world_studio import generate_scenarios, load_bundle
from agent_world_studio.generation.state.records import ScenarioContent
from agent_world_studio.llm.client import GenerationError

pytestmark = pytest.mark.provider


@pytest.fixture
def workflow(reviewed_task_world, reviewed_task_plans, tmp_path):
    source = Path(__file__).parents[2] / "configs/examples/example.toml"
    config = tomllib.loads(source.read_text())
    config["scenarios"] = {"variants_per_plan": 2, "max_concurrency": 1}
    path = tmp_path / "workflow.toml"
    path.write_text(tomli_w.dumps(config))
    return dict(
        world_path=reviewed_task_world, plans_path=reviewed_task_plans, config=path
    )


def test_resume_only_matching_work_after_interruption(
    workflow, tmp_path, generated_bundle
):
    class Model(FixtureGenerator):
        attempts = 0

        async def generate(self, *, response_model, **kwargs):
            if response_model is ScenarioContent:
                self.attempts += 1
                if self.attempts == 3:
                    raise GenerationError("offline")
            return await super().generate(response_model=response_model, **kwargs)

    model = Model()
    checkpoints = tmp_path / "saved"

    def build(name):
        return asyncio.run(
            generate_scenarios(
                **workflow,
                checkpoint_dir=checkpoints,
                output_dir=tmp_path / name,
                generator=model,
            )
        )

    with pytest.raises(GenerationError, match="offline"):
        build("interrupted")
    assert not (tmp_path / "interrupted/manifest.json").exists()
    assert len(list((checkpoints / "private").glob("*.json"))) == 2
    resumed = load_bundle(build("resumed"))
    assert model.attempts == 7
    serial = load_bundle(generated_bundle)
    assert serial.manifest.scenario_ids == resumed.manifest.scenario_ids
    for key in serial.manifest.scenario_ids:
        actual, expected = resumed.scenario(key), serial.scenario(key)
        assert actual.scenario == expected.scenario
        assert [(r.case, r.score) for r in actual.validation_report.replays] == [
            (r.case, r.score) for r in expected.validation_report.replays
        ]
    assert load_bundle(build("reused")).manifest == resumed.manifest
    assert model.attempts == 7

    original = workflow["config"].read_text()
    changed = tomllib.loads(original)
    changed["scenarios"]["seed"] = 15
    workflow["config"].write_text(tomli_w.dumps(changed))
    with pytest.raises(ValueError, match="checkpoint inputs differ"):
        build("changed")
    workflow["config"].write_text(original)
    path = next((checkpoints / "private").glob("*.json"))
    data = json.loads(path.read_bytes())
    data["data"]["result"]["task"]["instruction"] = "tampered"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Damaged scenario checkpoint"):
        build("tampered")
    assert model.attempts == 7


def test_free_worker_starts_next_case_while_first_is_still_waiting(workflow, tmp_path):
    config = tomllib.loads(workflow["config"].read_text())
    config["scenarios"].update(
        max_concurrency=2, max_provider_concurrency=1, max_replay_concurrency=1
    )
    workflow["config"].write_text(tomli_w.dumps(config))

    class DelayedFirst(FixtureGenerator):
        started = 0
        third = asyncio.Event()

        async def generate(self, *, response_model, **kwargs):
            if response_model is ScenarioContent:
                self.started += 1
                if self.started == 1:
                    await asyncio.wait_for(self.third.wait(), 5)
                elif self.started == 3:
                    self.third.set()
            return await super().generate(response_model=response_model, **kwargs)

    model = DelayedFirst()
    bundle = load_bundle(
        asyncio.run(
            generate_scenarios(
                **workflow, output_dir=tmp_path / "parallel", generator=model
            )
        )
    )
    assert model.started == bundle.report.accepted == 6
    assert bundle.manifest.scenario_ids == sorted(bundle.manifest.scenario_ids)


def test_budget_stop_drains_and_checkpoints_other_worker(workflow, tmp_path):
    from agent_world_studio.llm.budget import BudgetError

    config = tomllib.loads(workflow["config"].read_text())
    config["scenarios"].update(max_concurrency=2)
    workflow["config"].write_text(tomli_w.dumps(config))
    stopped = asyncio.Event()

    class Exhausted(FixtureGenerator):
        started = 0

        async def generate(self, *, response_model, **kwargs):
            if response_model is ScenarioContent:
                self.started += 1
                if self.started == 1:
                    await asyncio.wait_for(stopped.wait(), 5)
                else:
                    stopped.set()
                    raise BudgetError("No remaining request allowance")
            return await super().generate(response_model=response_model, **kwargs)

    model = Exhausted()
    partial = tmp_path / "partial"
    checkpoints = tmp_path / "saved"
    with pytest.raises(BudgetError, match="remaining request"):
        asyncio.run(
            generate_scenarios(
                **workflow,
                checkpoint_dir=checkpoints,
                output_dir=partial,
                generator=model,
            )
        )
    assert model.started == 2
    assert not (partial / "manifest.json").exists()
    assert len(list((checkpoints / "private").glob("*.json"))) == 1
    report = json.loads((partial / "validation_report.json").read_bytes())
    assert (report["status"], report["accepted"], report["rejected"]) == (
        "failed",
        1,
        0,
    )
