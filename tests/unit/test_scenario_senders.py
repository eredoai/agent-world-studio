import pytest

from agent_world_studio.generation.state.applications import (
    build_evidence,
    gmail_sender_bindings,
)
from agent_world_studio.models import DomainModel, ServicesSpec
from agent_world_studio.scenarios import InfeasibleScenario
from agent_world_studio.task_plans import EvidencePresent


@pytest.mark.parametrize("provider", ["env0", "automationbench"])
def test_gmail_seed_and_observed_sender_use_the_subjects_own_address(provider):
    domain = DomainModel.model_validate(
        {
            "entities": {
                "customers": {
                    "fields": {"email": {"type": "string", "required": True}}
                },
                "orders": {"fields": {}},
            }
        }
    )
    services = ServicesSpec.model_validate(
        {
            "services": [
                {
                    "id": "mail",
                    "category": "email",
                    "provider": provider,
                    "app": "gmail",
                    "purpose": "Support",
                }
            ]
        }
    )
    entities = {"customer": "customers", "order": "orders", "other": "customers"}
    facts = {
        "customer": {"email": "Nora.Campos+ops@example.test"},
        "order": {},
        "other": {"email": "unrelated@example.test"},
    }
    cases = [
        EvidencePresent(
            type="evidence_present",
            role=role,
            service_id="mail",
            subject_role=subject,
            description="Support inquiry",
        )
        for role, subject in [("customer_note", "customer"), ("order_note", "order")]
    ]
    bindings = gmail_sender_bindings(domain, entities, facts, services, cases)
    assert bindings == {"customer_note": "Nora.Campos+ops@example.test"}
    ids = {"customer": "C1", "order": "O1"}
    native, observed = build_evidence(
        provider,
        services,
        cases,
        {"customer_note": "Hello", "order_note": "Arrived"},
        ids,
        "sample",
        sender_bindings=bindings,
    )
    messages = (
        native["gmail"]["messages"]
        if provider == "automationbench"
        else native["gmail"]["users"]["default"]["messages"]
    )
    sender_field = "from_" if provider == "automationbench" else "sender"
    assert (
        messages[0][sender_field]
        == observed["customer_note"]["sender"]
        == facts["customer"]["email"]
    )
    assert (
        messages[1][sender_field]
        == observed["order_note"]["sender"]
        == f"contact-{ids['order_note'][:8]}@example.test"
    )
    facts["customer"]["email"] = "someone, unrelated@example.test"
    with pytest.raises(InfeasibleScenario, match=r"customer\.email"):
        gmail_sender_bindings(domain, entities, facts, services, cases)
