"""Stage accepted cases and publish the fully checked inventory atomically."""

import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from ..artifacts import artifact_revision, check_new_output, write_json, write_text
from ..bundle_manifest import BundleManifest
from ..generation.tasks.storage import load_task_plans, validate_tasks
from ..scenarios import BundleValidationReport, ScenarioArtifacts
from ..task_plans import TaskPlanManifest
from .bundle import (
    _inside,
    _inventory,
    _load_contents,
    _scenario_ids,
    containing_bundle,
)
from .world import load_world


def begin_bundle(*, world_path: Path, plans_path: Path, output_dir: Path) -> Path:
    world_path, plans_path = Path(world_path), Path(plans_path)
    world = load_world(world_path)
    _, plans = load_task_plans(world, plans_path)
    inputs = [containing_bundle(path) or path for path in (world_path, plans_path)]
    root = check_new_output(output_dir, inputs)
    for source, folder, hashes in (
        (world_path, "world", world.manifest.artifact_hashes),
        (plans_path, "task_plans", plans.artifact_hashes),
    ):
        destination = root / folder
        destination.mkdir()
        for name in [*hashes, "manifest.json"]:
            target = _inside(destination, name)
            target.parent.mkdir(exist_ok=True, parents=True)
            copyfile(_inside(source, name), target)
    validate_tasks(world_path=root / "world", plans_path=root / "task_plans")
    (root / "scenarios").mkdir()
    return root


def write_scenario(root: Path, artifacts: ScenarioArtifacts) -> None:
    destination = root / "scenarios" / artifacts.scenario.id
    if destination.exists():
        raise ValueError(f"Duplicate scenario ID {destination.name!r}")
    with TemporaryDirectory(dir=root) as temp:
        folder = Path(temp) / artifacts.scenario.id
        rows = folder / "seed_data" / "domain"
        apps = folder / "seed_data" / "applications"
        rows.mkdir(parents=True)
        apps.mkdir()
        for entity, records in artifacts.domain_rows.items():
            path = _inside(rows, f"{entity}.jsonl")
            write_text(
                path,
                "".join(
                    json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
                    for row in records
                ),
            )
        write_json(apps / "provider.json", artifacts.provider_seed)
        write_json(folder / "seed_data" / "references.json", artifacts.references)
        for filename, model in (
            ("scenario", artifacts.scenario),
            ("task", artifacts.task),
            ("verifier", artifacts.verifier),
            ("reference_solution", artifacts.reference_solution),
            ("validation_report", artifacts.validation_report),
        ):
            write_json(folder / f"{filename}.json", model)
        folder.rename(destination)


def write_bundle_progress(root: Path, report: BundleValidationReport) -> None:
    # Controls and review digests grow with every case. Write them once in the final
    # report and keep the running progress snapshot small.
    write_json(
        root / "validation_report.json",
        report.model_dump(
            mode="json",
            exclude={"generation": {"authoring"}, "revalidation": {"review_digests"}},
        ),
    )


def publish_bundle(root: Path, report: BundleValidationReport) -> Path:
    if (root / "manifest.json").exists():
        raise FileExistsError("Bundle already published")
    if report.status != "passed" or report.published_count < 1:
        raise ValueError("Only a passed scenario collection can be published")
    write_json(root / "validation_report.json", report)
    world = load_world(root / "world")
    plans = TaskPlanManifest.model_validate_json(
        (root / "task_plans/manifest.json").read_bytes()
    )
    files = _inventory(root)
    manifest = BundleManifest(
        world_revision=world.manifest.world_revision,
        provider_versions=world.manifest.provider_versions,
        runtime_version=world.manifest.runtime_version,
        task_plans_revision=plans.task_plans_revision,
        scenario_ids=_scenario_ids(root),
        artifact_hashes=files,
        bundle_revision=artifact_revision(files),
    )
    _load_contents(root, manifest)
    write_json(root / "manifest.json", manifest)
    return root
