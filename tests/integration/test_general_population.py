import json
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import tomli_w
from pydantic import ValidationError

from enterprise_sales import FIXTURES, SalesGenerator, general_case
from agent_world_studio import generate, load_bundle
from agent_world_studio.generation.state.applications import build_evidence
from agent_world_studio.generation.state.general import (
    GeneralCase,
    GeneralCaseRequest,
    GeneralPopulation,
    GeneralPopulationRequest,
)
from agent_world_studio.models import DomainModel, ServiceSpec, ServicesSpec
from agent_world_studio.scenarios import (
    BackgroundPerson,
    InfeasibleScenario,
    WorldBackground,
)
from agent_world_studio.verification.replay import validate_equivalent_actions
from agent_world_studio.task_plans import RecordPresent, TaskPlan


@pytest.fixture
def request_data():
    plan = TaskPlan(
        id="briefing",
        behavior_id="review_shift",
        behavior_kind="general",
        behavior_guidance="Brief the next shift on the latest decision.",
        public_record_roles=["order"],
        public_clues="An identified order and the open decision",
        starting_facts="The order is waiting on a staff decision",
        success_condition="The summary describes the decision",
        instruction_template="Brief the next shift about the order.",
        bindings_required=[],
        target_capabilities=["review_shift"],
        difficulty_target="easy",
        required_tool_ids=["orders.get"],
        allowed_tool_ids=["orders.get"],
        initial_conditions=[
            RecordPresent(type="record_present", role="order", entity="orders")
        ],
        outcome_intents=[],
    )
    domain = DomainModel.model_validate(
        {
            "entities": {
                "orders": {"fields": {"stage": {"type": "string", "required": True}}}
            }
        }
    )
    dataset = WorldBackground(
        format_version=2,
        world_revision="a" * 64,
        as_of=datetime(2025, 4, 10, 9, 30, tzinfo=UTC),
        customers=[],
        employees=[
            BackgroundPerson(
                id="U123", first_name="Alex", last_name="Cho", email="alex@example.test"
            )
        ],
        domain_rows={"orders": [{"id": "ord-123", "stage": "Approved"}]},
        events=[],
    )
    return GeneralPopulationRequest(
        domain, plan, dataset, "variant-1", 10, {"operations": "slack"}
    )


def test_general_case_additions_are_private_and_share_real_threads(request_data):
    message = {
        "key": "decision",
        "app": "slack",
        "channel": "order-operations",
        "sender": "alex@example.test",
        "recipient": "dispatch@example.test",
        "subject": "Review",
        "text": "Approved the scope.",
        "at": "2025-04-09T11:34:00Z",
    }
    response = {
        "record_bindings": {"order": "ord-123"},
        "evidence_bindings": {"decision_message": "reply"},
        "new_messages": [
            message,
            {
                **message,
                "key": "reply",
                "channel": None,
                "thread_id": "decision",
                "at": "2025-04-09T12:34:00Z",
                "text": "We can schedule delivery.",
            },
            {
                **message,
                "key": "other",
                "at": "2025-04-09T13:30:00Z",
                "text": "Review the freight schedule.",
            },
        ],
    }
    state = GeneralPopulation.model_validate(response, context=request_data).state
    first, second, other = state.background.events
    assert second.thread_id == first.thread_id
    assert other.thread_id != first.thread_id
    assert second.channel == first.channel == other.channel == "order-operations"
    assert second.at - first.at == timedelta(hours=1)
    assert state.references["roles"] == {
        "order": "ord-123",
        "decision_message": second.id,
    }
    assert (
        state.references["applications"]["decision_message"]["service_id"]
        == "operations"
    )
    assert request_data.background.events == []
    services = ServicesSpec(
        services=[
            ServiceSpec(
                id="operations",
                app="slack",
                category="team_messaging",
                provider="automationbench",
                purpose="Order operations",
            )
        ]
    )
    provider_seed, _ = build_evidence(
        "automationbench", services, [], {}, {}, "fixture", background=state.background
    )
    (channel,) = provider_seed["slack"]["channels"]
    assert channel["name"] == "order-operations"
    root, child, separate = provider_seed["slack"]["messages"]
    assert {m["channel_id"] for m in (root, child, separate)} == {channel["id"]}
    assert child["thread_ts"] == root["ts"]
    assert "thread_ts" not in separate

    response["new_messages"][1]["thread_id"] = "unknown"
    with pytest.raises(ValidationError, match="existing thread"):
        GeneralPopulation.model_validate(response, context=request_data)


