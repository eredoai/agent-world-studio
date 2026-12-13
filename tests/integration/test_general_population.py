import json
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import tomli_w
from pydantic import ValidationError

from enterprise_sales import BUYER, BUYER_NOTICE, FIXTURES, SalesGenerator, general_case
from agent_world_studio import generate, load_bundle, revalidate_scenarios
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
    ToolCall,
    WorldBackground,
)
from agent_world_studio.verification.acceptance import accept_scenario
from agent_world_studio.verification.replay import validate_equivalent_actions
from agent_world_studio.verification.judge import RubricDecision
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
    query = case.verifier.rubric.evidence_sql
    case.verifier.rubric.evidence_sql = query + " AND id='ord-124'"
    with pytest.raises(
        InfeasibleScenario, match="Expected rubric sources.*ord-123.*ord-124"
    ):
        case.check_evidence(state, clock)
    case.verifier.rubric.evidence_sql = query + " AND id='ord-123'"
    case.check_evidence(state, clock)


@pytest.fixture
def briefing(request_data):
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
    return request, answer


def test_general_public_request_protects_discovery_roles(briefing):
    request, answer = briefing
    case = GeneralCase.model_validate(answer, context=request)
    assert "ord-123" in case.instruction
    answer["instruction"] += " Read thread-private."
    with pytest.raises(ValidationError, match="private"):
        GeneralCase.model_validate(answer, context=request)


def test_semantic_rubric_requires_justification(briefing):
    request, answer = briefing
    del answer["rubric_justification"]
    with pytest.raises(ValidationError, match="justif"):
        GeneralCase.model_validate(answer, context=request)


@pytest.mark.parametrize("keep_process", [True, False])
def test_rubric_cannot_replace_answer_checks(briefing, keep_process):
    request, answer = briefing
    answer["verifier"]["checks"].pop()
    del answer["obligations"]["summary_facts"]
    if not keep_process:
        answer["verifier"]["checks"].clear()
        del answer["obligations"]["read_opportunity"]
    with pytest.raises(ValidationError, match="deterministic|SQL"):
        GeneralCase.model_validate(answer, context=request)


@pytest.mark.parametrize(
    ("scope", "permission", "kind"),
    [
        ("emails", {"recipient": BUYER}, "delivery"),
        (
            "updates",
            {"entity": "orders", "record_id": "ord-123", "fields": ["stage"]},
            "effect",
        ),
    ],
)
def test_answer_check_cannot_cover_requested_writes(briefing, scope, permission, kind):
    request, answer = briefing
    answer["verifier"][scope] = [permission]
    with pytest.raises(ValidationError, match=f"deterministic {kind}"):
        GeneralCase.model_validate(answer, context=request)


def test_successful_receipt_does_not_establish_delivery(briefing):
    request, answer = briefing
    case = GeneralCase.model_validate(answer, context=request)
    case.obligations["read_opportunity"].kind = "delivery"
    case.verifier.checks[0].sql = (
        "SELECT EXISTS(SELECT 1 FROM tool_calls WHERE tool_id='send_email' "
        "AND json_extract(result,'$.sent')=1)"
    )
    trace = [{"tool_id": "send_email", "arguments": {}, "result": {"sent": True}}]
    state = {"domain": {}, "provider": {}}
    with pytest.raises(InfeasibleScenario, match="unchanged state"):
        case.check_outcomes(state, state, trace, datetime(2025, 4, 1, tzinfo=UTC))


def test_generic_answer_cannot_pass_after_successful_writes(briefing):
    request, answer = briefing
    case = GeneralCase.model_validate(answer, context=request)
    case.verifier.checks[
        1
    ].sql = "SELECT EXISTS(SELECT 1 FROM after_rows) AND length(:answer)>0"
    initial = {"domain": {}, "provider": {}}
    final = {"domain": {"orders": [{"id": "ord-123"}]}, "provider": {}}
    with pytest.raises(InfeasibleScenario, match="generic answer"):
        case.check_outcomes(initial, final, [], datetime(2025, 4, 1, tzinfo=UTC))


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
    path = generate(config=config_file, generator=generator)
    bundle = load_bundle(path)
    assert generator.proposals == 2
    case = bundle.scenario(bundle.manifest.scenario_ids[0])
    manifest = json.loads((path / "task_plans/manifest.json").read_bytes())
    assert manifest["generation"]["required_read_fields"] == {
        case.plan.id: {"opportunities": ["stage", "seats", "unit_price"]}
    }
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
                    # The reference and its unrelated-write variant repeat the lookup.
                    value.solution.actions.append(value.solution.actions[0])
                    value.solution.side_effect_actions.append(value.solution.actions[0])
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


