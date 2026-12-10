import asyncio
import shutil
from datetime import datetime

import pytest

from enterprise_sales import (
    ACK,
    BUYER,
    FIXTURES,
    MONDAY,
    THURSDAY,
    WEDNESDAY,
    SalesGenerator,
)
from agent_world_studio import generate, generate_scenarios, load_bundle, verify
from agent_world_studio.generation.state.applications import build_evidence
from agent_world_studio.generation.state.case_population import (
    CasePopulation,
    CaseRequest,
)
from agent_world_studio.generation.state.general import (
    GeneralPopulation,
    GeneralPopulationRequest,
)
from agent_world_studio.scenarios import ToolCall
from agent_world_studio.verification.replay import call

pytestmark = pytest.mark.provider


@pytest.fixture(scope="module")
def sales(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("enterprise_sales")
    pytest.importorskip("automationbench")
    config = tmp_path / "sales.toml"
    shutil.copyfile(FIXTURES / "workflow.toml", config)
    generator = SalesGenerator()
    path = generate(config=config, generator=generator)
    bundle = load_bundle(path)
    by_kind = {
        bundle.scenario(key).plan.behavior_id: key
        for key in bundle.manifest.scenario_ids
    }
    assert by_kind.keys() == {"direct_lookup", "calculate", "search"}
    assert bundle.report.published_by_behavior == {kind: 1 for kind in by_kind}
    assert generator.company_data_calls == 1

    return config, generator, bundle, by_kind


@pytest.mark.parametrize(
    ("kind", "expected"), [("direct_lookup", "Approved"), ("calculate", "3000")]
)
def test_sales_answer_uses_saved_opportunity(sales, kind, expected):
    _, _, bundle, by_kind = sales
    baseline = bundle.background
    assert len(baseline.events) == 40
    assert len({event.thread_id for event in baseline.events}) == 3
    (opportunity,) = baseline.domain_rows["opportunities"]
    (contact,) = baseline.domain_rows["contacts"]
    assert opportunity["buyer"] == contact["id"]
    key = by_kind[kind]
    case = bundle.scenario(key)
    assert case.references["records"]["opportunities"]["id"] == opportunity["id"]
    for answer in [expected, "120"]:
        with bundle.open_session(key) as session:
            initial = session.state()
            assert len(initial["provider"]["gmail"]["messages"]) == 40
            row = call(
                session,
                ToolCall(
                    tool_id="get_opportunity", arguments={"id": opportunity["id"]}
                ),
            )
            assert (row["stage"], row["seats"], row["unit_price"]) == (
                "Approved",
                25,
                120,
            )
            address = call(
                session,
                ToolCall(tool_id="get_contact", arguments={"id": row["buyer"]}),
            )["email"]
            assert address == BUYER
            send = next(
                t
                for t in session.tools()
                if getattr(t, "native_name", None) == "gmail_send_email"
            )
            call(
                session,
                ToolCall(
                    tool_id=send.id,
                    arguments={"to": address, "subject": "Renewal", "body": answer},
                ),
            )
            assert verify(
                scenario=case, initial=initial, final=session.state()
            ).score == int(answer == expected)


def test_latest_matching_request_and_attempt_isolation(sales):
    _, _, bundle, by_kind = sales
    search = bundle.scenario(by_kind["search"])
    assert {
        replay.case: replay.score for replay in search.validation_report.replays
    } == {
        "reference": 1,
        "no_op": 0,
        "wrong_outcome": 0,
        "unrelated_mutation": 0,
        "older_thread": 0,
        "other_topic": 0,
    }
    instruction = search.task.instruction.casefold()
    assert "berlin" in instruction and "mara" in instruction
    with bundle.open_session(search.scenario.id) as session:
        initial = session.state()
        original = initial["provider"]["gmail"]["messages"]
        assert len(original) == 41
        for message in original:
            assert (
                message["id"] not in instruction
                and message["thread_id"] not in instruction
            )
        tools = {getattr(t, "native_name", None): t.id for t in session.tools()}
        find = next(
            tools[n] for n in ["gmail_list_emails", "gmail_find_email"] if n in tools
        )
        result = call(
            session, ToolCall(tool_id=find, arguments={"query": f"from:{BUYER}"})
        )
        messages = sorted(result["messages"], key=lambda msg: msg["date"])
        assert [m["subject"] for m in messages] == [
            "Berlin request",
            "Berlin revised request",
            "Paris request",
        ]
        assert [m["date"] for m in messages] == [
            int(datetime.fromisoformat(s).timestamp() * 1000)
            for s in (MONDAY, WEDNESDAY, THURSDAY)
        ]
        assert len({m["thread_id"] for m in messages}) == 3

    with bundle.open_session(by_kind["direct_lookup"]) as sibling:
        sibling_before = sibling.state()
        for message in messages:
            with bundle.open_session(search.scenario.id) as attempt:
                assert attempt.state() == initial
                reply = ToolCall(
                    tool_id=tools["gmail_reply_to_email"],
                    arguments={"message_id": message["id"], "body": ACK},
                )
                call(attempt, reply)
                score = verify(
                    scenario=search, initial=initial, final=attempt.state()
                ).score
                assert score == int(message["subject"] == "Berlin revised request")
                assert sibling.state() == sibling_before
        with bundle.open_session(search.scenario.id) as fresh:
            assert fresh.state() == initial


def test_second_bundle_uses_same_company_database(sales):
    config, generator, bundle, _ = sales
    baseline = bundle.background
    saved = config.parent / "run/world/background.json"
    baseline_bytes = saved.read_bytes()
    second = asyncio.run(
        generate_scenarios(config=config, bundle_name="another", generator=generator)
    )
    assert generator.company_data_calls == 1
    assert (
        saved.read_bytes()
        == baseline_bytes
        == (second / "background.json").read_bytes()
    )
    assert load_bundle(second).background == baseline


def test_case_additions_resolve_local_references_and_preserve_saved_identities(sales):
    _, _, bundle, by_kind = sales
    plan = bundle.scenario(by_kind["calculate"]).plan
    baseline = bundle.background
    request = CaseRequest(bundle.world.domain, plan, baseline, "amendment", 90)
    proposal = {
        "record_bindings": {
            "contacts": "additional-buyer",
            "opportunities": "extension",
        },
        "new_records": [
            {
                "entity": "opportunities",
                "key": "extension",
                "fields": {
                    "buyer": "additional-buyer",
                    "seats": 10,
                    "unit_price": 105,
                    "stage": "Review",
                },
            },
            {
                "entity": "contacts",
                "key": "additional-buyer",
                "fields": {"name": "Hanna Park", "email": "hanna@example.test"},
            },
        ],
    }
    case = CasePopulation.model_validate(proposal, context=request).case
    assert case.facts["opportunities"]["buyer"] == case.ids["contacts"]
    assert len(case.background.domain_rows["opportunities"]) == 2
    assert len(baseline.domain_rows["opportunities"]) == 1
    proposal["new_records"][1]["fields"]["email"] = BUYER.upper()
    with pytest.raises(ValueError, match="Reuse the existing contacts record"):
        CasePopulation.model_validate(proposal, context=request)


def test_general_case_email_carries_a_discoverable_new_record_id(sales):
    _, _, bundle, by_kind = sales
    baseline = bundle.background
    plan = bundle.scenario(by_kind["calculate"]).plan
    world = bundle.world
    case = GeneralPopulationRequest(
        world.domain, plan, baseline, "comparison", 90, {"buyer_mail": "gmail"}
    )
    contact = baseline.domain_rows["contacts"][0]["id"]
    proposal = {
        "record_bindings": {"contacts": contact, "opportunities": "extension"},
        "new_records": [
            {
                "entity": "opportunities",
                "key": "extension",
                "fields": {
                    "buyer": contact,
                    "seats": 40,
                    "stage": "Review",
                    "unit_price": 100,
                },
            },
        ],
        "new_messages": [
            {
                "key": "comparison",
                "sender": BUYER,
                "recipient": "dispatch@example.test",
                "subject": "Amendment [[record:opportunities]]",
                "text": "Compare [[record:extension]] for buyer [[record:contacts]].",
                "at": WEDNESDAY,
            }
        ],
    }
    populated = GeneralPopulation.model_validate(
        proposal, context=case
    ).state.background
    provider_seed, _ = build_evidence(
        "automationbench", world.services, [], {}, {}, case.seed, background=populated
    )
    find = "buyer_mail.gmail_find_email"
    with world.open_session(
        domain_seed=populated.domain_rows,
        provider_seed=provider_seed,
        allowed_tool_ids=[find, "get_opportunity"],
    ) as session:
        (email,) = call(
            session,
            ToolCall(
                tool_id=find, arguments={"query": "subject:Amendment", "format": "full"}
            ),
        )["messages"]
        opportunity_id = email["subject"].removeprefix("Amendment ")
        assert email["body_plain"] == f"Compare {opportunity_id} for buyer {contact}."
        row = call(
            session,
            ToolCall(tool_id="get_opportunity", arguments={"id": opportunity_id}),
        )
        assert row["seats"] == 40
    assert len(baseline.domain_rows["opportunities"]) == 1
    assert len(populated.events) == len(baseline.events) + 1

    proposal["new_messages"][0]["text"] = "[[record:absent]]"
    with pytest.raises(ValueError, match="Unknown record placeholder"):
        GeneralPopulation.model_validate(proposal, context=case)
    proposal["new_records"][0]["key"] = "contacts"
    proposal["record_bindings"]["opportunities"] = "contacts"
    proposal["new_messages"][0]["text"] = "[[record:contacts]]"
    with pytest.raises(ValueError, match="Ambiguous record placeholder"):
        GeneralPopulation.model_validate(proposal, context=case)
