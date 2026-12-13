"""Generate and publish validated scenario bundles from immutable worlds and plans."""

from contextlib import AsyncExitStack, nullcontext
from pathlib import Path

from ...config import parse_workflow_config
from ...llm.budget import model_client
from ...llm.client import OpenAICompatibleGenerator, StructuredGenerator
from ...runtime.bundle_writer import begin_bundle
from ..progress import StageProgress, generation_stage
from .batch import generate_batch


async def generate_scenarios(
    *,
    world_path: str | Path | None = None,
    plans_path: str | Path | None = None,
    config: str | Path,
    output_dir: str | Path | None = None,
    bundle_name: str | None = None,
    checkpoint_dir: str | Path | None = None,
    generator: StructuredGenerator | None = None,
    progress: StageProgress = nullcontext,
) -> Path:
    """Materialize variants, replay positive/negative cases, and publish accepted scenarios."""
    if output_dir is not None and bundle_name is not None:
        raise ValueError("Specify either output_dir or bundle_name")
    async with AsyncExitStack() as stack:
        summary = stack.enter_context(
            generation_stage(progress, "generating scenarios")
        )
        with progress("preparing the scenario bundle"):
            config_path = Path(config)
            workflow = parse_workflow_config(config_path.read_bytes())
            settings = workflow.world_config()
            if generator is None:
                client = await stack.enter_async_context(
                    model_client(settings.generation.budget_file, "generation")
                )
                generator = OpenAICompatibleGenerator(client)
            elif settings.generation.budget_file:
                raise ValueError(
                    "Cannot enforce a spending budget with a custom generator"
                )
            layout = workflow.layout(config_path)
            source_world = Path(world_path) if world_path is not None else layout.world
            source_plans = (
                Path(plans_path) if plans_path is not None else layout.task_plans
            )
            destination = (
                Path(output_dir)
                if output_dir is not None
                else layout.bundle(bundle_name)
            )
            checkpoints = (
                Path(checkpoint_dir).resolve() if checkpoint_dir is not None else None
            )
            if checkpoints is not None and any(
                checkpoints.is_relative_to(folder.resolve())
                or folder.resolve().is_relative_to(checkpoints)
                for folder in (source_world, source_plans, destination)
            ):
                raise ValueError(
                    "Checkpoints need a separate directory outside world, plans and bundle"
                )
            root = begin_bundle(
                world_path=source_world,
                plans_path=source_plans,
                output_dir=destination,
            )
        summary.counts = await generate_batch(
            settings, root, generator, progress, source_world, checkpoints
        )
        return root
