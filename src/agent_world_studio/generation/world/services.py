"""Discover a simulator and plan the services used by a world."""

from dataclasses import dataclass
from typing import Annotated, Self

from pydantic import Field, ValidationInfo, model_validator

from ...app_providers import AppProvider, get_provider, list_providers
from ...app_providers.contracts import AppSpec
from ...config import BusinessSpec, ProvidersConfig
from ...llm.client import StructuredGenerator
from ...llm.rendering import render_prompt
from ...models import (
    CompanySpec,
    ContractModel,
    JsonObject,
    ModelSettings,
    NonBlankText,
    ResolvedProviderConfig,
    ServiceRelationship,
    ServiceSpec,
    ServicesSpec,
)


@dataclass(frozen=True)
class ServiceDiscovery:
    provider: AppProvider
    provider_config: ResolvedProviderConfig
    apps_by_category: dict[str, AppSpec]
    warnings: list[str]


@dataclass(frozen=True)
class PlannedServices:
    services: ServicesSpec
    provider_config: ResolvedProviderConfig
    warnings: list[str]
    prompt_revision: str


@dataclass(frozen=True)
class _ProviderCatalog:
    provider: AppProvider
    choices: dict[str, list[AppSpec]]


def _catalog(provider: AppProvider, config: ProvidersConfig) -> _ProviderCatalog:
    available: dict[str, AppSpec] = {}
    for app in provider.list_apps():
        capabilities = app.capabilities
        if all(
            (
                capabilities.custom_seeding,
                capabilities.tool_execution,
                capabilities.state_inspection,
                capabilities.reset,
                capabilities.session_isolation,
            )
        ):
            available[app.app_id] = app

    choices: dict[str, list[AppSpec]] = {}
    for app in available.values():
        for category in app.categories:
            if category not in config.application_mapping:
                choices.setdefault(category, []).append(app)
    for category, mapping in config.application_mapping.items():
        if mapping.provider == provider.id and mapping.app in available:
            choices[category] = [available[mapping.app]]
    return _ProviderCatalog(provider, choices)


def discover_services(
    business: BusinessSpec, providers: ProvidersConfig
) -> ServiceDiscovery:
    """Select one available provider and resolve the app choices for its categories."""
    required = set(business.applications.required)
    preferred = set(business.applications.preferred)
    installed = {info.id for info in list_providers() if info.available}
    catalogs = [
        _catalog(get_provider(provider_id), providers)
        for provider_id, settings in providers.providers.items()
        if settings.enabled and provider_id in installed
    ]
    candidates = [
        catalog
        for catalog in catalogs
        if catalog.choices and required <= catalog.choices.keys()
    ]
    if not candidates:
        available = (
            ", ".join(
                f"{catalog.provider.id} ({', '.join(sorted(catalog.choices)) or 'none'})"
                for catalog in catalogs
            )
            or "none"
        )
        requested = ", ".join(sorted(required)) or "any application category"
        raise ValueError(
            f"No single enabled, available provider supplies the required application "
            f"categories ({requested}). Available categories by provider: {available}. "
            "Check application mappings and enabled provider extras."
        )

    unambiguous = [
        catalog
        for catalog in candidates
        if all(len(catalog.choices[category]) == 1 for category in required)
    ]
    if not unambiguous:
        ambiguous_required = {
            category
            for catalog in candidates
            for category in required
            if len(catalog.choices[category]) > 1
        }
        raise ValueError(
            f"Multiple apps match required application categories: "
            f"{', '.join(sorted(ambiguous_required))}. "
            "Set application_mapping entries in the workflow TOML."
        )

    unambiguous = [
        catalog
        for catalog in unambiguous
        if len({catalog.choices[c][0].app_id for c in required}) == len(required)
    ]
    if not unambiguous:
        raise ValueError(
            "Required application categories must resolve to distinct provider apps"
        )

    requested_categories = required | preferred
    app_counts = [
        len(
            {
                apps[0].app_id
                for category, apps in catalog.choices.items()
                if category in requested_categories and len(apps) == 1
            }
        )
        for catalog in unambiguous
    ]
    best_count = max(app_counts)
    winners = [
        catalog
        for catalog, count in zip(unambiguous, app_counts, strict=True)
        if count == best_count
    ]
    if len(winners) != 1:
        names = ", ".join(sorted(catalog.provider.id for catalog in winners))
        raise ValueError(
            f"Ambiguous provider selection ({names}). Set application_mapping entries in the workflow TOML."
        )

    selected = winners[0]
    selected.provider.validate_settings(
        providers.providers[selected.provider.id].config
    )
    ambiguous = sorted(
        category
        for category in preferred
        if len(selected.choices.get(category, [])) > 1
    )
    if ambiguous:
        raise ValueError(
            f"Multiple apps on {selected.provider.id} match preferred application categories: "
            f"{', '.join(ambiguous)}. Set application_mapping entries in the workflow TOML."
        )
    apps_by_category = {
        category: apps[0]
        for category, apps in selected.choices.items()
        if len(apps) == 1
    }
    if not apps_by_category:
        raise ValueError(
            f"No unambiguous application categories are available on {selected.provider.id}. "
            "Set application_mapping entries in the workflow TOML."
        )
    warnings = [
        f"Preferred application category {category!r} is unavailable on {selected.provider.id}."
        for category in sorted(preferred - apps_by_category.keys())
    ]
    return ServiceDiscovery(
        provider=selected.provider,
        provider_config=ResolvedProviderConfig(
            provider=selected.provider.id,
            version=selected.provider.version,
            config=providers.providers[selected.provider.id].config,
        ),
        apps_by_category=apps_by_category,
        warnings=warnings,
    )


