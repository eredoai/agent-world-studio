"""Read portable scenario bundles and verify their inventory, revisions and evidence."""

import json
from collections import Counter
from pathlib import Path

from ..artifacts import artifact_revision, bundle_files, hash_file
from ..bundle_manifest import BundleManifest
from ..chronology import check_chronology, validate_rules
from ..generation.tasks.storage import load_task_plans
from ..initial_state import check_seeded_initial_state
from ..message_state import check_history_seed
from ..models import EntityName, ScaleSpec
from ..scenarios import (
    BundleValidationReport,
    InfeasibleScenario,
    ReferenceSolution,
    ScenarioArtifacts,
    ScenarioSpec,
    ScenarioValidationReport,
    TaskSpec,
    VerifierSpec,
    WorldBackground,
)
from ..task_plans import TaskPlan
from ..verification.acceptance import (
    accept_scenario,
    check_bindings,
    check_replay_evidence,
)
from ..verification.authoring import SavedControls
from .session import WorldSession
from .world import WorldDefinition, load_world


def _inside(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if (
        not path.is_relative_to(root.resolve())
        or Path(name).as_posix() != name
        or ".." in Path(name).parts
        or Path(name).is_absolute()
    ):
        raise ValueError(f"Invalid bundle-relative asset {name!r}")
    return path


def containing_bundle(input_path: Path) -> Path | None:
    """Identify the published bundle that owns a world or plan directory."""
    source = input_path.resolve()
    manifest = source.parent / "manifest.json"
    if source.name in {"world", "task_plans"} and manifest.is_file():
        metadata = json.loads(manifest.read_bytes())
        if isinstance(metadata, dict) and metadata.get("kind") == "evaluation_bundle":
            return source.parent
    return None


def _inventory(root: Path, selection: list[str] | None = None) -> dict[str, str]:
    hashes = {}
    if selection is None:
        files = bundle_files(root)
    else:
        folders = [
            root / "world",
            root / "task_plans",
            *(root / "scenarios" / key for key in selection),
        ]
        if any(path.is_symlink() for path in [root / "scenarios", *folders]):
            raise ValueError("Bundle assets must be local files")
        files = (p for subtree in folders for p in bundle_files(subtree))
        for path in root.iterdir():
            if path.is_symlink():
                raise ValueError("Bundle assets must be local files")
            if path.is_file() and path.name != "manifest.json":
                hashes[path.name] = hash_file(path)
    for path in files:
        name = path.relative_to(root).as_posix()
        if name != "manifest.json":
            hashes[name] = hash_file(path)
    return hashes


class EvaluationBundle:
    def __init__(
        self,
        world: WorldDefinition,
        manifest: BundleManifest,
        scenarios: dict[str, ScenarioArtifacts],
        report: BundleValidationReport,
        background: WorldBackground | None = None,
    ):
        self.world = world
        self._manifest = manifest
        self._scenarios = scenarios
        self._report = report
        self._background = background

    @property
    def background(self) -> WorldBackground | None:
        return (
            self._background.model_copy(deep=True)
            if self._background is not None
            else None
        )

    @property
    def report(self) -> BundleValidationReport:
        return self._report.model_copy(deep=True)

    @property
    def manifest(self) -> BundleManifest:
        # All three containers hold strings. Isolate them without a recursive
        # walk over every file hash for every episode.
        return self._manifest.model_copy(
            update={
                "scenario_ids": self._manifest.scenario_ids.copy(),
                "artifact_hashes": self._manifest.artifact_hashes.copy(),
                "provider_versions": self._manifest.provider_versions.copy(),
            }
        )

    def _lookup(self, scenario_id: str) -> ScenarioArtifacts:
        if scenario_id not in self._scenarios:
            raise ValueError(f"Unknown scenario {scenario_id!r}")
        return self._scenarios[scenario_id]

    def scenario(self, scenario_id: str) -> ScenarioArtifacts:
        return self._lookup(scenario_id).model_copy(deep=True)

    def replay(self, scenario_id: str) -> ScenarioValidationReport:
        """Replay the published controls without contacting a model."""
        item = self.scenario(scenario_id)
        saved = self._report.generation.get("authoring")
        controls = None
        if item.verifier.general and saved is not None:
            if not isinstance(saved, dict) or scenario_id not in saved:
                raise InfeasibleScenario(
                    f"Missing authoring controls for {scenario_id}"
                )
            controls = SavedControls.model_validate(saved[scenario_id])
            if bool(item.verifier.general.rubric) != bool(
                controls.expected_evidence_rows
            ):
                raise InfeasibleScenario(
                    f"Inconsistent rubric row count for {scenario_id}"
                )
        report = accept_scenario(self.world, item, controls=controls)
        if item.verifier.general and controls is None:
            report.evidence.append(
                "No archived omission or equivalent controls to replay."
            )
        return report

    def open_session(self, scenario_id: str) -> WorldSession:
        # WorldSession owns copies of both seeds and builds its own allowlist.
        scenario = self._lookup(scenario_id)
        return self.world.open_session(
            domain_seed=scenario.domain_rows,
            provider_seed=scenario.provider_seed,
            allowed_tool_ids=scenario.task.allowed_tool_ids,
        )


def _read_scenario(
    folder: Path, definition: ScenarioSpec, plan: TaskPlan
) -> ScenarioArtifacts:
    seed = folder / "seed_data"
    domain: dict[EntityName, list] = {}
    for path in sorted((seed / "domain").glob("*.jsonl")):
        domain[path.stem] = [
            json.loads(line) for line in path.read_bytes().splitlines()
        ]
    return ScenarioArtifacts(
        scenario=definition,
        plan=plan,
        task=TaskSpec.model_validate_json((folder / "task.json").read_bytes()),
        verifier=VerifierSpec.model_validate_json(
            (folder / "verifier.json").read_bytes()
        ),
        reference_solution=ReferenceSolution.model_validate_json(
            (folder / "reference_solution.json").read_bytes()
        ),
        validation_report=ScenarioValidationReport.model_validate_json(
            (folder / "validation_report.json").read_bytes()
        ),
        domain_rows=domain,
        provider_seed=json.loads((seed / "applications/provider.json").read_bytes()),
        references=json.loads((seed / "references.json").read_bytes()),
    )


def _scenario_ids(root: Path) -> list[str]:
    return sorted(path.name for path in (root / "scenarios").iterdir() if path.is_dir())


def _load_contents(
    root: Path, manifest: BundleManifest, selection: list[str] | None = None
) -> EvaluationBundle:
    if selection is None and _scenario_ids(root) != sorted(manifest.scenario_ids):
        raise ValueError("Scenario inventory differs from bundle manifest")
    world = load_world(root / "world")
    plans, plans_manifest = load_task_plans(world, root / "task_plans")
    if (
        manifest.world_revision != world.manifest.world_revision
        or manifest.task_plans_revision != plans_manifest.task_plans_revision
        or manifest.provider_versions != world.manifest.provider_versions
        or manifest.runtime_version != world.manifest.runtime_version
    ):
        raise ValueError("World or task-plan revision differs from bundle manifest")
    plan_index = {(f.id, p.id): p for f in plans.families for p in f.plans}
    background = None
    if "background.json" in manifest.artifact_hashes:
        background = WorldBackground.model_validate_json(
            (root / "background.json").read_bytes()
        )
        scale = world.company.scale or ScaleSpec()
        if background.world_revision != manifest.world_revision or (
            len(background.customers),
            len(background.employees),
            len(background.events),
        ) != (scale.customers or 0, scale.employees or 0, scale.events or 0):
            raise ValueError(
                "Background population differs from its world revision or scale"
            )
    report = BundleValidationReport.model_validate_json(
        (root / "validation_report.json").read_bytes()
    )
    validate_rules(report.chronology, world.domain)
    scenarios = {}
    for key in manifest.scenario_ids if selection is None else selection:
        folder = root / "scenarios" / key
        definition = ScenarioSpec.model_validate_json(
            (folder / "scenario.json").read_bytes()
        )
        plan = plan_index.get((definition.family_id, definition.task_plan_id))
        if plan is None:
            raise ValueError(f"Scenario {key!r} references an unknown task plan")
        item = _read_scenario(folder, definition, plan)
        if background is not None:
            for entity, shared_rows in background.domain_rows.items():
                by_id = {
                    record_id: row
                    for row in item.domain_rows.get(entity, [])
                    if isinstance(record_id := row.get("id"), str)
                }
                if any(by_id.get(row["id"]) != row for row in shared_rows):
                    raise ValueError(
                        f"Scenario {key} differs from the shared background for {entity}"
                    )

        if definition.id != key:
            raise ValueError(f"Scenario {key!r} disagrees with its task plan or world")
        check_bindings(world, item)
        check_history_seed(background, item)
        check_seeded_initial_state(
            item, world.domain, item.domain_rows, item.provider_seed
        )
        if [rule.model_dump_json() for rule in definition.chronology] != [
            rule.model_dump_json() for rule in report.chronology
        ]:
            raise ValueError(
                f"Scenario chronology differs from authored rules for {key!r}"
            )
        observed = check_chronology(
            report.chronology,
            definition.clock,
            item.domain_rows,
            item.verifier.provider,
            item.provider_seed,
        )
        if item.validation_report.chronology != observed:
            raise ValueError(
                f"Chronology evidence disagrees with seeded records for {key!r}"
            )
        check_replay_evidence(item, item.validation_report)
        scenarios[key] = item
    revalidation = report.revalidation
    if selection is None:
        published = Counter(
            item.plan.behavior_id
            for item in scenarios.values()
            if item.plan.behavior_id
        )
        if Counter(report.published_by_behavior) != published:
            raise ValueError(
                "Published behavior counts disagree with the bundle inventory"
            )
    if revalidation is not None and (
        report.source_bundle_revision is None
        or (
            revalidation.review_digests is not None
            and set(revalidation.review_digests) != set(manifest.scenario_ids)
        )
        or revalidation.attempted > report.accepted
        or revalidation.attempted != revalidation.passed + revalidation.failed
        or revalidation.failed != len(revalidation.rejections)
        or not revalidation.rejections.keys().isdisjoint(manifest.scenario_ids)
        or not revalidation.rejections.keys().isdisjoint(report.rejections)
    ):
        raise ValueError("Revalidation report disagrees with published scenarios")
    if (
        report.status != "passed"
        or report.published_count != len(manifest.scenario_ids)
        or report.attempted != report.accepted + report.rejected
        or report.rejected != len(report.rejections)
        or not report.rejections.keys().isdisjoint(manifest.scenario_ids)
        or any(
            item.scenario.family_id not in report.families
            for item in scenarios.values()
        )
        or (
            selection is None
            and report.published_count == report.accepted
            and set(report.families)
            != {item.scenario.family_id for item in scenarios.values()}
        )
    ):
        raise ValueError("Bundle validation report disagrees with published scenarios")
    return EvaluationBundle(world, manifest, scenarios, report, background)


def load_bundle(
    path: str | Path,
    *,
    scenario_id: str | None = None,
    scenario_ids: list[str] | None = None,
    expected_revision: str | None = None,
) -> EvaluationBundle:
    """Verify the full publication, or shared assets and only the selected scenarios."""
    root = Path(path).resolve()
    if (root / "manifest.json").is_symlink():
        raise ValueError("Bundle manifest must be a local file")
    manifest = BundleManifest.model_validate_json(
        _inside(root, "manifest.json").read_bytes()
    )
    if artifact_revision(manifest.artifact_hashes) != manifest.bundle_revision:
        raise ValueError("Invalid bundle revision")
    if expected_revision is not None and manifest.bundle_revision != expected_revision:
        raise ValueError("Bundle revision differs from the requested revision")
    hashes = manifest.artifact_hashes
    if scenario_id is not None:
        if scenario_ids is not None:
            raise ValueError("Pass scenario_id or scenario_ids, not both")
        scenario_ids = [scenario_id]
    if scenario_ids is not None:
        selected = set(scenario_ids)
        if not selected or len(selected) != len(scenario_ids):
            raise ValueError("Select at least one scenario without duplicates")
        if unknown := selected.difference(manifest.scenario_ids):
            raise ValueError(f"Unknown scenario {min(unknown)!r}")
        hashes = {
            name: digest
            for name, digest in hashes.items()
            if "/" not in name
            or name.startswith(("world/", "task_plans/"))
            or (name.startswith("scenarios/") and name.split("/", 2)[1] in selected)
        }
    # Check membership as well as hashes: every file the loader may consume must be pinned.
    if hashes != _inventory(root, scenario_ids):
        raise ValueError(
            "Bundle file inventory or artifact hashes do not match its manifest"
        )
    return _load_contents(root, manifest, scenario_ids)
