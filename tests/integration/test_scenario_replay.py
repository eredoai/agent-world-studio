import asyncio
from pathlib import Path

import pytest

from agent_world_studio.app_providers import list_providers
from agent_world_studio.config import parse_world_config
from agent_world_studio.generation.state import NegativeCase, _scenario
from agent_world_studio.generation.state.records import ScenarioContent
from agent_world_studio.runtime.world import load_world
from agent_world_studio.scenarios import BundleValidationReport, EmailSent, FieldEquals
from agent_world_studio.task_plans import TaskPlans
from agent_world_studio.verification import validate_replays

pytestmark = pytest.mark.provider
FIXTURES = Path(__file__).parents[1] / "fixtures"


class FixtureGenerator:
    async def generate(self, *, response_model, validation_context, **settings):
        if response_model is ScenarioContent:
            _, layout, evidence = validation_context
            records = {
                role: {"status": "paid", "note": "Awaiting instructions"}
                if entity == "orders"
                else {"name": "Nora Campos"}
                for role, entity in layout.entities.items()
            }
            if layout.branch and layout.branch.value_is_fixed:
                records[layout.branch.role][layout.branch.field] = (
                    layout.branch.current_value
                )
            data = {
                "records": records,
                "evidence": {role: f"Use {role} entrance" for role in evidence},
            }
        elif response_model is NegativeCase:
            data = {"wrong_value": "Use the loading ramp"}
        else:
            raise AssertionError(f"Unexpected generation request {response_model}")
        return response_model.model_validate(data, context=validation_context)


@pytest.mark.parametrize(("family_index", "variant"), [(0, 1), (0, 2), (1, 1)])
def test_scenario_binds_readable_facts_and_replays_in_isolated_sessions(
    atlas_world_dir: Path, family_index: int, variant: int
):
    if not any(p.available and p.id == "automationbench" for p in list_providers()):
        pytest.skip("Install automationbench for real scenario replay")
    world = load_world(atlas_world_dir)
    config = parse_world_config(
        (FIXTURES.parents[1] / "configs/examples/logistics.yaml").read_bytes()
    )
    family = TaskPlans.model_validate_json(
        (FIXTURES / "task_plans/atlas_logistics/tasks.json").read_bytes()
    ).families[family_index]
    report = BundleValidationReport(
        status="unverified",
        attempted=0,
        accepted=0,
        rejected=0,
        families=[],
        rejections={},
        model_versions={},
        prompt_versions={},
        seed=13,
    )
    item = asyncio.run(
        _scenario(
            world, family, family.plans[0], variant, config, FixtureGenerator(), report
        )
    )
    result = validate_replays(world, item)
    assert {r.case: r.score for r in result.replays} == {
        "reference": 1,
        "wrong_outcome": 0,
        "no_op": 0,
        "unrelated_mutation": 0,
    }
    assert result.replays[-1].assertions[-1].passed is False
    expected_instruction = family.plans[0].instruction_template
    for role, locator in item.references["roles"].items():
        expected_instruction = expected_instruction.replace(
            "{{ " + role + "_id }}", locator
        )
    assert item.task.instruction == expected_instruction
    if family_index == 0:
        branch = item.scenario.branch
        condition = family.plans[0].outcome_intents[0].condition
        assert branch.source == condition.source and branch.equals == condition.equals
        record = item.references["records"][branch.source.role]
        row = next(
            r for r in item.domain_rows[record["entity"]] if r["id"] == record["id"]
        )
        assert branch.observed == row[branch.source.field]
        assert branch.matches is (variant == 1)
        assert branch.selected_source == (
            family.plans[0].outcome_intents[0].value_from
            if branch.matches
            else condition.otherwise
        )
        required = (
            "Use confirmation entrance" if variant == 1 else "Use request entrance"
        )
        assert isinstance(item.verifier.assertions[0], FieldEquals)
        assert item.verifier.assertions[0].expected == required
        assert required not in item.task.instruction
    else:
        assert "branch" not in item.scenario.model_dump(mode="json")
        assert isinstance(item.verifier.assertions[0], EmailSent)
        assert item.verifier.assertions[0].body == "paid"
        assert item.verifier.assertions[0].recipient not in item.task.instruction