def test_single_target_evidence_rejects_ambiguous_matches(request_data):
    request = GeneralCaseRequest(
        request_data.plan,
        "example",
        {},
        {"records": {"order": {"id": "ord-123"}}},
        {"ord-123"},
    )
    data = general_case("summarize", "ord-123")
    for action in data["solution"]["actions"] + data["solution"]["wrong_actions"]:
        action["tool_id"] = "orders.get"
    data["verifier"]["rubric"]["evidence_sql"] = (
        "SELECT id FROM before_rows WHERE entity='orders'"
    )
    case = GeneralCase.model_validate(data, context=request)
    state = {
        "domain": {"orders": [{"id": "ord-123"}, {"id": "ord-124"}]},
        "provider": {},
    }
    clock = datetime(2025, 4, 1, tzinfo=UTC)
    with pytest.raises(
        InfeasibleScenario, match="Expected 1 rubric evidence rows, selected 2"
    ):
        case.check_evidence(state, clock)
    case.verifier.rubric.evidence_sql += " AND id='ord-123'"
    case.check_evidence(state, clock)


def test_general_public_request_protects_discovery_roles(request_data):
    request = GeneralCaseRequest(
        request_data.plan,
        "example",
        {},
        {"records": {"order": {"id": "ord-123"}}},
        {"ord-123", "thread-private"},
    )
    answer = general_case("summarize", "ord-123")
    for action in answer["solution"]["actions"] + answer["solution"]["wrong_actions"]:
        action["tool_id"] = "orders.get"
    case = GeneralCase.model_validate(answer, context=request)
    assert "ord-123" in case.instruction
    answer["instruction"] += " Read thread-private."
    with pytest.raises(ValidationError, match="private"):
        GeneralCase.model_validate(answer, context=request)


@pytest.mark.provider
def test_a_failed_general_replay_guides_the_next_case_proposal(tmp_path: Path):
    pytest.importorskip("automationbench")
    config = tomllib.loads((FIXTURES / "workflow.toml").read_text())
    config["tasks"] = {
        "families": 1,
        "plans_per_family": 1,
        "behaviors": {"summarize": {}},
    }
    config_file = tmp_path / "workflow.toml"
    config_file.write_text(tomli_w.dumps(config))

    class FaultyQueryThenCorrection(SalesGenerator):
        proposals = 0

        async def generate(self, *, response_model, validation_context=None, **kwargs):
            value = await super().generate(
                response_model=response_model,
                validation_context=validation_context,
                **kwargs,
            )
            if response_model is GeneralCase:
                self.proposals += 1
                if self.proposals == 1:
                    value.verifier.checks[
                        0
                    ].sql = "SELECT invalid_field FROM before_rows"
                else:
                    context = next(
                        json.loads(line)
                        for line in kwargs["user_prompt"].splitlines()
                        if line.startswith("{")
                    )
                    feedback = context["feedback"]
                    assert "invalid_field" in feedback["error"]
                    assert "Invalid verifier query" in feedback["error"]
                    (receipt,) = feedback["reference_receipts"]
                    assert receipt["tool_id"] == "get_opportunity"
                    assert json.loads(receipt["result_preview"])["stage"] == "Approved"
            return value

    generator = FaultyQueryThenCorrection()
    bundle = load_bundle(generate(config=config_file, generator=generator))
    assert generator.proposals == 2
    case = bundle.scenario(bundle.manifest.scenario_ids[0])
    assert "invalid_field" not in case.verifier.general.checks[0].sql
    assert [(r.case, r.score) for r in case.validation_report.replays] == [
        ("reference", 1),
        ("no_op", 0),
        ("wrong_outcome", 0),
    ]


@pytest.mark.provider
def test_equivalent_control_detects_redundant_reads_and_preserves_exact_ids(tmp_path):
    pytest.importorskip("automationbench")
    config = tomllib.loads((FIXTURES / "workflow.toml").read_text())
    config["tasks"] = {
        "families": 1,
        "plans_per_family": 1,
        "behaviors": {"execute_dependent_steps": {}},
    }
    config_file = tmp_path / "workflow.toml"
    config_file.write_text(tomli_w.dumps(config))

    class AlternateSubject(SalesGenerator):
        proposals = 0

        async def generate(self, **kwargs):
            value = await super().generate(**kwargs)
            if isinstance(value, GeneralCase):
                value.equivalent_actions = value.solution.model_copy(deep=True).actions
                value.equivalent_actions[1].arguments["subject"] = "Your renewal"
                self.proposals += 1
                if self.proposals == 1:
                    # Only the original solution performs a redundant second lookup.
                    value.solution.actions.append(value.solution.actions[0])
                    value.verifier.checks[0].sql += (
                        " AND (SELECT count(*) FROM tool_calls"
                        " WHERE tool_id='get_contact')=2"
                    )
                else:
                    assert "Equivalent positive control failed" in kwargs["user_prompt"]
            return value

    generator = AlternateSubject()
    bundle = load_bundle(generate(config=config_file, generator=generator))
    assert generator.proposals == 2
    case = bundle.scenario(bundle.manifest.scenario_ids[0])
    assert any("Equivalent actions" in line for line in case.validation_report.evidence)
    with pytest.raises(InfeasibleScenario, match="linked_receipt"):
        validate_equivalent_actions(
            bundle.world, case, case.reference_solution.wrong_actions
        )
