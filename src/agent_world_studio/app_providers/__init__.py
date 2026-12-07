"""Explicit registry for installed application providers."""

import json
from collections.abc import Callable
from importlib.metadata import distribution
from importlib.util import find_spec

from ..models import ContractModel
from .contracts import (
    AppProvider,
    ProviderSession,
    ProviderSessionClosed,
    ToolFailure,
    ToolSuccess,
)

__all__ = [
    "AppProvider",
    "ProviderInfo",
    "ProviderSession",
    "ProviderSessionClosed",
    "ProviderUnavailable",
    "ToolFailure",
    "ToolSuccess",
    "get_provider",
    "list_providers",
]


class ProviderUnavailable(RuntimeError):
    """Raised when an adapter's simulator is missing."""


class ProviderInfo(ContractModel):
    id: str
    available: bool


def _load_automationbench() -> AppProvider:
    from .automationbench import AutomationBenchProvider

    _check_revision("automation-bench", AutomationBenchProvider.version)
    return AutomationBenchProvider()


def _load_env0() -> AppProvider:
    from .env0 import Env0Provider

    for package in ("mock-gmail", "mock-slack"):
        _check_revision(package, Env0Provider.version)
    return Env0Provider()


def _check_revision(package: str, expected: str) -> None:
    source = distribution(package).read_text("direct_url.json")
    installed = (
        json.loads(source).get("vcs_info", {}).get("commit_id") if source else None
    )
    if installed != expected:
        raise ProviderUnavailable(
            f"{package} needs Git revision {expected}; installed revision: "
            f"{installed or 'unverified'}. Install the pinned provider extra."
        )


_PROVIDERS: dict[str, tuple[tuple[str, ...], Callable[[], AppProvider]]] = {
    "automationbench": (("automationbench",), _load_automationbench),
    "env0": (("mock_gmail", "mock_slack"), _load_env0),
}


def list_providers() -> list[ProviderInfo]:
    return [
        ProviderInfo(
            id=provider_id,
            available=all(find_spec(module) is not None for module in modules),
        )
        for provider_id, (modules, _) in _PROVIDERS.items()
    ]


def get_provider(provider_id: str) -> AppProvider:
    entry = _PROVIDERS.get(provider_id)
    if entry is None:
        raise ValueError(f"unknown provider {provider_id!r}")
    modules, load = entry
    if any(find_spec(module) is None for module in modules):
        raise ProviderUnavailable(
            f"install provider {provider_id!r} with uv sync --locked --extra {provider_id}"
        )
    return load()