@pytest.mark.subprocess_provider
def test_env0_evidence_and_exact_recipient_scoring():
    from contextlib import closing

    from agent_world_studio.app_providers import get_provider
    from agent_world_studio.app_providers.contracts import ToolSuccess
    from agent_world_studio.generation.state.applications import (
        build_evidence,
        observed_evidence,
    )
    from agent_world_studio.models import (
        ResolvedProviderConfig,
        ServiceSpec,
        ServicesSpec,
    )
    from agent_world_studio.scenarios import PreserveUnrelated, VerifierSpec
    from agent_world_studio.task_plans import EvidencePresent
    from agent_world_studio.verification import verify

    if not any(p.available and p.id == "env0" for p in list_providers()):
        pytest.skip("Install env0 for real scenario replay")
    provider = get_provider("env0")
    services = ServicesSpec(
        services=[
            ServiceSpec(
                id=app,
                category=category,
                provider=provider.id,
                app=app,
                purpose=category,
            )
            for app, category in (("gmail", "email"), ("slack", "messaging"))
        ]
    )
    evidence = [
        EvidencePresent(
            type="evidence_present",
            role=role,
            service_id=app,
            subject_role="order",
            description=description,
        )
        for role, app, description in (
            ("request", "gmail", "Request from dispatch"),
            ("notice", "slack", "Delivery instructions"),
        )
    ]
    ids = {"order": "ORD001"}
    seed, facts = build_evidence(
        provider.id,
        services,
        evidence,
        {"request": "Where is my parcel?", "notice": "Dock four."},
        ids,
        "env0-fixture",
    )
    config = ResolvedProviderConfig(provider=provider.id, version=provider.version)
    with closing(provider.create(config, services.services, seed)) as session:
        start = {"domain": {}, "provider": session.state()}
        for role, app, tool, args in (
            (
                "request",
                "gmail",
                "gmail_get_email_by_id",
                {"message_id": ids["request"]},
            ),
            (
                "notice",
                "slack",
                "slack_list_channel_messages",
                {"channel": ids["notice"]},
            ),
        ):
            result = session.execute(tool, args)
            assert isinstance(result, ToolSuccess)
            assert observed_evidence(provider.id, app, result.payload) == facts[role]
        recipient = facts["request"]["sender"]
        verifier = VerifierSpec(
            provider=provider.id,
            assertions=[
                EmailSent(id="reply", recipient=recipient, body="Dock four."),
                PreserveUnrelated(id="preserve"),
            ],
        )
        assert verify(verifier=verifier, initial=start, final=start).score == 0
        assert isinstance(
            session.execute(
                "gmail_send_email",
                {"to": recipient, "subject": "Delivery", "body": "Dock four."},
            ),
            ToolSuccess,
        )
        assert (
            verify(
                verifier=verifier,
                initial=start,
                final={"domain": {}, "provider": session.state()},
            ).score
            == 1
        )
        assert isinstance(
            session.execute(
                "slack_send_channel_message",
                {"channel": ids["notice"], "text": "Unexpected change"},
            ),
            ToolSuccess,
        )
        assert (
            verify(
                verifier=verifier,
                initial=start,
                final={"domain": {}, "provider": session.state()},
            ).score
            == 0
        )
        session.reset()
        assert session.state() == start["provider"]


