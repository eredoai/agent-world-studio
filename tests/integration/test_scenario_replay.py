import asyncio
import tomllib
from pathlib import Path

import pytest
import tomli_w
from scenario_fixtures import FixtureGenerator

from agent_world_studio.app_providers import list_providers
from agent_world_studio.config import parse_world_config
from agent_world_studio.generation.state.cases import generate_case
from agent_world_studio.generation.state.records import ContentRequest, ScenarioContent
from agent_world_studio.runtime.bundle import load_bundle
from agent_world_studio.runtime.world import load_world
from agent_world_studio.scenarios import BundleValidationReport, EmailSent, FieldEquals
from agent_world_studio.task_plans import TaskPlans
from agent_world_studio.verification import validate_replays

pytestmark = pytest.mark.provider


def test_email_side_effect_uses_another_recipient_even_for_reserved_address(
    generated_bundle, reviewed_task_plans
):
    from agent_world_studio.generation.state.cases import NegativeCase, NegativeRequest
    from agent_world_studio.generation.state.reference import build_solution
    from agent_world_studio.verification.replay import call
    from agent_world_studio.verification import verify
    from pydantic import ValidationError

    family = TaskPlans.model_validate_json(
        (reviewed_task_plans / "tasks.json").read_bytes()
    ).families[1]
    plan = family.plans[0]
    bundle = load_bundle(generated_bundle)
    item = bundle.scenario(plan.id + "-v001")
    address = "unrelated@example.test"
    item.provider_seed["gmail"]["messages"][0]["from_"] = address
    item.verifier.assertions[0].recipient = address
    with bundle.world.open_session(
        domain_seed=item.domain_rows,
        provider_seed=item.provider_seed,
        allowed_tool_ids=plan.allowed_tool_ids,
    ) as session:
        before = session.state()
        solution = build_solution(
            world=bundle.world,
            plan=plan,
            effect=plan.outcome_intents[0],
            ids=item.references["roles"],
            session=session,
            wrong_value="incorrect",
            distractor_id="unused",
        )
        for action in solution.side_effect_actions:
            call(session, action)
        score = verify(scenario=item, initial=before, final=session.state())
        assert {a.id for a in score.assertions if not a.passed} == {"unrelated_state"}
    with pytest.raises(ValidationError, match="differ"):
        NegativeCase.model_validate(
            {"wrong_value": " paid "}, context=NegativeRequest(" paid ", None)
        )
    assert (
        NegativeCase.model_validate(
            {"wrong_value": "paid"}, context=NegativeRequest(" paid ", None)
        ).wrong_value
        == "paid"
    )


def test_concurrent_variants_preserve_sequential_seeds_and_replay_results(
    generated_bundle, reviewed_task_world, reviewed_task_plans, tmp_path, monkeypatch
):
    from agent_world_studio.artifacts import hash_file
    from agent_world_studio.generation.state import generate_scenarios

    config = tomllib.loads(
        (FIXTURES.parents[1] / "configs/examples/example.toml").read_text(
            encoding="utf-8"
        )
    )
    config["scenarios"] = {"variants_per_plan": 2, "max_concurrency": 2}
    config_path = tmp_path / "parallel.toml"
    config_path.write_text(tomli_w.dumps(config))

    class Rendezvous(FixtureGenerator):
        active = 0
        peak = 0
        ready = asyncio.Event()

        async def generate(self, *, response_model, **settings):
            if response_model is ScenarioContent:
                self.active += 1
                self.peak = max(self.peak, self.active)
                if self.active == 2:
                    self.ready.set()
                await asyncio.wait_for(self.ready.wait(), 3)
                self.active -= 1
            return await super().generate(response_model=response_model, **settings)

    generator = Rendezvous()
    monkeypatch.delenv("GENERATION_API_KEY", raising=False)
    world_hash = hash_file(reviewed_task_world / "manifest.json")
    plan_hash = hash_file(reviewed_task_plans / "manifest.json")
    root = asyncio.run(
        generate_scenarios(
            world_path=reviewed_task_world,
            plans_path=reviewed_task_plans,
            config=config_path,
            output_dir=tmp_path / "parallel",
            generator=generator,
        )
    )
    assert hash_file(reviewed_task_world / "manifest.json") == world_hash
    assert hash_file(reviewed_task_plans / "manifest.json") == plan_hash
    parallel, serial = load_bundle(root), load_bundle(generated_bundle)
    assert generator.peak == 2
    assert parallel.background == serial.background
    assert parallel.manifest.scenario_ids == serial.manifest.scenario_ids
    assert (
        parallel.report.accepted == serial.report.accepted
        and parallel.report.rejected == 0
    )
    for key in serial.manifest.scenario_ids:
        left, right = parallel.scenario(key), serial.scenario(key)
        assert left.scenario.state_revision == right.scenario.state_revision
        assert [(r.case, r.score) for r in left.validation_report.replays] == [
            (r.case, r.score) for r in right.validation_report.replays
        ]