@dataclass(frozen=True)
class _PlanConstraints:
    required: set[str]
    apps_by_category: dict[str, AppSpec]


class _ServiceDraft(ContractModel):
    id: NonBlankText
    category: NonBlankText
    purpose: NonBlankText


class _ServicesDraft(ContractModel):
    services: Annotated[list[_ServiceDraft], Field(min_length=1)]
    relationships: list[ServiceRelationship] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_services(self, info: ValidationInfo) -> Self:
        ids = {service.id for service in self.services}
        if len(ids) != len(self.services):
            raise ValueError("Service IDs must be unique")
        for relationship in self.relationships:
            unknown = {relationship.source, relationship.target} - ids
            if unknown:
                raise ValueError(
                    f"Relationship references unknown service IDs {sorted(unknown)}"
                )

        constraints = info.context
        if not isinstance(constraints, _PlanConstraints):
            raise ValueError(
                "Service plan validation requires the discovered categories"
            )
        categories = {service.category for service in self.services}
        unavailable = categories - constraints.apps_by_category.keys()
        if unavailable:
            raise ValueError(
                f"Unavailable application categories {sorted(unavailable)}"
            )
        missing = constraints.required - categories
        if missing:
            raise ValueError(
                f"Missing required application categories {sorted(missing)}"
            )
        apps = [constraints.apps_by_category[s.category].app_id for s in self.services]
        if len(set(apps)) != len(apps):
            raise ValueError(
                f"Choose only one service per resolved provider app: {apps}"
            )
        return self


async def generate_services(
    *,
    business: BusinessSpec,
    company: CompanySpec,
    discovery: ServiceDiscovery,
    settings: ModelSettings,
    generator: StructuredGenerator,
) -> PlannedServices:
    context: JsonObject = {
        "business": business.model_dump(
            mode="json",
            include={"description", "industry", "business_activities", "applications"},
        ),
        "company": company.model_dump(
            mode="json",
            include={"name", "departments", "business_processes", "policies"},
        ),
        "available_applications": [
            {
                "category": category,
                "app": app.app_id,
                "name": app.name,
                "description": app.description,
            }
            for category, app in sorted(discovery.apps_by_category.items())
        ],
    }
    prompt = render_prompt(
        __package__, "services.jinja2", context=context, response_model=_ServicesDraft
    )
    draft = await generator.generate(
        system_prompt=prompt.system,
        user_prompt=prompt.user,
        response_model=_ServicesDraft,
        settings=settings,
        validation_context=_PlanConstraints(
            required=set(business.applications.required),
            apps_by_category=discovery.apps_by_category,
        ),
    )
    services = [
        ServiceSpec(
            id=service.id,
            category=service.category,
            provider=discovery.provider.id,
            app=discovery.apps_by_category[service.category].app_id,
            purpose=service.purpose,
        )
        for service in draft.services
    ]
    app_ids = sorted({service.app for service in services})
    return PlannedServices(
        services=ServicesSpec(
            services=services,
            relationships=draft.relationships,
            provider_seed_schema=discovery.provider.seed_schema(app_ids),
        ),
        provider_config=discovery.provider_config,
        warnings=discovery.warnings,
        prompt_revision=prompt.revision,
    )
