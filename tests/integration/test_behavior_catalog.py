"""A combined generation run can read and archive a workflow-relative catalog."""

import json
import tomllib

import pytest
import tomli_w

from enterprise_sales import FIXTURES, SalesGenerator
from agent_world_studio import generate, load_bundle, validate_tasks
from agent_world_studio.artifacts import artifact_revision, hash_file, write_json
from agent_world_studio.publication.replay import release_coverage
from agent_world_studio.task_plans import TaskPlanReport


@pytest.mark.provider
def test_generate_snapshots_custom_behavior_catalog(tmp_path):
    pytest.importorskip("automationbench")
    inputs = tmp_path / "workflows"
    inputs.mkdir()
    catalog = tmp_path / "guidance.md"
    guidance = "Report the selected opportunity field by email."
    catalog.write_text(f"## direct_lookup\n\n{guidance}\n")
    settings = tomllib.loads((FIXTURES / "workflow.toml").read_text())
    settings["tasks"] = {
        "families": 1,
        "plans_per_family": 1,
        "behavior_catalog": "../guidance.md",
        "behaviors": {"direct_lookup": {}},
    }
    workflow = inputs / "sales.toml"
    source = tomli_w.dumps(settings)
    workflow.write_text(source)

    class Generator(SalesGenerator):
        async def generate(self, *, response_model, user_prompt, **kwargs):
            if response_model.__name__ == "BehaviorProposal":
                assert guidance in user_prompt
                assert str(tmp_path) not in user_prompt
            return await super().generate(
                response_model=response_model, user_prompt=user_prompt, **kwargs
            )

    out = tmp_path / "output"
    bundle = load_bundle(
        generate(config=workflow, output_dir=out, generator=Generator())
    )
    assert bundle.report.published_by_behavior == {"direct_lookup": 1}
    snapshot = out / "generation/config.toml"
    saved = tomllib.loads(snapshot.read_text())
    assert (
        snapshot.parent / saved["tasks"]["behavior_catalog"]
    ).read_bytes() == catalog.read_bytes()
    assert workflow.read_text() == source


@pytest.mark.provider
def test_release_coverage_and_rehashed_quota_mismatch(tmp_path):
    pytest.importorskip("automationbench")
    path = generate(
        config=FIXTURES / "general.toml",
        output_dir=tmp_path,
        generator=SalesGenerator(),
    )
    bundle = load_bundle(path)
    plans = path / "task_plans"
    report_path = plans / "validation_report.json"
    report = TaskPlanReport.model_validate_json(report_path.read_bytes())
    coverage = release_coverage(report, bundle.report)
    assert coverage["plans"]["behavior_quotas"]["summarize"] == {
        "requested": 1,
        "accepted": 1,
        "proposed": 1,
        "shortfall": 0,
    }
    assert coverage["scenarios"]["published_by_behavior"] == {
        "summarize": 1,
        "execute_dependent_steps": 1,
    }
    assert coverage["scenarios"]["published"] == 2
    report.coverage["behavior_quotas"]["summarize"]["proposed"] = 2
    write_json(report_path, report)
    manifest_path = plans / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["artifact_hashes"]["validation_report.json"] = hash_file(report_path)
    manifest["task_plans_revision"] = artifact_revision(manifest["artifact_hashes"])
    write_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="coverage disagree"):
        validate_tasks(world_path=path / "world", plans_path=plans)