@pytest.mark.provider
def test_reference_search_uses_public_or_retrieved_email_addresses(tmp_path):
    pytest.importorskip("automationbench")
    from enterprise_sales import SALES, WORLD, company_data, general_plan

    address = "maya.chen@example.test"
    find = "buyer_mail.gmail_find_email"
    contacts = "lookup_contacts"
    config = tomllib.loads((FIXTURES / "general.toml").read_text())
    config["tasks"]["families"] = 1
    config["tasks"]["behaviors"] = {"summarize": {}}
    config_file = tmp_path / "workflow.toml"
    config_file.write_text(tomli_w.dumps(config))

    class ContactLookup(SalesGenerator):
        async def generate(self, *, response_model, validation_context=None, **kwargs):
            match response_model.__name__:
                case "_DomainToolsDraft":
                    data = {
                        "tools": [
                            *WORLD["_DomainToolsDraft"]["tools"],
                            {
                                "id": contacts,
                                "operation": "search",
                                "entity": "contacts",
                                "filter_fields": ["name", "email"],
                                "read_fields": ["name", "email"],
                            },
                        ]
                    }
                case "GeneralBehaviorProposal":
                    data = general_plan("summarize") | {
                        "additional_tool_ids": [find, contacts]
                    }
                case "CompanyData":
                    data = company_data()
                    data["customers"][0].update(first_name="Maya", email=address)
                    data["records"]["contacts"]["mara"].update(
                        name="Maya Chen", email=address
                    )
                    for event in data["events"]:
                        for field in ("sender", "recipient"):
                            if event[field] == BUYER:
                                event[field] = address
                case _:
                    case = await super().generate(
                        response_model=response_model,
                        validation_context=validation_context,
                        **kwargs,
                    )
                    if isinstance(case, GeneralCase):
                        case.instruction += (
                            f" Review Maya Chen's Berlin request to {SALES}."
                        )
                    return case
            return response_model.model_validate(data, context=validation_context)

    bundle = load_bundle(generate(config=config_file, generator=ContactLookup()))
    case = bundle.scenario(bundle.manifest.scenario_ids[0])
    (read,) = case.reference_solution.actions
    by_sender = ToolCall(tool_id=find, arguments={"query": f"from:{address} Berlin"})
    by_email = ToolCall(tool_id=contacts, arguments={"filters": {"email": address}})
    by_name = ToolCall(tool_id=contacts, arguments={"filters": {"name": "Maya Chen"}})
    by_recipient = ToolCall(
        tool_id=find, arguments={"query": f"to:{SALES} Berlin", "format": "full"}
    )

    for lookup in (by_sender, by_email):
        case.reference_solution.actions = [lookup, read]
        with pytest.raises(
            InfeasibleScenario,
            match="undiscovered lookup address 'maya.chen@example.test'",
        ):
            accept_scenario(bundle.world, case)
        with pytest.raises(InfeasibleScenario, match="undiscovered lookup address"):
            validate_equivalent_actions(bundle.world, case, [read, lookup])

    case.reference_solution.actions = [by_name, by_sender, read]
    report = accept_scenario(bundle.world, case)
    validate_equivalent_actions(bundle.world, case, [by_recipient, by_email, read])
    assert report.status == "passed"


