"""Discoverable task for a published Studio collection."""

from pathlib import Path

from inspect_ai import Task, task

from agent_world_studio.evaluation.inspect_backend import studio_task
from agent_world_studio.models import ModelSettings
from agent_world_studio.publication.catalog import Catalog
from agent_world_studio.runtime.bundle import load_bundle


@task
def studio(
    company: str,
    max_turns: int = 6,
    timeout_seconds: int = 300,
    judge_settings: str | None = None,
) -> Task:
    root = Path(__file__).resolve().parent
    entry = Catalog.load(root).select(company)
    path = entry.bundle(root)
    bundle = load_bundle(path, expected_revision=entry.bundle_revision)
    return studio_task(
        bundle,
        path,
        bundle.manifest.scenario_ids,
        output_dir=root / "results",
        company=entry.id,
        max_turns=max_turns,
        timeout_seconds=timeout_seconds,
        judge_settings=ModelSettings.model_validate_json(judge_settings)
        if judge_settings
        else None,
    )
