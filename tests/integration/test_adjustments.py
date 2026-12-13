"""Reviewed cancellation-fee regression from the LR-5584 taxi case."""

import json
from pathlib import Path

import pytest

from agent_world_studio.adjustments import DuplicateAdjustmentPolicy
from agent_world_studio.artifacts import digest_json, hash_file, write_json
from agent_world_studio.generation.tasks.behavior_choices import (
    BehaviorRequest,
    GeneralBehaviorProposal,
)
from agent_world_studio.generation.tasks.behaviors import Behavior, Operations
from agent_world_studio.generation.tasks.capabilities import PlanningContracts
from agent_world_studio.models import (
    CompanySpec,
    DomainModel,
    DomainToolDefinition,
    ResolvedProviderConfig,
    ServicesSpec,
)
from agent_world_studio.runtime.session import WorldRuntime
from agent_world_studio.runtime.world import load_world, world_revision
from agent_world_studio.scenarios import (
    InfeasibleScenario,
    ScenarioArtifacts,
    VerifierSpec,
)
from agent_world_studio.verification import verify
from agent_world_studio.verification.acceptance import (
    accept_scenario,
    verify_policy_controls,
)

TAXI = json.loads(
    (Path(__file__).parents[1] / "fixtures/taxi_adjustment.json").read_bytes()
)
REQUEST = TAXI["rows"]["adjustment_requests"][0]
POLICY = TAXI["policy"]


@pytest.fixture
def domain():
    return DomainModel.model_validate(TAXI["domain"])


@pytest.mark.parametrize("status", ["pending", "approved", "settled", "rejected"])
def test_adjustment_conflict_is_per_trip_and_charge(domain, status):
    from agent_world_studio.models import PolicySpec

    policy = DuplicateAdjustmentPolicy.bind([PolicySpec(**POLICY)], domain)
    assert DuplicateAdjustmentPolicy.bind([], domain) is None
    old = REQUEST | {"billing_status": status}
    before = {"adjustment_requests": [old]}
    assert policy.conflict(before, before) is None
    new = REQUEST | {"id": "new", "requested_amount_usd": 4}

    def conflict(*rows):
        return policy.conflict(before, {"adjustment_requests": [old, *rows]})

    assert bool(conflict(new)) == (status != "rejected")
    assert conflict(new | {"trip_id": "another-trip"}) is None
    other = new | {"charge_type": "tolls"}
    assert conflict(other) is None
    assert conflict(other, other | {"id": "another-request"})


@pytest.fixture
def taxi_files(tmp_path, reviewed_task_world, domain):
    manifest = load_world(reviewed_task_world).manifest
    company = CompanySpec(
        name="Lantern Ride Support",
        company_id="lantern_ride_support",
        departments=[],
        business_processes=[
            {
                "id": "billing",
                "departments": [],
                "description": "Support fare adjustments",
            }
        ],
        policies=[POLICY],
    )
    tools = [DomainToolDefinition.model_validate(tool) for tool in TAXI["tools"]]
    config = ResolvedProviderConfig(
        provider="automationbench",
        version=manifest.provider_versions["automationbench"],
    )
    services = ServicesSpec(services=[])
    runtime = WorldRuntime(domain, tools, services, config, policies=company.policies)
    write_json(tmp_path / "company.json", company)
    write_json(tmp_path / "domain_model.json", domain)
    write_json(tmp_path / "tools.json", runtime.discover_catalog())
    write_json(tmp_path / "provider_config.json", config)
    write_json(tmp_path / "services.json", services)
    write_json(tmp_path / "validation_report.json", {"status": manifest.status})
    (tmp_path / "domain_tools.jsonl").write_text(
        "".join(tool.model_dump_json() + "\n" for tool in tools)
    )
    manifest.world_id = company.company_id
    manifest.format_version = 4
    manifest.artifact_hashes = {p.name: hash_file(p) for p in tmp_path.iterdir()}
    manifest.world_revision = world_revision(manifest.artifact_hashes)
    write_json(tmp_path / "manifest.json", manifest)
    return tmp_path


@pytest.fixture
def taxi_world(taxi_files):
    return load_world(taxi_files)


@pytest.mark.provider
def test_role_grants_require_world_format_four(taxi_files):
    manifest = load_world(taxi_files).manifest
    manifest.format_version = 3
    write_json(taxi_files / "manifest.json", manifest)
    with pytest.raises(ValueError, match="require world format 4"):
        load_world(taxi_files)