@pytest.mark.provider
def test_alternate_delivery_is_judged_and_offline_replay_reports_reuse(tmp_path):
    pytest.importorskip("automationbench")
    config = tomllib.loads((FIXTURES / "workflow.toml").read_text())
    config["tasks"] = {
        "families": 1,
        "plans_per_family": 1,
        "behaviors": {"execute_dependent_steps": {}},
    }
    config_file = tmp_path / "workflow.toml"
    config_file.write_text(tomli_w.dumps(config))
    alternative = "Your renewal request reached us."
    wrong = "We have declined your renewal."
    judged = []

    class Delivery(SalesGenerator):
        async def generate(self, *, response_model, validation_context=None, **kwargs):
            if response_model is RubricDecision:
                item = json.loads(kwargs["user_prompt"])
                assert item["target"] == "sent_email"
                judged.append(item["answer"])
                return RubricDecision(
                    passed=item["answer"] in {BUYER_NOTICE, alternative},
                    reason="Checked renewal receipt.",
                )
            value = await super().generate(
                response_model=response_model,
                validation_context=validation_context,
                **kwargs,
            )
            if not isinstance(value, GeneralCase):
                return value
            data = value.model_dump()
            read, receipt, _ = data["solution"]["actions"]
            data["instruction"] = (
                f"Find contact {read['arguments']['id']} and email them a renewal receipt."
            )
            data["verifier"]["emails"] = [{"recipient": BUYER}]
            data["verifier"]["checks"] = [
                {
                    "id": "delivery",
                    "sql": "SELECT json_array_length(a.data, '$.messages') = "
                    "json_array_length(b.data, '$.messages') + 1 "
                    "FROM after_apps a JOIN before_apps b USING(app) WHERE app='gmail'",
                }
            ]
            data["verifier"]["rubric"] = {
                "target": "sent_email",
                "destination": BUYER,
                "criterion": "Acknowledge receipt of the renewal request.",
                "source_ids": [read["arguments"]["id"]],
                "evidence_sql": "SELECT id FROM before_rows WHERE entity='contacts'",
            }
            data["rubric_justification"] = (
                "The receipt can acknowledge the request in varied wording. "
                "Delivery alone cannot distinguish acknowledgment from rejection."
            )
            data["expected_evidence_rows"] = 1
            data["obligations"] = {
                key: {"kind": "delivery", "clause": "email them a renewal receipt"}
                for key in ("delivery", "answer_rubric")
            }

            def send(body):
                return [
                    read,
                    {**receipt, "arguments": {**receipt["arguments"], "body": body}},
                ]

            data["solution"] = {
                "actions": send(BUYER_NOTICE),
                "wrong_actions": send(wrong),
                "side_effect_actions": [],
            }
            data["obligations"]["delivery"]["omission"] = {
                "actions": [read],
                "final_answer": "",
            }
            data["obligations"]["answer_rubric"].update(
                prose={"action": 1, "path": ["body"]},
                omission={"actions": send(wrong), "final_answer": ""},
            )
            data["equivalent_actions"] = send(alternative)
            return GeneralCase.model_validate(data, context=validation_context)

    path = generate(config=config_file, generator=Delivery())
    bundle = load_bundle(path)
    assert judged == [BUYER_NOTICE, wrong, alternative]
    (key,) = bundle.manifest.scenario_ids
    controls = bundle.report.generation["authoring"][key]
    assert controls["expected_evidence_rows"] == 1
    assert controls["equivalent_actions"][1]["arguments"]["body"] == alternative
    offline = load_bundle(
        revalidate_scenarios(bundle_path=path, output_dir=tmp_path / "revalidated")
    )
    assert offline.report.generation == bundle.report.generation
    original = bundle.scenario(key).validation_report
    replayed = offline.scenario(key).validation_report
    assert replayed.replays == original.replays
    reused = [s for s in replayed.evidence if "Reused saved rubric decision" in s]
    assert len(reused) == 3
    assert "without_answer_rubric" in reused[2]
    wrong_rubric = next(
        a for a in original.replays[2].assertions if a.id == "answer_rubric"
    )
    assert wrong_rubric.observed in reused[2]
    for replay, evidence in zip(
        (original.replays[0], original.replays[2]), reused[:2], strict=True
    ):
        rubric = next(a for a in replay.assertions if a.id == "answer_rubric")
        assert replay.case in evidence and rubric.observed in evidence
    (alternate_digest,) = controls["decisions"]
    assert any(
        f"Matched saved authoring decision for input digest {alternate_digest}." == line
        for line in replayed.evidence
    )
    assert judged == [BUYER_NOTICE, wrong, alternative]


@pytest.mark.provider
def test_controls_reject_a_grader_that_ignores_requested_confirmation(tmp_path):
    pytest.importorskip("automationbench")
    from agent_world_studio.general_tasks import QueryCheck
    from agent_world_studio.verification.authoring import AuthoringControls, Obligation

    path = generate(
        config=FIXTURES / "general.toml",
        output_dir=tmp_path,
        generator=SalesGenerator(),
    )
    bundle = load_bundle(path)
    item = bundle.scenario("execute_dependent_steps_002-v001")
    clause = "Confirm that you sent the receipt."
    item.task.instruction += f" {clause}"
    criterion = QueryCheck(
        id="confirmation", sql="SELECT EXISTS(SELECT 1 FROM tool_calls)"
    )
    item.verifier.general.checks.append(criterion)
    controls = AuthoringControls(
        obligations={
            "linked_receipt": Obligation(
                kind="delivery",
                clause="Then send the new email's message ID",
                omission={
                    "actions": item.reference_solution.actions[:-1],
                    "final_answer": item.reference_solution.final_answer,
                },
            ),
            "confirmation": Obligation(kind="final_answer", clause=clause),
        },
        equivalent_actions=None,
        equivalent_answer="The receipt was sent.",
        final_answer_clause=clause,
    )
    with pytest.raises(InfeasibleScenario, match="Withholding only the final answer"):
        controls.validate_controls(bundle.world, item, None)

    criterion.sql = "SELECT instr(lower(:answer), 'sent') > 0 AND instr(lower(:answer), 'receipt') > 0"
    controls.validate_controls(bundle.world, item, None)
    assert (
        "Withholding the final answer failed ['confirmation']."
        in item.validation_report.evidence
    )
