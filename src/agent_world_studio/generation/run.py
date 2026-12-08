"""Generate a reviewed world, task plans, and a portable scenario bundle."""

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

from ..artifacts import write_json, write_text
from ..config import parse_workflow_config
from ..llm.client import StructuredGenerator
from ..pipeline import generate_world
from ..runtime.world import approve_world_permissions, load_world
from .state import generate_scenarios
from .tasks import generate_tasks
from .world.company import company_id


class PermissionReviewRequired(ValueError):
    """The world is ready for separate review and task planning has not started."""


def _prompt_for_review(world: Path, revision: str) -> str | None:
    print(
        f"Domain write permissions: {world / 'domain_model.json'}\n"
        f"Tool catalog: {world / 'tools.json'}\n"
        f"World revision: {revision}\n"
        "Enter the reviewed revision to continue, or leave blank for separate review.",
        file=sys.stderr,
        flush=True,
    )
    return sys.stdin.readline().strip() or None


def generate(
    *,
    config: str | Path,
    review_permissions: bool | Callable[[Path, str], str | None] | None = None,
    output_dir: str | Path | None = None,
    generator: StructuredGenerator | None = None,
) -> Path:
    """Generate a world, approve its runtime revision, and publish the scenario bundle.

    By default, follow run.review_permissions in the TOML. True prompts on stdin,
    False approves automatically, and a callback receives the world path and revision.
    A blank response or a callback returning None saves the world for separate review.
    """
    config_path = Path(config)
    source = config_path.read_bytes()
    workflow = parse_workflow_config(source)
    settings = workflow.world_config()
    if review_permissions is None:
        review_permissions = settings.run.review_permissions
    if review_permissions is True:
        review_permissions = _prompt_for_review
    if settings.run.until != "runtime":
        raise ValueError('Generating a scenario bundle requires run.until = "runtime"')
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
            stage = "permission_review"
            revision = load_world(world).manifest.world_revision
            if review_permissions is not False:
                write_json(
                    status_path,
                    {"stage": stage, "status": "awaiting_review", "revision": revision},
                )
                reviewed = review_permissions(world, revision)
                if reviewed is None:
                    raise PermissionReviewRequired(
                        f"World saved for separate permission review: {world}"
                    )
                if reviewed != revision:
                    raise ValueError(
                        "The submitted revision differs from the world presented for review"
                    )
            approve_world_permissions(world, revision)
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
    except PermissionReviewRequired:
        raise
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