@pytest.fixture
def adjustment_case(taxi_world, automationbench_seed):
    world = taxi_world
    contracts = PlanningContracts.from_world(world)
    request = BehaviorRequest(
        contracts,
        Operations.from_world(contracts),
        Behavior("create_record", "general", "Create a record"),
        "adjust",
        "billing",
        None,
        [],
    )
    data = {
        "goal": "Request a cancellation adjustment.",
        "public_clues": "The receipt reference.",
        "starting_facts": "A captured cancellation fee.",
        "success_condition": "One new adjustment.",
        "business_process_id": "billing",
        "required_tool_ids": ["trips_search", "requests_search", "request_create"],
        "records": {"trip": "trips"},
        "required_read_fields": {"trips": ["cancellation_fee_usd"]},
    }
    with pytest.raises(ValueError, match="requires the duplicate_adjustments policy"):
        GeneralBehaviorProposal.model_validate(data, context=request)
    data["policy_ids"] = [POLICY["id"]]
    with pytest.raises(ValueError, match="starting condition on the trip"):
        GeneralBehaviorProposal.model_validate(data, context=request)
    data["initial_state_checks"] = [
        {
            "reason": "Fee was captured",
            "left": {"role": "trip", "field": "cancellation_fee_usd"},
            "op": "gt",
            "right": 0,
        }
    ]
    plan = GeneralBehaviorProposal.model_validate(data, context=request)._family.plans[
        0
    ]
    assert plan.initial_state_checks and plan.policy_ids == [POLICY["id"]]
    # An older plan did not declare the policy or starting conditions.
    plan.policy_ids = []
    plan.initial_state_checks = []
    rows = TAXI["rows"]
    provider = {"meta": automationbench_seed["meta"]}
    verifier = VerifierSpec(
        provider="automationbench",
        assertions=[],
        general={
            "checks": [
                {
                    "id": "one_new",
                    "sql": """SELECT count(*) = 1 FROM after_rows a
            WHERE entity='adjustment_requests' AND json_extract(data,'$.requested_amount_usd')=5
            AND NOT EXISTS (SELECT 1 FROM before_rows b WHERE a.id=b.id AND a.entity=b.entity)""",
                }
            ],
            "inserts": [{"entity": "adjustment_requests"}],
        },
    )

    def actions(amount):
        trip = {"$result": [0, "records", 0, "id"]}
        values = {k: v for k, v in REQUEST.items() if k != "id"}
        values["case_id"] = {"$result": [1, "records", 0, "case_id"]}
        return [
            {
                "tool_id": "trips_search",
                "arguments": {"filters": {"receipt_reference": "LR-5584"}},
            },
            {"tool_id": "requests_search", "arguments": {"filters": {"trip_id": trip}}},
            {
                "tool_id": "request_create",
                "arguments": {
                    "values": values | {"trip_id": trip, "requested_amount_usd": amount}
                },
            },
        ]

    return ScenarioArtifacts(
        plan=plan,
        domain_rows=rows,
        provider_seed=provider,
        references={},
        verifier=verifier,
        scenario={
            "id": "adjust-v001",
            "task_plan_id": plan.id,
            "family_id": "billing",
            "world_revision": world.manifest.world_revision,
            "verifier_revision": digest_json(verifier.model_dump(mode="json")),
            "state_revision": digest_json(
                {"domain": rows, "provider": provider, "references": {}}
            ),
        },
        task={
            "scenario_id": "adjust-v001",
            "task_plan_id": plan.id,
            "family_id": "billing",
            "instruction": "Request a cancellation adjustment for receipt LR-5584 without duplicates.",
            "difficulty": "easy",
            "required_tool_ids": plan.required_tool_ids,
            "allowed_tool_ids": plan.allowed_tool_ids,
        },
        reference_solution={
            "actions": actions(5),
            "wrong_actions": actions(4),
            "side_effect_actions": [],
        },
        validation_report={"status": "unverified"},
    )


@pytest.mark.provider
def test_lr_5584_duplicate_fails_admission_preflight_and_grading(
    taxi_world, adjustment_case
):
    world = taxi_world
    item = adjustment_case
    rows = item.domain_rows
    with pytest.raises(InfeasibleScenario, match="cfd6606837915b68 is already pending"):
        accept_scenario(world, item)
    with pytest.raises(InfeasibleScenario, match="adjust-v001.*duplicate_adjustments"):
        verify_policy_controls(world, item)
    assert (
        digest_json(item.verifier.model_dump(mode="json"))
        == item.scenario.verifier_revision
    )
    result = verify(
        verifier=item.verifier,
        initial={"domain": rows, "provider": {}},
        final={
            "domain": rows
            | {"adjustment_requests": [REQUEST, REQUEST | {"id": "new"}]},
            "provider": {},
        },
    )
    assert result.score == 0
    assert [(a.id, a.passed) for a in result.assertions] == [
        ("one_new", True),
        ("unrelated_state", False),
    ]


@pytest.mark.provider
def test_new_negatives_must_make_a_distinct_permitted_write(
    taxi_world, adjustment_case
):
    item = adjustment_case
    item.domain_rows["adjustment_requests"][0]["billing_status"] = "rejected"
    item.scenario.state_revision = digest_json(
        {"domain": item.domain_rows, "provider": item.provider_seed, "references": {}}
    )
    report = accept_scenario(taxi_world, item)
    actions = item.reference_solution.wrong_actions
    write = actions.pop()
    with pytest.raises(InfeasibleScenario, match="wrong outcome repeats the no-op"):
        accept_scenario(taxi_world, item)
    write.arguments["values"]["billing_status"] = "approved"
    actions.append(write)
    with pytest.raises(InfeasibleScenario, match="request_create: permission_denied"):
        accept_scenario(taxi_world, item)

    # Offline audits of published controls record the denial and still grade the state.
    item.validation_report = report
    audit = accept_scenario(taxi_world, item)
    assert any(
        "wrong_outcome denied call 2: request_create: permission_denied" in evidence
        for evidence in audit.evidence
    )
    assert audit.replays[-1].case == "wrong_outcome"
    assert audit.replays[-1].score == 0


