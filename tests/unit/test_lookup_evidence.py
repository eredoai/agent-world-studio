import pytest

from agent_world_studio.models import (
    DomainModel,
    DomainToolDefinition,
    ProviderToolSpec,
)
from agent_world_studio.runtime.domain_tools import DomainToolRegistry
from agent_world_studio.scenarios import InfeasibleScenario
from agent_world_studio.verification.lookups import LookupEvidence


@pytest.fixture
def lookup_tools(atlas_world_dir):
    model = DomainModel.model_validate_json(
        (atlas_world_dir / "domain_model.json").read_bytes()
    )
    search = DomainToolDefinition(
        id="orders.search",
        operation="search",
        entity="orders",
        read_fields=["id", "customer_id", "status", "note"],
        filter_fields=["customer_id", "status", "note"],
    )
    inbox = ProviderToolSpec(
        id="support.gmail_find_email",
        source="provider",
        service_id="support",
        native_name="gmail_find_email",
        description="Search messages",
        parameters={"properties": {"query": {"type": "string"}}},
    )
    return [*DomainToolRegistry(model, [search]).tools(), inbox]


def test_equality_filter_must_be_discovered_before_search(lookup_tools):
    clues = LookupEvidence(
        "Find customer C17's invoice. Ignore the older LR-50120.", lookup_tools
    )
    search = {"filters": {"customer_id": "C17", "status": "paid"}}
    exact = {"filters": {"customer_id": "C17", "note": "LR-5012"}}
    clues.check(0, "orders.search", search)
    clues.observe(search, {"records": [{"id": "O81", "customer_id": "C17"}]})
    with pytest.raises(InfeasibleScenario, match="LR-5012.*orders.search.filters.note"):
        clues.check(1, "orders.search", exact)

    query = {"query": "receipt"}
    clues.check(1, "support.gmail_find_email", query)
    clues.observe(query, {"messages": [{"body_plain": "Use receipt LR-5012."}]})
    clues.check(2, "orders.search", exact)


def test_write_echo_cannot_supply_a_private_filter(lookup_tools):
    clues = LookupEvidence("Review the latest order.", lookup_tools)
    clues.observe({"changes": {"note": "LR-5012"}}, {"id": "O81", "note": "LR-5012"})
    with pytest.raises(InfeasibleScenario, match="undiscovered equality filter"):
        clues.check(1, "orders.search", {"filters": {"note": "LR-5012"}})


def test_equality_filter_allows_computed_date(lookup_tools):
    clues = LookupEvidence("Search by the day after May 6, 2025.", lookup_tools)
    clues.check(0, "orders.search", {"filters": {"note": "2025-05-07"}})
