"""Generate a world, task plans, and a portable scenario bundle."""

import asyncio
from pathlib import Path

from ..artifacts import write_json, write_text
from ..config import parse_workflow_config
from ..llm.client import StructuredGenerator
from ..pipeline import generate_world
from .state import generate_scenarios
from .tasks import generate_tasks
from .world.company import company_id


def generate(
    *,
    config: str | Path,
    output_dir: str | Path | None = None,
    generator: StructuredGenerator | None = None,
) -> Path:
    """Generate a runtime-validated world and publish its plans and scenarios."""
    config_path = Path(config)
    source = config_path.read_bytes()
    workflow = parse_workflow_config(source)
    settings = workflow.world_config()
    if output_dir is not None:
        destination = Path(output_dir)
    elif workflow.bundle is not None:
        destination = workflow.bundle_path(config_path)
    else:
        destination = Path("outputs/bundles") / company_id(settings.business.name)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Bundle destination already exists: {destination}")
    destination = destination.resolve()
    run = destination.with_name(destination.name + ".run")
    run.mkdir(parents=True, exist_ok=False)
    snapshot = run / "config.toml"
    status_path = run / "generation_status.json"
    stage = "world"
    try:
        write_json(status_path, {"stage": stage, "status": "running"})
        write_text(snapshot, source.decode("utf-8"))
        with asyncio.Runner() as runner:
            world = runner.run(
                generate_world(
                    config=snapshot, output_dir=run / "world", generator=generator
                )
            )
            stage = "task_plans"
            write_json(status_path, {"stage": stage, "status": "running"})
            plans = runner.run(
                generate_tasks(
                    config=snapshot,
                    world_path=world,
                    output_dir=run / "task_plans",
                    generator=generator,
                )
            )
            stage = "scenarios"
            write_json(status_path, {"stage": stage, "status": "running"})
            bundle = runner.run(
                generate_scenarios(
                    config=snapshot,
                    world_path=world,
                    plans_path=plans,
                    output_dir=destination,
                    generator=generator,
                )
            )
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as error:
        write_json(
            status_path,
            {
                "stage": stage,
                "status": "failed",
                "error": str(error) or type(error).__name__,
            },
        )
        raise
    write_json(status_path, {"stage": stage, "status": "succeeded"})
    return bundle