@pytest.mark.provider
def test_support_to_billing_handoff_uses_one_store_and_role_scoped_tools(taxi_world):
    rows = TAXI["rows"]
    case = rows["support_cases"][0]
    unassigned = case | {
        "queue": "rider_support",
        "category": "other",
        "status": "open",
        "trip_id": None,
    }
    initial = rows | {"support_cases": [unassigned], "adjustment_requests": []}
    with taxi_world.open_session(domain_seed=initial) as session:

        def call(tool, **args):
            result = session.execute(tool, args)
            assert result.success, result
            return result.payload

        assert "request_decide" not in {tool.id for tool in session.tools()}
        (trip,) = call("trips_search", filters={"receipt_reference": "LR-5584"})[
            "records"
        ]
        assert call("requests_search", filters={"trip_id": trip["id"]})["records"] == []
        routing = {
            "id": case["id"],
            "changes": {key: value for key, value in case.items() if key != "id"},
        }
        for key, value, code in [
            ("trip_id", "unknown", "invalid_record"),
            ("queue", "driver_operations", "permission_denied"),
        ]:
            bad = routing | {"changes": routing["changes"] | {key: value}}
            assert session.execute("case_route", bad).error.code == code
            assert session.state()["domain"]["support_cases"] == [unassigned]
        assert call("case_route", **routing) == case
        values = {key: value for key, value in REQUEST.items() if key != "id"}
        for status in ["approved", "settled", "rejected"]:
            bad = {"values": values | {"billing_status": status}}
            assert (
                session.execute("request_create", bad).error.code == "permission_denied"
            )
        pending = call("request_create", values=values)
        assert pending["billing_status"] == "pending"
        assert (
            session.execute("request_create", {"values": values}).error.code
            == "duplicate_adjustment"
        )
        settle = {"id": pending["id"], "changes": {"billing_status": "settled"}}
        assert (
            session.execute("request_decide", settle).error.code == "permission_denied"
        )
        assert (
            session.execute("request_decide", settle | {"role": "billing"}).error.code
            == "invalid_arguments"
        )
        with session.acting_as("billing"):
            assert "request_create" not in {tool.id for tool in session.tools()}
            assert call("case_get", id=case["id"]) == case
            assert (
                session.execute("request_create", {"values": values}).error.code
                == "permission_denied"
            )
            assert (
                session.execute("request_decide", settle).error.code
                == "permission_denied"
            )
            approved = call(
                "request_decide",
                id=pending["id"],
                changes={"billing_status": "approved"},
            )
            assert approved["billing_status"] == "approved"
            assert call("request_decide", **settle)["billing_status"] == "settled"
            assert (
                session.execute("request_decide", settle).error.code
                == "permission_denied"
            )
        (observed,) = call("requests_search", filters={"trip_id": trip["id"]})[
            "records"
        ]
        assert observed == values | {"id": pending["id"], "billing_status": "settled"}
        assert (
            session.execute("request_create", {"values": values}).error.code
            == "duplicate_adjustment"
        )
        assert [(r["role"], r["tool_id"]) for r in session.trace] == [
            ("support", "trips_search"),
            ("support", "requests_search"),
            ("support", "case_route"),
            ("support", "request_create"),
            ("billing", "case_get"),
            ("billing", "request_decide"),
            ("billing", "request_decide"),
            ("support", "requests_search"),
        ]
        session.reset()
        assert session.trace == [] and session.state()["domain"] == initial


def test_only_operator_grants_can_authorize_non_text_updates():
    from agent_world_studio.config import BusinessSpec
    from agent_world_studio.generation.world.domain_model import _GeneratedDomainModel

    domain = TAXI["domain"]
    proposed = {k: v for k, v in domain.items() if k != "write_permissions"}
    business = BusinessSpec(
        name="Taxi",
        description="Support and Billing",
        applications={"provider": "automationbench"},
        entities=[
            {"support_cases": "Support routes cases."},
            {"adjustment_requests": "Support requests. Billing settles."},
        ],
        policies=[POLICY],
    )
    with pytest.raises(ValueError, match="declared string field"):
        _GeneratedDomainModel.model_validate(proposed, context=business)
    with pytest.raises(ValueError, match="Only the business configuration"):
        _GeneratedDomainModel.model_validate(domain, context=business)
    trusted = BusinessSpec.model_validate(
        business.model_dump() | {"write_permissions": domain["write_permissions"]}
    )
    approved = _GeneratedDomainModel.model_validate(proposed, context=trusted)
    assert approved.write_permissions == trusted.write_permissions
