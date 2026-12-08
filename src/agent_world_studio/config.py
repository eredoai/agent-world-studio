"""Parse the YAML configuration for world generation."""

from collections.abc import Hashable
from typing import Annotated, Literal, Self

import yaml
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
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, Node

from .chronology import ChronologyRule

from .models import (
    ContractModel,
    EntityName,
    GenerationConfig,
    JsonObject,
    NonBlankText,
    PolicySpec,
    ScaleSpec,
    WorldGenerationCheckpoint,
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


class WorldRunConfig(ContractModel):
    until: WorldGenerationCheckpoint
    output: NonBlankText | None = None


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
    chronology: list[ChronologyRule] = Field(default_factory=list)


class GenerationSettings(GenerationConfig):
    # Task sampling and scenario materialization consume this seed.
    seed: StrictInt = 42


class WorldConfig(ProvidersConfig):
    business: BusinessSpec
    generation: GenerationSettings
    run: WorldRunConfig
    tasks: TaskSettings = Field(default_factory=TaskSettings)
    scenarios: ScenarioSettings = Field(default_factory=ScenarioSettings)


class _UniqueKeySafeLoader(yaml.SafeLoader):
    def construct_mapping(self, node: Node, deep: bool = False) -> dict[object, object]:
        if not isinstance(node, MappingNode):
            return super().construct_mapping(node, deep=deep)
        self.flatten_mapping(node)

        mapping: dict[object, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                raise ConstructorError(
                    "while parsing a mapping",
                    node.start_mark,
                    "unhashable key",
                    key_node.start_mark,
                )
            if key in mapping:
                raise ConstructorError(
                    "while parsing a mapping",
                    node.start_mark,
                    f"duplicate key {key!r}",
                    key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def parse_world_config(source: bytes) -> WorldConfig:
    data = yaml.load(source.decode("utf-8"), Loader=_UniqueKeySafeLoader)
    return WorldConfig.model_validate(data)
