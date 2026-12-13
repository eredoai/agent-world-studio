import asyncio
import shutil
from pathlib import Path

import pytest

from enterprise_sales import FIXTURES, SalesGenerator
from agent_world_studio import generate, generate_scenarios, load_bundle
from agent_world_studio.runtime.bundle_writer import begin_bundle, publish_bundle

pytestmark = pytest.mark.provider


@pytest.mark.parametrize("has_authored_data", [True, False])
def test_generate_from_a_packed_world_preserves_its_published_inventory(
    tmp_path: Path, has_authored_data: bool
):
    pytest.importorskip("automationbench")
    config = tmp_path / "sales.toml"
    shutil.copyfile(FIXTURES / "workflow.toml", config)
    generator = SalesGenerator()
    original = generate(config=config, generator=generator)

    source = original
    if not has_authored_data:
        # Older bundle inventories can omit shared company data.
        report = load_bundle(original).report
        source = tmp_path / "without-baseline"
        shutil.copytree(
            original,
            source,
            ignore=lambda path, _: (
                ["background.json", "manifest.json"] if Path(path) == original else []
            ),
        )
        publish_bundle(source, report)
    initial = load_bundle(source)
    with pytest.raises(ValueError, match="outside its input artifacts"):
        begin_bundle(
            world_path=source / "world",
            plans_path=source / "task_plans",
            output_dir=source / "outputs",
        )
    assert not (source / "outputs").exists()
    sibling = asyncio.run(
        generate_scenarios(
            config=config,
            world_path=source / "world",
            plans_path=source / "task_plans",
            output_dir=tmp_path / "sibling",
            generator=generator,
        )
    )
    assert generator.company_data_calls == (1 if has_authored_data else 2)
    assert load_bundle(source).manifest == initial.manifest
    assert load_bundle(sibling).background == load_bundle(original).background