def test_bundle_and_dashboard_check_the_same_scenario_files(relocated_bundle):
    from agent_world_studio.dashboard.loaders import BundleError
    from agent_world_studio.dashboard.stages import read_bundle, read_scenario
    from agent_world_studio.runtime.bundle_writer import publish_bundle

    root = relocated_bundle
    bundle = load_bundle(root)
    key = bundle.manifest.scenario_ids[0]
    (root / "manifest.json").unlink()
    (root / "scenarios" / ".DS_Store").touch()
    scenario_dir = root / "scenarios" / key
    (scenario_dir / ".before").touch()
    publish_bundle(root, bundle.report)
    assert load_bundle(root).manifest.scenario_ids == bundle.manifest.scenario_ids
    view = read_bundle(root)
    assert read_scenario(view, key)[0] == scenario_dir
    other = bundle.manifest.scenario_ids[1]
    picked = load_bundle(root, scenario_id=other)
    selection = bundle.manifest.scenario_ids[1:]
    selected = load_bundle(root, scenario_ids=selection)
    assert selected.manifest == load_bundle(root).manifest
    assert all(selected.scenario(k) == bundle.scenario(k) for k in selection)
    with pytest.raises(ValueError, match="Unknown scenario"):
        selected.scenario(key)
    assert picked.scenario(other) == bundle.scenario(other)
    with pytest.raises(ValueError, match="requested revision"):
        load_bundle(root, scenario_id=other, expected_revision="0" * 64)
    (scenario_dir / ".after").touch()
    assert load_bundle(root, scenario_ids=selection).scenario(other) == picked.scenario(
        other
    )
    with pytest.raises(ValueError, match="artifact hashes"):
        load_bundle(root, scenario_ids=[key, other])
    with pytest.raises(BundleError, match="inventory"):
        read_scenario(view, key)
    with pytest.raises(ValueError, match="inventory"):
        load_bundle(root)
    with pytest.raises(ValueError, match="inventory"):
        load_bundle(root, scenario_id=key)
    assert load_bundle(root, scenario_id=other).scenario(other) == picked.scenario(
        other
    )
    (root / "world" / ".extra").touch()
    with pytest.raises(ValueError, match="inventory"):
        load_bundle(root, scenario_id=other)


def test_episode_cannot_change_the_bundle_inventory_or_seed(generated_bundle):
    from agent_world_studio.runtime.episode import open_episode

    bundle = load_bundle(generated_bundle)
    expected = bundle.manifest
    key = expected.scenario_ids[0]
    with open_episode(bundle, key) as first:
        first.manifest.scenario_ids.clear()
        first.manifest.artifact_hashes.clear()
        first.manifest.provider_versions.clear()
        first.scenario.domain_rows.clear()
        first.scenario.provider_seed.clear()
        first.scenario.task.allowed_tool_ids.clear()
        first.reset()
        assert first.session.state() == first.initial
        with open_episode(bundle, key) as other:
            assert other.initial == first.initial
            assert other.scenario.task.allowed_tool_ids
            assert other.manifest == expected
    assert bundle.manifest == load_bundle(generated_bundle).manifest


