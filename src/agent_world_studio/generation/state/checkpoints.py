"""Atomic, private checkpoints for completed scenario candidates."""

from pathlib import Path

from ...artifacts import (
    digest_json,
    hash_file,
    runtime_revision,
    write_json,
    write_text,
)
from ...config import WorldConfig
from ...models import ContractModel, JsonObject, Sha256Digest, Slug
from ...runtime.world import WorldDefinition
from ...scenarios import BundleValidationReport, ScenarioArtifacts, WorldBackground
from ...task_plans import TaskPlan
from ...verification.acceptance import check_bindings, check_replay_evidence


class Candidate(ContractModel):
    input_revision: Sha256Digest
    scenario_id: Slug
    result: JsonObject | str
    authoring: JsonObject | None
    prompt_versions: dict[str, str]


class SavedCandidate(ContractModel):
    digest: Sha256Digest
    data: Candidate


class Checkpoints:
    def __init__(
        self,
        directory: Path,
        world: WorldDefinition,
        plans_revision: str,
        background: WorldBackground | None,
        settings: WorldConfig,
    ) -> None:
        self.directory = directory / "private"
        self.world = world
        prompts = Path(__file__).parent / "prompts"
        self.revision = digest_json(
            {
                "world": world.manifest.world_revision,
                "plans": plans_revision,
                "runtime": runtime_revision(),
                "settings": settings.model_dump(mode="json"),
                "background": background.model_dump(mode="json")
                if background
                else None,
                "prompts": {
                    p.name: hash_file(p) for p in prompts.iterdir() if p.is_file()
                },
            }
        )
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        marker = directory / "inputs.sha256"
        if marker.is_symlink():
            raise ValueError("Checkpoint inputs must be local")
        if marker.exists():
            if marker.read_text() != self.revision:
                raise ValueError("Scenario checkpoint inputs differ from this run")
        elif any(directory.iterdir()):
            raise ValueError("Use a new directory or a matching scenario checkpoint")
        else:
            write_text(marker, self.revision)
        if self.directory.is_symlink():
            raise ValueError(
                "Scenario checkpoints must stay inside the private directory"
            )
        self.directory.mkdir(mode=0o700, exist_ok=True)

    def save(
        self, key: str, result: ScenarioArtifacts | str, report: BundleValidationReport
    ) -> None:
        data = Candidate(
            input_revision=self.revision,
            scenario_id=key,
            result=result
            if isinstance(result, str)
            else result.model_dump(mode="json"),
            authoring=report.generation.get("authoring", {}).get(key),
            prompt_versions=report.prompt_versions,
        ).model_dump(mode="json")
        write_json(
            self.directory / f"{key}.json", {"digest": digest_json(data), "data": data}
        )

    def load(
        self, key: str, plan: TaskPlan, report: BundleValidationReport
    ) -> ScenarioArtifacts | str | None:
        path = self.directory / f"{key}.json"
        if path.is_symlink():
            raise ValueError("Scenario checkpoints must be local files")
        if not path.exists():
            return None
        saved = SavedCandidate.model_validate_json(path.read_bytes())
        data = saved.data
        if saved.digest != digest_json(data.model_dump(mode="json")):
            raise ValueError(f"Damaged scenario checkpoint for {key}")
        if data.input_revision != self.revision or data.scenario_id != key:
            raise ValueError(f"Scenario checkpoint inputs differ for {key}")
        report.prompt_versions.update(data.prompt_versions)
        if isinstance(data.result, str):
            return data.result
        item = ScenarioArtifacts.model_validate({**data.result, "plan": plan})
        if item.scenario.id != key:
            raise ValueError(f"Scenario checkpoint ID differs for {key}")
        check_bindings(self.world, item)
        check_replay_evidence(item, item.validation_report)
        if data.authoring is not None:
            report.generation.setdefault("authoring", {})[key] = data.authoring
        return item
