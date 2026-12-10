"""A combined generation run can read and archive a workflow-relative catalog."""

import tomllib

import pytest
import tomli_w

from enterprise_sales import FIXTURES, SalesGenerator
from agent_world_studio import generate, load_bundle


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