def test_offline_revalidation_counts_only_scenarios_replayed_this_run(
    relocated_bundle, tmp_path
):
    from agent_world_studio.artifacts import write_json
    from agent_world_studio.runtime.bundle_writer import publish_bundle
    from agent_world_studio.runtime.revalidation import revalidate_scenarios

    original = load_bundle(relocated_bundle)
    key, *remaining = original.manifest.scenario_ids
    solution = original.scenario(key).reference_solution
    solution.actions = solution.wrong_actions
    # A saved positive control that no longer achieves the expected outcome.
    (relocated_bundle / "manifest.json").unlink()
    write_json(
        relocated_bundle / "scenarios" / key / "reference_solution.json", solution
    )
    publish_bundle(relocated_bundle, original.report)

    first_path = revalidate_scenarios(
        bundle_path=relocated_bundle, output_dir=tmp_path / "first"
    )
    first = load_bundle(first_path)
    assert first.manifest.scenario_ids == remaining
    report = first.report
    replay = report.revalidation
    assert (replay.attempted, replay.passed, replay.failed) == (
        len(remaining) + 1,
        len(remaining),
        1,
    )
    assert set(replay.rejections) == {key}
    assert "reference scored 0" in replay.rejections[key]
    assert (report.attempted, report.accepted, report.rejected, report.rejections) == (
        original.report.attempted,
        original.report.accepted,
        original.report.rejected,
        original.report.rejections,
    )
    second_path = revalidate_scenarios(
        bundle_path=first_path, output_dir=tmp_path / "second"
    )
    second = load_bundle(second_path)
    assert second.report.source_bundle_revision == first.manifest.bundle_revision
    assert second.report.revalidation.model_dump() == {
        "attempted": len(remaining),
        "passed": len(remaining),
        "failed": 0,
        "rejections": {},
    }


FIXTURES = Path(__file__).parents[1] / "fixtures"


@pytest.mark.parametrize("action", ["send_email_1", "reply_email_1"])
def test_new_email_plan_scores_standalone_answer_through_real_mailbox(
    reviewed_task_world, reviewed_task_plans, action
):
    from pydantic import ValidationError
    from agent_world_studio.generation.state.cases import NegativeCase, NegativeRequest
    from agent_world_studio.generation.tasks.capabilities import PlanningContracts
    from agent_world_studio.generation.tasks.choices import FamilyMenu, PlanChoice
    from agent_world_studio.generation.tasks.validation import check_plan
    from agent_world_studio.verification import verify
    from agent_world_studio.verification.replay import call

    world = load_world(reviewed_task_world)
    contracts = PlanningContracts.from_world(world)
    family = TaskPlans.model_validate_json(
        (reviewed_task_plans / "tasks.json").read_bytes()
    ).families[1]
    menu = FamilyMenu(contracts, family)
    choice = PlanChoice(
        goal="Tell the requester the order status.",
        initial_state_checks=[],
        action=action,
        recipient_from="gmail_1_primary.sender",
        value_from="record_1.status",
    )
    plan = menu.compile(choice, "tell_requester")
    check_plan(contracts, family, plan)
    assert plan.outcome_intents[0].body_match == "standalone"
    assert "greeting and sign-off" in plan.instruction_template
    exact = menu.compile(
        choice.model_copy(update={"body_match": "exact"}), "copy_status"
    )
    assert "entire message body" in exact.instruction_template
    config = parse_world_config(
        (FIXTURES.parents[1] / "configs/examples/example.toml").read_bytes()
    )
    report = BundleValidationReport(
        status="unverified",
        attempted=0,
        accepted=0,
        rejected=0,
        families=[],
        rejections={},
        model_versions={},
        prompt_versions={},
        seed=42,
    )
    case = asyncio.run(
        generate_case(world, family, plan, 1, config, FixtureGenerator(), report)
    )
    target = case.verifier.assertions[0]
    assert isinstance(target, EmailSent) and target.body_match == "standalone"
    assert target.body == "paid"
    greeting = "Hi there,\n\npaid\n\nBest regards,\nAtlas Dispatch"
    with pytest.raises(ValidationError, match="must differ"):
        NegativeCase.model_validate(
            {"wrong_value": greeting},
            context=NegativeRequest("paid", None, "standalone"),
        )
    with world.open_session(
        domain_seed=case.domain_rows,
        provider_seed=case.provider_seed,
        allowed_tool_ids=plan.allowed_tool_ids,
    ) as session:
        before = session.state()
        *reads, send = case.reference_solution.actions
        for read in reads:
            call(session, read)
        call(
            session,
            send.model_copy(update={"arguments": send.arguments | {"body": greeting}}),
        )
        after = session.state()
        assert verify(scenario=case, initial=before, final=after).score == 1
        target.body_match = "exact"
        assert verify(scenario=case, initial=before, final=after).score == 0


