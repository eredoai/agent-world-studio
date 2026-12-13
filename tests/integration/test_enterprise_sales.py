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
    proposal["new_messages"][0]["text"] = (
        "[[record:role:contacts]]/[[record:new:contacts]]"
    )
    resolved = GeneralPopulation.model_validate(proposal, context=case).state
    assert resolved.background.events[-1].text == (
        f"{contact}/{resolved.references['roles']['opportunities']}"
    )


def test_specialized_search_resolves_the_contact_and_rejects_bare_row_keys(sales):
    from enterprise_sales import case_population

    _, _, bundle, by_kind = sales
    plan = bundle.scenario(by_kind["search"]).plan
    baseline = bundle.background
    request = CaseRequest(bundle.world.domain, plan, baseline, "revision", 90)
    response = case_population("search", baseline.domain_rows)
    message = response["new_messages"][0]
    message["text"] = "Contact [[record:contacts]] for the revision."
    case = CasePopulation.model_validate(response, context=request).case
    assert (
        case.background.events[-1].text
        == f"Contact {case.ids['contacts']} for the revision."
    )
    response["new_records"] = [
        {
            "key": "sc07",
            "entity": "contacts",
            "fields": {"name": "Alex Park", "email": "alex@example.test"},
        }
    ]
    message["text"] = "Contact sc07 for the revision."
    with pytest.raises(ValueError, match="Unresolved local record key"):
        CasePopulation.model_validate(response, context=request)


def test_case_history_survives_relocation_and_rejects_changed_message_time(tmp_path):
    from enterprise_sales import case_population
    from agent_world_studio.artifacts import digest_json, write_json
    from agent_world_studio.runtime.bundle_writer import publish_bundle
    from agent_world_studio.scenarios import InfeasibleScenario

    class RevisionHistory(SalesGenerator):
        async def generate(self, *, response_model, validation_context=None, **kwargs):
            if (
                response_model is CasePopulation
                and validation_context.plan.behavior_kind == "search"
            ):
                rows = validation_context.background.domain_rows
                request = case_population("search", rows)
                record = {
                    "entity": "opportunities",
                    "record_id": rows["opportunities"][0]["id"],
                }
                request["business_events"] = [
                    {
                        **record,
                        "id": "revision",
                        "kind": "commitment",
                        "actor": BUYER,
                        "at": "2025-04-09T15:00:00Z",
                    }
                ]
                request["new_messages"][0]["claims"] = [
                    {
                        **record,
                        "kind": "confirmation",
                        "event_type": "commitment",
                        "event_id": "revision",
                    }
                ]
                return response_model.model_validate(
                    request, context=validation_context
                )
            return await super().generate(
                response_model=response_model,
                validation_context=validation_context,
                **kwargs,
            )

    path = generate(
        config=FIXTURES / "workflow.toml",
        output_dir=tmp_path,
        generator=RevisionHistory(),
    )
    path = path.rename(tmp_path / "moved")
    bundle = load_bundle(path)
    key = next(
        k
        for k in bundle.manifest.scenario_ids
        if bundle.scenario(k).plan.behavior_kind == "search"
    )
    item = bundle.scenario(key)
    history = item.references["case_history"]
    (message,) = history["messages"]
    assert (
        message["claims"][0]["event_id"]
        == history["business_events"][0]["id"]
        != "revision"
    )

    # Rehash the modified seed to exercise history validation independently of inventory integrity.
    folder = path / "scenarios" / key
    native = next(
        m for m in item.provider_seed["gmail"]["messages"] if m["id"] == message["id"]
    )
    native["date"] = native["internal_date"] = MONDAY
    item.scenario.state_revision = digest_json(
        {
            "domain": item.domain_rows,
            "provider": item.provider_seed,
            "references": item.references,
        }
    )
    (path / "manifest.json").unlink()
    write_json(folder / "scenario.json", item.scenario)
    write_json(folder / "seed_data/applications/provider.json", item.provider_seed)
    with pytest.raises(
        InfeasibleScenario, match="differs from its saved business history"
    ):
        publish_bundle(path, bundle.report)
    assert not (path / "manifest.json").exists()