def test_generate_relocate_and_replay_a_reply_only_bundle(
    reviewed_task_world: Path,
    reviewed_task_plans: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from copy import deepcopy
    import json
    from threading import Barrier
    import yaml

    from agent_world_studio.app_providers.contracts import ToolFailure
    from agent_world_studio.artifacts import hash_file
    from agent_world_studio.cli import main
    from agent_world_studio.generation.state import generate_scenarios
    from agent_world_studio.runtime.bundle import load_bundle
    from agent_world_studio.verification import verify
    from agent_world_studio.verification.replay import call

    config = yaml.safe_load(
        (FIXTURES.parents[1] / "configs/examples/logistics.yaml").read_bytes()
    )
    config["tasks"] = {"families": 2, "plans_per_family": 1}
    config["scenarios"] = {"variants_per_plan": 1}
    config_path = tmp_path / "world.yaml"
    config_path.write_text(yaml.safe_dump(config))
    plans = reviewed_task_plans
    families = json.loads((plans / "tasks.json").read_bytes())["families"]
    all_plans = [plan for family in families for plan in family["plans"]]
    reply_plan = next(
        plan
        for plan in all_plans
        if any(intent.get("reply_to_role") for intent in plan["outcome_intents"])
    )
    monkeypatch.delenv("GENERATION_API_KEY", raising=False)
    world_hash = hash_file(reviewed_task_world / "manifest.json")
    plan_hash = hash_file(plans / "manifest.json")
    out = asyncio.run(
        generate_scenarios(
            world_path=reviewed_task_world,
            plans_path=plans,
            config=config_path,
            output_dir=tmp_path / "bundles",
            generator=FixtureGenerator(),
        )
    )
    assert hash_file(reviewed_task_world / "manifest.json") == world_hash
    assert hash_file(plans / "manifest.json") == plan_hash
    moved = out.rename(tmp_path / "relocated")
    main(["validate", "--bundle", str(moved)])
    assert json.loads(capsys.readouterr().out)["replayed"] == len(all_plans)
    bundle = load_bundle(moved)
    scenario_id = reply_plan["id"] + "-v001"
    item = bundle.scenario(scenario_id)
    policy = next(
        p for p in bundle.world.company.policies if p.id == "thread_continuity"
    )
    assert policy.text in item.task.instruction
    assert item.verifier.policy_assertions == {policy.id: "sent_email"}
    assert {r.case: r.score for r in validate_replays(bundle.world, item).replays} == {
        "reference": 1,
        "no_op": 0,
        "wrong_outcome": 0,
        "unrelated_mutation": 0,
    }
    ready = Barrier(2, timeout=10)

    def episode(mutate: bool) -> int:
        with bundle.open_session(scenario_id) as session:
            initial = session.state()
            assert set(t.id for t in session.tools()) == set(
                reply_plan["allowed_tool_ids"]
            )
            assert isinstance(session.execute("company_email.send", {}), ToolFailure)
            if mutate:
                for action in item.reference_solution.actions:
                    call(session, action)
            ready.wait()
            final = session.state()
            result = verify(verifier=item.verifier, initial=initial, final=final)
            if mutate:
                assert result.score == 1
                # An otherwise identical new email in another thread is insufficient.
                independent = deepcopy(final)
                independent["provider"]["gmail"]["messages"][-1]["thread_id"] = (
                    "different-thread"
                )
                incorrect = verify(
                    verifier=item.verifier, initial=initial, final=independent
                )
                assert incorrect.score == 0
                assert (
                    next(
                        r
                        for r in incorrect.assertions
                        if r.id == item.verifier.policy_assertions[policy.id]
                    ).passed
                    is False
                )
            session.reset()
            assert session.state() == initial
            return result.score

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(episode, [True, False])) == [1, 0]

    unlisted = moved / "scenarios" / scenario_id / "unlisted.txt"
    unlisted.write_text("unhashed")
    with pytest.raises(ValueError, match="inventory|hash"):
        load_bundle(moved)
    unlisted.unlink()
    (moved / "scenarios" / scenario_id / "verifier.json").write_text("{}")
    with pytest.raises(ValueError, match="inventory|hash"):
        load_bundle(moved)