@pytest.mark.parametrize(
    ("family_id", "variant"),
    [("dispatch_notes", 1), ("dispatch_notes", 2), ("dispatch_status", 1)],
)
def test_scenario_binds_readable_facts_and_scores_replay_controls(
    generated_bundle: Path, reviewed_task_plans: Path, family_id: str, variant: int
):
    plans = TaskPlans.model_validate_json(
        (reviewed_task_plans / "tasks.json").read_bytes()
    )
    plan = next(f for f in plans.families if f.id == family_id).plans[0]
    item = load_bundle(generated_bundle).scenario(f"{plan.id}-v{variant:03}")
    result = item.validation_report
    assert {r.case: r.score for r in result.replays} == {
        "reference": 1,
        "wrong_outcome": 0,
        "no_op": 0,
        "unrelated_mutation": 0,
    }
    side_effect = next(r for r in result.replays if r.case == "unrelated_mutation")
    assert {a.id for a in side_effect.assertions if not a.passed} == {"unrelated_state"}
    expected_instruction = plan.instruction_template
    for role, locator in item.references["roles"].items():
        expected_instruction = expected_instruction.replace(
            "{{ " + role + "_id }}", locator
        )
    assert item.task.instruction == expected_instruction
    if family_id == "dispatch_notes":
        branch = item.scenario.branch
        condition = plan.outcome_intents[0].condition
        assert branch.source == condition.source and branch.equals == condition.equals
        record = item.references["records"][branch.source.role]
        row = next(
            r for r in item.domain_rows[record["entity"]] if r["id"] == record["id"]
        )
        assert branch.observed == row[branch.source.field]
        assert branch.matches is (variant == 1)
        assert branch.selected_source == (
            plan.outcome_intents[0].value_from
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
def test_env0_evidence_and_exact_recipient_scoring(monkeypatch):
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
    import subprocess

    spawn = subprocess.Popen
    launched = []
    monkeypatch.setenv("GENERATION_API_KEY", "test-generation-secret")
    monkeypatch.setenv("EVAL_API_KEY", "test-evaluation-secret")

    def launch(*args, **kwargs):
        environment = kwargs["env"]
        assert (
            "GENERATION_API_KEY" not in environment
            and "EVAL_API_KEY" not in environment
        )
        launched.append(args[0])
        return spawn(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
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
        assert len(launched) == 2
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
        body = "Café\r\n\r\n"
        expected = EmailSent(id="reply", recipient=recipient, body=body)
        verifier = VerifierSpec(
            provider=provider.id,
            assertions=[expected, PreserveUnrelated(id="preserve")],
        )
        assert verify(verifier=verifier, initial=start, final=start).score == 0
        framed = f"Hi there,\n\n{body}\n\nBest regards,\nDispatch"
        assert session.execute(
            "gmail_send_email", {"to": recipient, "subject": "Delivery", "body": framed}
        ).success
        snapshot = {"domain": {}, "provider": session.state()}
        assert verify(verifier=verifier, initial=start, final=snapshot).score == 0
        expected.body_match = "standalone"
        assert verify(verifier=verifier, initial=start, final=snapshot).score == 1
        expected.body_match = "exact"
        for exact_body in ("Dock four.", body):
            session.reset()
            expected.body = exact_body
            assert isinstance(
                session.execute(
                    "gmail_send_email",
                    {"to": recipient, "subject": "Delivery", "body": exact_body},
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


def test_relocated_bundle_replays_and_isolates_thread_replies(
    relocated_bundle: Path,
    reviewed_task_plans: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from copy import deepcopy
    import json
    from threading import Barrier

    from agent_world_studio.app_providers.contracts import ToolFailure
    from agent_world_studio.cli import main
    from agent_world_studio.verification import verify
    from agent_world_studio.verification.replay import call

    families = json.loads((reviewed_task_plans / "tasks.json").read_bytes())["families"]
    all_plans = [plan for family in families for plan in family["plans"]]
    reply_plan = next(
        plan
        for plan in all_plans
        if any(intent.get("reply_to_role") for intent in plan["outcome_intents"])
    )
    monkeypatch.delenv("GENERATION_API_KEY", raising=False)
    main(["validate", "--bundle", str(relocated_bundle)])
    assert json.loads(capsys.readouterr().out)["replayed"] == 2 * len(all_plans)
    bundle = load_bundle(relocated_bundle)
    scenario_id = reply_plan["id"] + "-v001"
    item = bundle.scenario(scenario_id)
    policy = next(
        p for p in bundle.world.company.policies if p.id == "thread_continuity"
    )
    assert policy.text in item.task.instruction
    assert item.verifier.policy_assertions == {policy.id: "sent_email"}
    assert {r.case: r.score for r in item.validation_report.replays} == {
        "reference": 1,
        "no_op": 0,
        "wrong_outcome": 0,
        "unrelated_mutation": 0,
    }
    target, extra = item.reference_solution.side_effect_actions[-2:]
    threads = {m["id"]: m["thread_id"] for m in item.provider_seed["gmail"]["messages"]}
    assert (
        threads[target.arguments["message_id"]]
        != threads[extra.arguments["message_id"]]
    )
    assert extra.arguments["message_id"] not in item.task.instruction
    unrelated = next(
        r for r in item.validation_report.replays if r.case == "unrelated_mutation"
    )
    assert {a.id for a in unrelated.assertions if not a.passed} == {"unrelated_state"}
    ready = Barrier(2, timeout=10)

    def episode(mutate: bool) -> int:
        with bundle.open_session(scenario_id) as session:
            initial = session.state()
            assert set(t.id for t in session.tools()) == set(
                reply_plan["allowed_tool_ids"]
            )
            denied = session.execute("company_email.send", {})
            assert (
                isinstance(denied, ToolFailure) and denied.error.code == "unknown_tool"
            )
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

    (relocated_bundle / "scenarios" / scenario_id / "verifier.json").write_text("{}")
    with pytest.raises(ValueError, match="inventory|hash"):
        load_bundle(relocated_bundle)


@pytest.mark.parametrize("date_format", ["date", "datetime"])
def test_plan_checks_during_generation_and_offline_replay(
    reviewed_task_world: Path,
    reviewed_task_plans: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    date_format: str,
):
    import json
    import shutil
    from agent_world_studio import revalidate_scenarios
    from agent_world_studio.artifacts import artifact_revision, hash_file, write_json
    from agent_world_studio.cli import main
    from agent_world_studio.generation.state import generate_scenarios
    from agent_world_studio.llm.client import InvalidModelResponse
    from agent_world_studio.scenarios import InfeasibleScenario

    plans = shutil.copytree(reviewed_task_plans, tmp_path / "plans")
    task_data = json.loads((plans / "tasks.json").read_bytes())
    check = {
        "reason": "The booking date on a paid order must precede the task date",
        "when": {"source": {"role": "order", "field": "status"}, "equals": "paid"},
        "left": {"role": "order", "field": "note"},
        "op": "lt",
        "right": {"type": "scenario_date", "format": date_format},
    }
    for family in task_data["families"]:
        if family["id"] in {"dispatch_notes", "dispatch_thread_reply"}:
            family["plans"][0]["initial_state_checks"] = [check]
    write_json(plans / "tasks.json", task_data)
    manifest = json.loads((plans / "manifest.json").read_bytes())
    manifest["artifact_hashes"]["tasks.json"] = hash_file(plans / "tasks.json")
    manifest["task_plans_revision"] = artifact_revision(manifest["artifact_hashes"])
    write_json(plans / "manifest.json", manifest)

    class Dated(FixtureGenerator):
        async def generate(self, *, response_model, validation_context, **settings):
            if (
                response_model is not ScenarioContent
                or not validation_context.plan.initial_state_checks
            ):
                return await super().generate(
                    response_model=response_model,
                    validation_context=validation_context,
                    **settings,
                )
            assert check["reason"] in settings["user_prompt"]
            assert "scenario_clock" in settings["user_prompt"]
            if "dispatch_thread_reply_001-v002" in settings["user_prompt"]:
                raise InvalidModelResponse("model rejected one case")
            branch = validation_context.layout.branch
            offset = 1 if branch else -1
            return response_model.model_validate(
                {
                    "records": {
                        "order": {"status": branch.current_value if branch else "paid"},
                        "_related_customers": {"name": "Nora Campos"},
                    },
                    "evidence": {
                        role: f"Use {role} entrance"
                        for role in validation_context.evidence_roles
                    },
                    "sampling": [
                        {
                            "type": "date",
                            "name": "booked",
                            "minimum": offset,
                            "maximum": offset,
                            "bindings": [
                                {
                                    "role": "order",
                                    "field": "note",
                                    "format": date_format,
                                }
                            ],
                        }
                    ],
                },
                context=validation_context,
            )

    original = asyncio.run(
        generate_scenarios(
            world_path=reviewed_task_world,
            plans_path=plans,
            config=FIXTURES.parents[1] / "configs/examples/example.toml",
            output_dir=tmp_path / "original",
            generator=Dated(),
        )
    )
    source = load_bundle(original)
    assert (
        source.report.attempted,
        source.report.accepted,
        source.report.rejected,
    ) == (6, 4, 2)
    assert check["reason"] in source.report.rejections["dispatch_note_001-v002"]
    assert (
        source.report.rejections["dispatch_thread_reply_001-v002"]
        == "model rejected one case"
    )
    assert "dispatch_note_001-v001" in source.manifest.scenario_ids
    proof = source.scenario("dispatch_thread_reply_001-v001")
    assert proof.plan.initial_state_checks[0].reason == check["reason"]
    assert proof.scenario.clock is not None
    snapshot = {
        p.relative_to(original): hash_file(p)
        for p in original.rglob("*")
        if p.is_file()
    }

    target = tmp_path / "reviewed"
    main(["revalidate-scenarios", "--bundle", str(original), "--output", str(target)])
    assert json.loads(capsys.readouterr().out)["output"] == str(target)
    reviewed = load_bundle(target)
    assert reviewed.report.revalidation.model_dump() == {
        "attempted": 4,
        "passed": 4,
        "failed": 0,
        "rejections": {},
    }
    assert reviewed.report.source_bundle_revision == source.manifest.bundle_revision
    assert reviewed.manifest.scenario_ids == source.manifest.scenario_ids
    assert reviewed.report.rejections == source.report.rejections
    assert reviewed.report.generation == source.report.generation
    assert reviewed.report.prompt_versions == source.report.prompt_versions
    assert reviewed.report.model_versions == source.report.model_versions
    assert reviewed.report.seed == source.report.seed
    main(["validate", "--bundle", str(target)])
    assert json.loads(capsys.readouterr().out)["replayed"] == 4
    assert {
        p.relative_to(original): hash_file(p)
        for p in original.rglob("*")
        if p.is_file()
    } == snapshot
    with pytest.raises(ValueError, match="outside"):
        revalidate_scenarios(bundle_path=original, output_dir=original / "nested")

    proof.provider_seed["meta"]["current_time"] = "2030-01-01T00:00:00Z"
    with pytest.raises(InfeasibleScenario, match="provider clock"):
        validate_replays(source.world, proof)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_invalid_scenario_does_not_hide_provider_outage(
    reviewed_task_world: Path,
    reviewed_task_plans: Path,
    tmp_path: Path,
    concurrency: int,
) -> None:
    import json
    from io import StringIO
    from agent_world_studio.generation.progress import console_progress
    from agent_world_studio.generation.state import generate_scenarios
    from agent_world_studio.llm.client import GenerationError, InvalidModelResponse

    class InvalidClue(FixtureGenerator):
        async def generate(self, *, response_model, validation_context, **settings):
            if (
                response_model is ScenarioContent
                and "confirmation" in validation_context.evidence_roles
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
        def __init__(self):
            self.calls = 0
            self.waiting = 0

        async def generate(self, **kwargs):
            self.calls += 1
            if concurrency > 1 and self.calls == 1:
                self.waiting += 1
                try:
                    await asyncio.Event().wait()
                finally:
                    self.waiting -= 1
            raise GenerationError("Could not reach model endpoint")

    data = tomllib.loads(
        (FIXTURES.parents[1] / "configs/examples/example.toml").read_text(
            encoding="utf-8"
        )
    )
    data["scenarios"] = {"variants_per_plan": 1, "max_concurrency": concurrency}
    cfg = tmp_path / "world.toml"
    cfg.write_text(tomli_w.dumps(data))
    inputs = dict(
        world_path=reviewed_task_world, plans_path=reviewed_task_plans, config=cfg
    )
    logs = StringIO()
    with console_progress(logs) as progress:
        partial = asyncio.run(
            generate_scenarios(
                **inputs,
                output_dir=tmp_path / "valid",
                generator=InvalidClue(),
                progress=progress,
            )
        )
    assert (
        "Published scenarios: 2 | Rejected variants: 1 | Passed replays: 8"
        in logs.getvalue()
    )
    accepted = json.loads((partial / "validation_report.json").read_bytes())
    assert accepted["attempted"] == accepted["accepted"] + accepted["rejected"] == 3
    assert accepted["rejections"] == {
        "dispatch_note_001-v001": "Invalid dispatch facts after bounded repair"
    }
    assert (partial / "manifest.json").exists()
    failed = tmp_path / "outage"
    endpoint = UnavailableEndpoint()
    failed_log = StringIO()
    with (
        console_progress(failed_log) as progress,
        pytest.raises(GenerationError, match="endpoint"),
    ):
        asyncio.run(
            generate_scenarios(
                **inputs, output_dir=failed, generator=endpoint, progress=progress
            )
        )
    assert "Failed while generating scenarios" in failed_log.getvalue()
    assert "Published scenarios:" not in failed_log.getvalue()
    report = json.loads((failed / "validation_report.json").read_bytes())
    assert report["status"] == "failed" and report["rejected"] == 0
    assert report["errors"] == ["Could not reach model endpoint"]
    assert endpoint.waiting == 0 and endpoint.calls == concurrency
    assert not (failed / "manifest.json").exists()


def test_scenario_mcp_displays_saved_thread_policy_and_only_public_tools(
    generated_bundle: Path,
):
    sdk = pytest.importorskip("mcp")
    from agent_world_studio.runtime.server import create_server

    async def inspect():
        bundle = load_bundle(generated_bundle)
        item = bundle.scenario("dispatch_thread_reply_001-v001")
        policy = next(
            p for p in bundle.world.company.policies if p.id == "thread_continuity"
        )
        with bundle.open_session(item.scenario.id) as session:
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
                    str(generated_bundle.parent),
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
        ("inbox_labels", "requires label_ids"),
        ("inbox_read", "requires is_read"),
        ("read_number", "requires is_read"),
        ("observed_branch", "Realized branch disagrees"),
        ("selected_source", "Realized branch disagrees"),
    ],
)
def test_bundle_loader_checks_policy_and_branch_semantics_after_valid_rehash(
    relocated_bundle: Path,
    modified: str,
    reason: str,
):
    from agent_world_studio.artifacts import (
        artifact_revision,
        digest_json,
        hash_file,
        write_json,
    )

    root = relocated_bundle
    bundle = load_bundle(root)
    scenario_id = (
        "dispatch_note_001-v001"
        if modified in {"observed_branch", "selected_source"}
        else "dispatch_thread_reply_001-v001"
    )
    item = bundle.scenario(scenario_id)
    folder = root / "scenarios" / item.scenario.id
    if modified == "public_rule":
        item.task.instruction = "Respond to the customer."
    elif modified == "policy_ids":
        item.verifier.policy_assertions.clear()
    elif modified == "verified_message":
        item.verifier.assertions[0].reply_to_message_id = "other-message"
    elif modified == "sender":
        item.verifier.assertions[0].recipient = "other@example.test"
    elif modified == "inbox_labels":
        item.provider_seed["gmail"]["messages"][0]["label_ids"] = ["SENT"]
    elif modified == "inbox_read":
        item.provider_seed["gmail"]["messages"][0]["is_read"] = True
    elif modified == "read_number":
        item.provider_seed["gmail"]["messages"][0]["is_read"] = 0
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
        context=ContentRequest(
            domain, layout, {"request", "confirmation"}, plan, "nullable-branch", 2
        ),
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
        (FIXTURES.parents[1] / "configs/examples/example.toml").read_bytes()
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
            layout = validation_context.layout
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
            generate_case(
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
        ordering = [a for a in item.verifier.assertions if a.type == "ordered_values"]
        assert [(a.earlier.field, a.later.field) for a in ordering] == [
            ("issued", "due")
        ]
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
    context = ContentRequest(
        domain, layout, {"request", "confirmation"}, plan, "invoice", 2
    )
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
