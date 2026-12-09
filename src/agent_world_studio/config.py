"""Read Studio workflow TOML and validate the inputs used by generation."""

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    BeforeValidator,
    Field,
    PlainSerializer,
    StrictBool,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from .models import (
    ContractModel,
    EntityName,
    GenerationConfig,
    JsonObject,
    NonBlankText,
    PolicySpec,
    ScaleSpec,
)

CatalogId = Annotated[str, StringConstraints(strict=True, pattern=r"^\S+$")]


class EntityRequirement(ContractModel):
    name: EntityName
    description: NonBlankText | None = None


def _parse_entity_requirement(value: object) -> object:
    if isinstance(value, EntityRequirement):
        return value
    if isinstance(value, str):
        return {"name": value}
    if isinstance(value, dict) and len(value) == 1:
        name, description = next(iter(value.items()))
        if isinstance(description, str):
            return {"name": name, "description": description}
    raise ValueError("expected an entity name or a single name: description mapping")


def _serialize_entity_requirement(entity: EntityRequirement) -> str | dict[str, str]:
    if entity.description is None:
        return entity.name
    return {entity.name: entity.description}


EntityInput = Annotated[
    EntityRequirement,
    BeforeValidator(
        _parse_entity_requirement, json_schema_input_type=str | dict[str, str]
    ),
    PlainSerializer(_serialize_entity_requirement),
]


class ApplicationRequirements(ContractModel):
    required: list[CatalogId] = Field(default_factory=list)
    preferred: list[CatalogId] = Field(default_factory=list)


class BusinessSpec(ContractModel):
    name: NonBlankText
    description: NonBlankText
    industry: NonBlankText | None = None
    business_activities: list[NonBlankText] = Field(default_factory=list)
    entities: list[EntityInput] | None = None
    policies: list[PolicySpec] = Field(default_factory=list)
    applications: ApplicationRequirements = Field(
        default_factory=ApplicationRequirements
    )
    scale: ScaleSpec | None = None

    @field_validator("entities")
    @classmethod
    def unique_entities(
        cls, entities: list[EntityRequirement] | None
    ) -> list[EntityRequirement] | None:
        if entities is not None and len({entity.name for entity in entities}) != len(
            entities
        ):
            raise ValueError("entity names must be unique")
        return entities

    @field_validator("policies")
    @classmethod
    def unique_policies(cls, policies: list[PolicySpec]) -> list[PolicySpec]:
        if len({policy.id for policy in policies}) != len(policies):
            raise ValueError("policy IDs must be unique")
        return policies


class ProviderSettings(ContractModel):
    enabled: StrictBool = True
    config: JsonObject = Field(default_factory=dict)


class ApplicationMapping(ContractModel):
    provider: CatalogId
    app: CatalogId


class ProvidersConfig(ContractModel):
    providers: dict[CatalogId, ProviderSettings]
    application_mapping: dict[CatalogId, ApplicationMapping] = Field(
        default_factory=dict
    )

    @model_validator(mode="after")
    def check_mapping_providers(self) -> Self:
        for category, mapping in self.application_mapping.items():
            if mapping.provider not in self.providers:
                raise ValueError(
                    f"application mapping {category!r} refers to unknown provider {mapping.provider!r}"
                )
        return self


PositiveCount = Annotated[int, Field(strict=True, gt=0)]


class TaskSettings(ContractModel):
    families: PositiveCount = 5
    plans_per_family: PositiveCount = 2
    max_concurrency: PositiveCount = 1
    seed: StrictInt | None = None
    target_workflows: list[NonBlankText] = Field(default_factory=list)
    target_capabilities: list[NonBlankText] = Field(default_factory=list)


class ScenarioSettings(ContractModel):
    variants_per_plan: PositiveCount = 2
    max_concurrency: PositiveCount = 1
    seed: StrictInt | None = None
    backend: Literal["python"] = "python"


class GenerationSettings(GenerationConfig):
    # Task sampling and scenario materialization consume this seed.
    seed: StrictInt = 42


class WorldConfig(ProvidersConfig):
    business: BusinessSpec
    generation: GenerationSettings
    tasks: TaskSettings = Field(default_factory=TaskSettings)
    scenarios: ScenarioSettings = Field(default_factory=ScenarioSettings)


@dataclass(frozen=True)
class OutputLayout:
    root: Path

    @property
    def world(self) -> Path:
        return self.root / "world"

    @property
    def task_plans(self) -> Path:
        return self.root / "task_plans"

    @property
    def bundles(self) -> Path:
        return self.root / "bundles"

    def bundle(self, name: str | None = None) -> Path:
        if name is None:
            name = "default"
        if not name.strip() or name in {".", ".."} or "/" in name or "\\" in name:
            raise ValueError("A bundle name must be a single directory name")
        return self.bundles / name


class WorkflowConfig(ContractModel):
    world_settings: dict[str, object]
    output_dir: NonBlankText
    evaluation: dict[str, object] | None = None

    def world_config(self) -> WorldConfig:
        return WorldConfig.model_validate(self.world_settings)

    def layout(
        self, config_path: Path, *, output_dir: str | Path | None = None
    ) -> OutputLayout:
        if output_dir is not None:
            return OutputLayout(Path(output_dir).resolve())
        return OutputLayout((config_path.parent / self.output_dir).resolve())


def parse_workflow_config(source: bytes) -> WorkflowConfig:
    fields = tomllib.loads(source.decode("utf-8"))
    output_dir = fields.pop("output_dir", "outputs")
    evaluation = fields.pop("evaluation", None)
    unknown = fields.keys() - WorldConfig.model_fields.keys()
    if unknown:
        raise ValueError(
            f"Unknown workflow config fields: {', '.join(sorted(unknown))}"
        )
    return WorkflowConfig(
        world_settings=fields, output_dir=output_dir, evaluation=evaluation
    )


def parse_world_config(source: bytes) -> WorldConfig:
    return parse_workflow_config(source).world_config()