def test_declared_chronology_generation_and_offline_republication(
    reviewed_task_world: Path,
    reviewed_task_plans: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    import json
    import yaml
    from datetime import datetime
    from agent_world_studio import revalidate_scenarios
    from agent_world_studio.artifacts import digest_json, hash_file
    from agent_world_studio.cli import main
    from agent_world_studio.generation.state import generate_scenarios
    from agent_world_studio.llm.client import InvalidModelResponse
    from agent_world_studio.runtime.bundle import (
        begin_bundle,
        load_bundle,
        publish_bundle,
        write_scenario,
    )

    rule = {
        "id": "paid_booked_before_today",
        "entity": "orders",
        "when": {"field": "status", "equals": "paid"},
        "date_field": "note",
        "relation": "before_clock_date",
    }
    config = yaml.safe_load(
        (FIXTURES.parents[1] / "configs/examples/logistics.yaml").read_bytes()
    )
    config["scenarios"] = {"variants_per_plan": 2}
    original_config = tmp_path / "baseline.yaml"
    original_config.write_text(yaml.safe_dump(config))
    config["scenarios"]["chronology"] = [rule]
    ruled_config = tmp_path / "reviewed.yaml"
    ruled_config.write_text(yaml.safe_dump(config))

    class Dated(FixtureGenerator):
        async def generate(self, *, response_model, validation_context, **settings):
            content = await super().generate(
                response_model=response_model,
                validation_context=validation_context,
                **settings,
            )
            if response_model is not ScenarioContent:
                return content
            if "dispatch_thread_reply_001-v002" in settings["user_prompt"]:
                raise InvalidModelResponse("model rejected one case")
            if rule["id"] in settings["user_prompt"]:
                assert "scenario_clock" in settings["user_prompt"]
                assert "before_clock_date" in settings["user_prompt"]
            _, layout, _ = validation_context
            content.records["order"].pop("note")
            offset = 1 if layout.branch and not layout.branch.matches else -1
            values = content.model_dump()
            values["sampling"] = [
                {
                    "name": "booked",
                    "type": "date",
                    "minimum": offset,
                    "maximum": offset,
                    "bindings": [{"role": "order", "field": "note"}],
                }
            ]
            return response_model.model_validate(values, context=validation_context)

    def generate(config_path, name):
        return asyncio.run(
            generate_scenarios(
                world_path=reviewed_task_world,
                plans_path=reviewed_task_plans,
                config=config_path,
                output_dir=tmp_path / name,
                generator=Dated(),
            )
        )

    generated = load_bundle(generate(original_config, "generated"))
    original = begin_bundle(
        world_path=reviewed_task_world,
        plans_path=reviewed_task_plans,
        output_dir=tmp_path / "legacy_source",
    )
    legacy_clock = datetime.fromisoformat("2027-02-11T12:00:00+00:00")
    for key in generated.manifest.scenario_ids:
        item = generated.scenario(key)
        if key == "dispatch_thread_reply_001-v001":
            # Legacy bundles can carry their own clock solely in the native seed.
            item.provider_seed["meta"]["current_time"] = legacy_clock.isoformat()
            item.scenario.state_revision = digest_json(
                {
                    "domain": item.domain_rows,
                    "provider": item.provider_seed,
                    "references": item.references,
                }
            )
            item.validation_report = validate_replays(generated.world, item)
        write_scenario(original, item)
    publish_bundle(original, generated.report)
    snapshot = {
        p.relative_to(original): hash_file(p)
        for p in original.rglob("*")
        if p.is_file()
    }
    source = load_bundle(original)
    assert source.report.accepted == 5 and source.report.rejected == 1
    direct = load_bundle(generate(ruled_config, "generated_with_rule"))
    target = tmp_path / "reviewed"
    main(
        [
            "revalidate-scenarios",
            "--bundle",
            str(original),
            "--config",
            str(ruled_config),
            "--output",
            str(target),
        ]
    )
    assert json.loads(capsys.readouterr().out)["output"] == str(target)
    reviewed = load_bundle(target)
    assert reviewed.manifest.scenario_ids == direct.manifest.scenario_ids
    assert reviewed.report.rejections == direct.report.rejections
    assert (
        reviewed.report.attempted,
        reviewed.report.accepted,
        reviewed.report.rejected,
    ) == (6, 4, 2)
    assert reviewed.report.source_bundle_revision == source.manifest.bundle_revision
    assert (
        reviewed.report.prompt_versions,
        reviewed.report.model_versions,
        reviewed.report.seed,
        reviewed.report.generation,
    ) == (
        source.report.prompt_versions,
        source.report.model_versions,
        source.report.seed,
        source.report.generation,
    )
    assert (
        "expected an ISO date before"
        in reviewed.report.rejections["dispatch_note_001-v002"]
    )
    proof = reviewed.scenario(
        "dispatch_thread_reply_001-v001"
    ).validation_report.chronology[0]
    assert proof.rule_id == rule["id"] and proof.observed_date < proof.clock_date
    assert proof.clock_date == legacy_clock.date()
    assert (
        reviewed.scenario("dispatch_thread_reply_001-v001").scenario.clock
        == legacy_clock
    )
    main(["validate", "--bundle", str(target)])
    assert json.loads(capsys.readouterr().out)["replayed"] == 4
    assert {
        p.relative_to(original): hash_file(p)
        for p in original.rglob("*")
        if p.is_file()
    } == snapshot
    successor = revalidate_scenarios(
        bundle_path=target, config=original_config, output_dir=tmp_path / "successor"
    )
    updated = load_bundle(successor).report
    assert (
        updated.chronology == reviewed.report.chronology
        and updated.rejections == reviewed.report.rejections
    )
    assert updated.source_bundle_revision == reviewed.manifest.bundle_revision
    config["scenarios"]["chronology"][0]["when"]["equals"] = "shipped"
    ruled_config.write_text(yaml.safe_dump(config))
    with pytest.raises(ValueError, match="cannot be replaced"):
        revalidate_scenarios(
            bundle_path=target, config=ruled_config, output_dir=tmp_path / "weakened"
        )
    with pytest.raises(ValueError, match="outside"):
        revalidate_scenarios(
            bundle_path=original, config=ruled_config, output_dir=original / "nested"
        )


def test_invalid_scenario_does_not_hide_provider_outage(
    reviewed_task_world: Path, reviewed_task_plans: Path, tmp_path: Path
) -> None:
    import json
    import yaml
    from agent_world_studio.generation.state import generate_scenarios
    from agent_world_studio.llm.client import GenerationError, InvalidModelResponse

    class InvalidClue(FixtureGenerator):
        async def generate(self, *, response_model, validation_context, **settings):
            if (
                response_model is ScenarioContent
                and "confirmation" in validation_context[2]
            ):
                raise InvalidModelResponse(
                    "Invalid dispatch facts after bounded repair"
                )
            return await super().generate(
                response_model=response_model,
                validation_context=validation_context,
                **settings,
            )

    class UnavailableEndpoint:
        async def generate(self, **kwargs):
            raise GenerationError("Could not reach model endpoint")

    data = yaml.safe_load(
        (FIXTURES.parents[1] / "configs/examples/logistics.yaml").read_bytes()
    )
    data["scenarios"] = {"variants_per_plan": 1}
    cfg = tmp_path / "world.yaml"
    cfg.write_text(yaml.safe_dump(data))
    inputs = dict(
        world_path=reviewed_task_world, plans_path=reviewed_task_plans, config=cfg
    )
    partial = asyncio.run(
        generate_scenarios(
            **inputs, output_dir=tmp_path / "valid", generator=InvalidClue()
        )
    )
    accepted = json.loads((partial / "validation_report.json").read_bytes())
    assert accepted["attempted"] == accepted["accepted"] + accepted["rejected"] == 3
    assert accepted["rejections"] == {
        "dispatch_note_001-v001": "Invalid dispatch facts after bounded repair"
    }
    assert (partial / "manifest.json").exists()
    failed = tmp_path / "outage"
    with pytest.raises(GenerationError, match="endpoint"):
        asyncio.run(
            generate_scenarios(
                **inputs, output_dir=failed, generator=UnavailableEndpoint()
            )
        )
    report = json.loads((failed / "validation_report.json").read_bytes())
    assert report["status"] == "failed" and report["rejected"] == 0
    assert not (failed / "manifest.json").exists()


def test_scenario_mcp_displays_saved_thread_policy_and_only_public_tools(
    reviewed_task_world: Path,
    reviewed_task_plans: Path,
):
    sdk = pytest.importorskip("mcp")
    from agent_world_studio.runtime.server import create_server
    from agent_world_studio.task_plans import TaskPlans

    world = load_world(reviewed_task_world)
    families = TaskPlans.model_validate_json(
        (reviewed_task_plans / "tasks.json").read_bytes()
    ).families
    family = next(family for family in families if family.id == "dispatch_thread_reply")
    config = parse_world_config(
        (FIXTURES.parents[1] / "configs/examples/logistics.yaml").read_bytes()
    )
    report = BundleValidationReport(
        status="unverified",
        attempted=0,
        accepted=0,
        rejected=0,
        families=[],
        rejections={},
        seed=42,
        model_versions={},
        prompt_versions={},
    )

    async def inspect():
        item = await _scenario(
            world, family, family.plans[0], 1, config, FixtureGenerator(), report
        )
        policy = next(p for p in world.company.policies if p.id == "thread_continuity")
        with world.open_session(
            domain_seed=item.domain_rows,
            provider_seed=item.provider_seed,
            allowed_tool_ids=item.task.allowed_tool_ids,
        ) as session:
            async with sdk.Client(
                create_server(session, instruction=item.task.instruction),
                read_timeout_seconds=5,
            ) as client:
                assert client.instructions == item.task.instruction
                assert policy.text in client.instructions
                assert client.server_capabilities.resources is None
                assert client.server_capabilities.prompts is None
                listing = await client.list_tools()
                assert {t.name for t in listing.tools} == set(
                    item.task.allowed_tool_ids
                )
                exposed = client.instructions + listing.model_dump_json()
                for private in (
                    str(reviewed_task_world.parent),
                    "verifier.json",
                    "reference_solution.json",
                    "seed_data/",
                    "policy_assertions",
                ):
                    assert private not in exposed
                for name in ("state", "verify", "reset", "company_email.send"):
                    with pytest.raises(sdk.MCPError, match="Unknown tool"):
                        await client.call_tool(name, {})

    asyncio.run(inspect())


@pytest.mark.parametrize(
    ("modified", "reason"),
    [
        ("public_rule", "missing the saved text"),
        ("policy_ids", "Verifier policy IDs"),
        ("verified_message", "does not check a reply to the seeded message"),
        ("sender", "does not check a reply to the seeded message"),
        ("seed", "Expected one original Gmail message"),
        ("observed_branch", "Realized branch disagrees"),
        ("selected_source", "Realized branch disagrees"),
    ],
)
def test_bundle_loader_checks_policy_and_branch_semantics_after_valid_rehash(
    reviewed_task_world: Path,
    reviewed_task_plans: Path,
    tmp_path: Path,
    modified: str,
    reason: str,
):
    import yaml
    from agent_world_studio.artifacts import (
        artifact_revision,
        digest_json,
        hash_file,
        write_json,
    )
    from agent_world_studio.generation.state import generate_scenarios
    from agent_world_studio.runtime.bundle import load_bundle

    config = yaml.safe_load(
        (FIXTURES.parents[1] / "configs/examples/logistics.yaml").read_bytes()
    )
    config["scenarios"] = {"variants_per_plan": 1}
    path = tmp_path / "world.yaml"
    path.write_text(yaml.safe_dump(config))
    root = asyncio.run(
        generate_scenarios(
            world_path=reviewed_task_world,
            plans_path=reviewed_task_plans,
            config=path,
            generator=FixtureGenerator(),
            output_dir=tmp_path / "bundle",
        )
    )
    bundle = load_bundle(root)
    item = next(
        bundle.scenario(i)
        for i in bundle.manifest.scenario_ids
        if (
            bundle.scenario(i).scenario.branch
            if modified in {"observed_branch", "selected_source"}
            else bundle.scenario(i).verifier.policy_assertions
        )
    )
    folder = root / "scenarios" / item.scenario.id
    if modified == "public_rule":
        item.task.instruction = "Respond to the customer."
    elif modified == "policy_ids":
        item.verifier.policy_assertions.clear()
    elif modified == "verified_message":
        item.verifier.assertions[0].reply_to_message_id = "other-message"
    elif modified == "sender":
        item.verifier.assertions[0].recipient = "other@example.test"
    elif modified == "observed_branch":
        item.scenario.branch.observed = "different state"
    elif modified == "selected_source":
        item.scenario.branch.selected_source = item.scenario.branch.source
    else:
        item.provider_seed["gmail"]["messages"] = []
    write_json(folder / "task.json", item.task)
    write_json(folder / "verifier.json", item.verifier)
    write_json(folder / "seed_data/applications/provider.json", item.provider_seed)
    item.scenario.verifier_revision = digest_json(item.verifier.model_dump(mode="json"))
    item.scenario.state_revision = digest_json(
        {
            "domain": item.domain_rows,
            "provider": item.provider_seed,
            "references": item.references,
        }
    )
    write_json(folder / "scenario.json", item.scenario)
    manifest = bundle.manifest
    manifest.artifact_hashes = {
        name: hash_file(root / name) for name in manifest.artifact_hashes
    }
    manifest.bundle_revision = artifact_revision(manifest.artifact_hashes)
    write_json(root / "manifest.json", manifest)
    with pytest.raises(ValueError, match=reason):
        load_bundle(root)


def test_nullable_branch_reads_the_actual_initial_value(atlas_world_dir: Path):
    from agent_world_studio.generation.state.records import business_rows, layout_for
    from agent_world_studio.models import DomainModel

    domain = DomainModel.model_validate_json(
        (atlas_world_dir / "domain_model.json").read_bytes()
    )
    plan = (
        TaskPlans.model_validate_json(
            (FIXTURES / "task_plans/atlas_logistics/tasks.json").read_bytes()
        )
        .families[0]
        .plans[0]
    )
    effect = plan.outcome_intents[0]
    effect.condition.source.field = "note"
    effect.condition.equals = "OK to release"
    layout = layout_for(domain, plan)
    records = {
        role: {"status": "paid"} if entity == "orders" else {"name": "Sam"}
        for role, entity in layout.entities.items()
    }
    content = ScenarioContent.model_validate(
        {
            "records": records,
            "evidence": {"request": "Dock 1", "confirmation": "Dock 2"},
        },
        context=(domain, layout, {"request", "confirmation"}),
    )
    _, _, facts = business_rows(
        domain, plan, layout, content, "nullable-branch", variant=2
    )
    assert facts["order"]["note"] is None


def test_atlas_materializes_linked_amounts_dates_and_message_facts(atlas_bundle: Path):
    from datetime import date
    from decimal import Decimal
    import json
    from agent_world_studio.artifacts import hash_file, write_json
    from agent_world_studio.runtime.world import world_revision

    if not any(p.available and p.id == "automationbench" for p in list_providers()):
        pytest.skip("Install automationbench for real scenario replay")
    domain_path = atlas_bundle / "domain_model.json"
    domain = json.loads(domain_path.read_bytes())
    fields = domain["entities"]["orders"]["fields"]
    for name, kind in {
        "invoice_total": "number",
        "total_cents": "integer",
        "issued": "string",
        "due": "string",
    }.items():
        fields[name] = {"type": kind, "required": True}
    write_json(domain_path, domain)
    manifest_path = atlas_bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["artifact_hashes"]["domain_model.json"] = hash_file(domain_path)
    manifest["world_revision"] = world_revision(manifest["artifact_hashes"])
    write_json(manifest_path, manifest)
    world = load_world(atlas_bundle)
    config = parse_world_config(
        (FIXTURES.parents[1] / "configs/examples/logistics.yaml").read_bytes()
    )
    family = TaskPlans.model_validate_json(
        (FIXTURES / "task_plans/atlas_logistics/tasks.json").read_bytes()
    ).families[0]

    class InvoiceGenerator(FixtureGenerator):
        async def generate(self, *, response_model, validation_context, **settings):
            if response_model is not ScenarioContent:
                return await super().generate(
                    response_model=response_model,
                    validation_context=validation_context,
                    **settings,
                )
            _, layout, _ = validation_context
            records = {
                role: {"status": "paid", "note": "Awaiting details"}
                if entity == "orders"
                else {"name": "Sam"}
                for role, entity in layout.entities.items()
            }
            if layout.branch and layout.branch.value_is_fixed:
                records[layout.branch.role][layout.branch.field] = (
                    layout.branch.current_value
                )
            return ScenarioContent.model_validate(
                {
                    "records": records,
                    "evidence": {
                        "request": "Confirm invoice {{ order.invoice_total }} due {{ order.due }}",
                        "confirmation": "Received {{ order.total_cents }} cents on {{ order.issued }}",
                    },
                    "sampling": [
                        {
                            "type": "date",
                            "name": "billing_cycle",
                            "minimum": -40,
                            "maximum": -30,
                            "bindings": [
                                {"role": "order", "field": "issued"},
                                {
                                    "role": "order",
                                    "field": "due",
                                    "days_after_start": 14,
                                },
                            ],
                        },
                        {
                            "type": "amount",
                            "name": "invoice",
                            "minimum": 1100,
                            "maximum": 9900,
                            "decimal_places": 2,
                            "bindings": [
                                {
                                    "role": "order",
                                    "field": "invoice_total",
                                    "unit": "major",
                                },
                                {
                                    "role": "order",
                                    "field": "total_cents",
                                    "unit": "minor",
                                },
                            ],
                        },
                    ],
                },
                context=validation_context,
            )

    def build(variant):
        report = BundleValidationReport(
            status="unverified",
            attempted=0,
            accepted=0,
            rejected=0,
            families=[],
            rejections={},
            seed=42,
            model_versions={},
            prompt_versions={},
        )
        return asyncio.run(
            _scenario(
                world,
                family,
                family.plans[0],
                variant,
                config,
                InvoiceGenerator(),
                report,
            )
        )

    first = build(1)
    duplicate = build(1)
    other = build(2)
    assert first.scenario.state_revision == duplicate.scenario.state_revision
    assert first.scenario.state_revision != other.scenario.state_revision
    amounts = []
    for item in (first, other):
        target = next(
            row
            for row in item.domain_rows["orders"]
            if row["id"] == item.references["roles"]["order"]
        )
        assert (
            date.fromisoformat(target["due"]) - date.fromisoformat(target["issued"])
        ).days == 14
        assert Decimal(str(target["invoice_total"])) * 100 == target["total_cents"]
        assert 1100 <= target["total_cents"] <= 9900
        amounts.append(target["invoice_total"])
        messages = item.provider_seed["gmail"]["messages"]
        assert any(
            str(target["invoice_total"]) in m["body_plain"]
            and target["due"] in m["body_plain"]
            for m in messages
        )
        assert item.validation_report.replays[0].score == 1
        assert {g["name"] for g in item.scenario.sampling} == {
            "billing_cycle",
            "invoice",
        }
    assert amounts[0] != amounts[1]


def test_false_enum_branch_preserves_authoritative_record_and_native_evidence(
    atlas_world_dir: Path,
):
    from copy import deepcopy
    from pydantic import ValidationError
    from agent_world_studio.generation.state.applications import build_evidence
    from agent_world_studio.generation.state.records import (
        bind_evidence,
        business_rows,
        layout_for,
        plan_branch,
    )
    from agent_world_studio.models import DomainModel, ServicesSpec
    from agent_world_studio.task_plans import EvidencePresent

    domain = DomainModel.model_validate_json(
        (atlas_world_dir / "domain_model.json").read_bytes()
    )
    domain.entities["orders"].fields["status"].values = ["draft", "issued", "overdue"]
    family = TaskPlans.model_validate_json(
        (FIXTURES / "task_plans/atlas_logistics/tasks.json").read_bytes()
    ).families[0]
    plan = family.plans[0]
    effect = plan.outcome_intents[0]
    effect.condition.equals = "overdue"
    layout = layout_for(domain, plan)
    layout.branch = plan_branch(
        domain, layout.entities, effect, variant=2, seed="invoice"
    )
    assert layout.branch.matches is False and layout.branch.current_value == "issued"
    assert layout.branch.selected_source == effect.condition.otherwise
    clue = "Your document is currently {{order.status}}."
    proposal = {
        "records": {
            "order": {"status": "issued", "note": "Awaiting confirmation"},
            "_related_customers": {"name": "Sam"},
        },
        "evidence": {
            "request": clue,
            "confirmation": "Please confirm the delivery time.",
        },
    }
    context = (domain, layout, {"request", "confirmation"})
    content = ScenarioContent.model_validate(proposal, context=context)
    _, ids, facts = business_rows(
        domain, plan, layout, content, seed="invoice", variant=2
    )
    services = ServicesSpec.model_validate_json(
        (atlas_world_dir / "services.json").read_bytes()
    )
    requirements = [
        req for req in plan.initial_conditions if isinstance(req, EvidencePresent)
    ]
    seed, _ = build_evidence(
        "automationbench",
        services,
        requirements,
        bind_evidence(content.evidence, facts),
        ids,
        "invoice",
    )
    assert facts["order"]["status"] == "issued"
    assert any(
        m["body_plain"] == "Your document is currently issued."
        for m in seed["gmail"]["messages"]
    )
    assert {m["subject"] for m in seed["gmail"]["messages"]} == {"Case " + ids["order"]}
    altered = deepcopy(proposal)
    altered["records"]["order"]["status"] = "draft"
    with pytest.raises(ValidationError, match="fixed branch fact"):
        ScenarioContent.model_validate(altered, context=context)
    altered = deepcopy(proposal)
    altered["evidence"]["request"] = "Your document is currently draft."
    with pytest.raises(ValidationError, match="literal status labels"):
        ScenarioContent.model_validate(altered, context=context)
