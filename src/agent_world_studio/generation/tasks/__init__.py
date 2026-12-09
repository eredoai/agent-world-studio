"""Task planning and offline validation of saved plans."""

from typing import TYPE_CHECKING
from pathlib import Path

from .validation import validate_tasks

if TYPE_CHECKING:
    from ...llm.client import StructuredGenerator


async def generate_tasks(
    *,
    world_path: str | Path | None = None,
    config: str | Path,
    output_dir: str | Path | None = None,
    generator: "StructuredGenerator | None" = None,
) -> Path:
    from .generate import generate_tasks as run

    return await run(
        world_path=world_path, config=config, output_dir=output_dir, generator=generator
    )


__all__ = ["generate_tasks", "validate_tasks"]
