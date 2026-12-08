from pathlib import Path
from typing import Annotated, Literal

from pydantic import AnyHttpUrl, Field, PositiveInt, field_validator

from ..config import parse_workflow_config
from ..models import ContractModel, NonBlankText, check_endpoint

Backend = Literal["verifiers-v1", "inspect-ai", "halo"]
ScenarioIds = Annotated[list[NonBlankText], Field(min_length=1)]


class Harnesses(ContractModel):
    prime: Literal["null"] = Field(default="null", alias="verifiers-v1")
    inspect_ai: Literal["generate"] = Field(default="generate", alias="inspect-ai")
    halo: Literal["native-tool-use"] = "native-tool-use"


class EvaluationConfig(ContractModel):
    backend: Backend
    bundle: Path
    scenario_ids: ScenarioIds | None = None
    model: NonBlankText
    base_url: NonBlankText
    api_key_env: NonBlankText = "EVAL_API_KEY"
    max_turns: PositiveInt = 6
    timeout_seconds: PositiveInt = 300
    max_concurrency: PositiveInt | None = None
    output_dir: Path
    halo_executable: Path | None = None

    @field_validator("base_url")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        check_endpoint(AnyHttpUrl(value))
        return value

    @field_validator("scenario_ids")
    @classmethod
    def unique_ids(cls, ids: list[str] | None) -> list[str] | None:
        if ids is not None and len(ids) != len(set(ids)):
            raise ValueError("Duplicate evaluation scenario IDs")
        return ids

    @property
    def harness(self) -> str:
        return Harnesses().model_dump(by_alias=True)[self.backend]

    @classmethod
    def load(cls, path: Path, overrides: dict) -> "EvaluationConfig":
        workflow = parse_workflow_config(path.read_bytes())
        if workflow.evaluation is None:
            raise ValueError("Evaluating requires an [evaluation] table")
        if "bundle" in workflow.evaluation:
            raise ValueError("Set bundle at the top level of the workflow TOML")
        settings = workflow.evaluation | overrides
        if "bundle" not in settings:
            settings["bundle"] = workflow.bundle_path(path)
        config = cls.model_validate(settings)
        config.output_dir = (path.parent / config.output_dir).resolve()
        if config.halo_executable is not None:
            config.halo_executable = (path.parent / config.halo_executable).absolute()
        return config
