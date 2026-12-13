"""Read verified task plans and write completed planning artifacts."""

from hashlib import sha256
from pathlib import Path

from ...artifacts import artifact_revision, hash_file, write_json
from ...config import TaskSettings
from ...models import ModelSettings
from ...runtime.world import WorldDefinition, load_world
from ...task_plans import TaskPlanManifest, TaskPlanReport, TaskPlans
from .capabilities import PlanningContracts
from .coverage import behavior_quotas, behavior_slots, summarize
from .validation import check_plans


def require_runtime_validation(world: WorldDefinition) -> None:
    if world.manifest.status != "passed":
        raise ValueError("Task plans require a world that passed runtime validation")


def validate_tasks(*, world_path: str | Path, plans_path: str | Path) -> TaskPlans:
    plans, _ = load_task_plans(load_world(world_path), plans_path)
    return plans


def load_task_plans(
    world: WorldDefinition, plans_path: str | Path
) -> tuple[TaskPlans, TaskPlanManifest]:
    """Check the plan artifacts against one already verified world revision."""
    require_runtime_validation(world)
    root = Path(plans_path).resolve()
    manifest = TaskPlanManifest.model_validate_json(
        (root / "manifest.json").read_bytes()
    )
    if (manifest.world_id, manifest.world_revision) != (
        world.manifest.world_id,
        world.manifest.world_revision,
    ):
        raise ValueError("Task plans reference a different world revision")
    if set(manifest.artifact_hashes) != {"tasks.json", "validation_report.json"}:
        raise ValueError(
            "Task plan manifest must hash tasks.json and validation_report.json"
        )
    assets = {}
    for name, digest in manifest.artifact_hashes.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Task-plan artifact outside its bundle: {name}")
        data = path.read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError(f"Task plan artifact hash mismatch for {name}")
        assets[name] = data
    if artifact_revision(manifest.artifact_hashes) != manifest.task_plans_revision:
        raise ValueError("Task plan revision mismatch")
    plans = TaskPlans.model_validate_json(assets["tasks.json"])
    report = TaskPlanReport.model_validate_json(assets["validation_report.json"])
    total = sum(len(f.plans) for f in plans.families)
    if (
        report.status != "passed"
        or (report.world_id, report.world_revision)
        != (manifest.world_id, manifest.world_revision)
        or report.accepted != total
        or report.rejected != len(report.rejections)
        or report.attempted != total + report.rejected
    ):
        raise ValueError("Task plan validation report disagrees with bundle contents")
    check_plans(PlanningContracts.from_world(world), plans)
    signatures, duplicates, coverage = summarize(plans)
    if "behavior_quotas" in report.coverage:
        options = TaskSettings.model_validate(manifest.generation.get("tasks"))
        seed = manifest.generation.get("seed")
        if type(seed) is not int:
            raise ValueError("Behavior quotas require the recorded task seed")
        if options.families * options.plans_per_family > report.attempted:
            raise ValueError("Behavior slots exceed recorded plan proposals")
        slots = behavior_slots(options, report.unsupported_behaviors, seed)
        coverage["behavior_quotas"] = behavior_quotas(
            options,
            slots,
            [p for f in plans.families for p in f.plans],
            report.rejections,
        )
    if (signatures, duplicates, coverage) != (
        report.signatures,
        report.near_duplicates,
        report.coverage,
    ):
        raise ValueError(
            "Task plan report signatures or coverage disagree with accepted plans"
        )
    return plans, manifest


def publish_plans(
    output: Path,
    bundle: TaskPlans,
    report: TaskPlanReport,
    *,
    options: TaskSettings,
    model: ModelSettings,
    seed: int,
    prompt_versions: dict[str, str],
    required_reads: dict[str, dict[str, list[str]]],
) -> None:
    report.status = "passed"
    write_json(output / "tasks.json", bundle)
    write_json(output / "validation_report.json", report)
    hashes = {
        name: hash_file(output / name)
        for name in ("tasks.json", "validation_report.json")
    }
    manifest = TaskPlanManifest(
        world_id=report.world_id,
        world_revision=report.world_revision,
        task_plans_revision=artifact_revision(hashes),
        artifact_hashes=hashes,
        model_versions={"tasks": model.model},
        prompt_versions=prompt_versions,
        generation={
            "tasks": options.model_dump(mode="json", exclude_none=True),
            "model": model.model_dump(mode="json"),
            "seed": seed,
            **({"required_read_fields": required_reads} if required_reads else {}),
        },
        status="passed",
    )
    write_json(output / "manifest.json", manifest)
