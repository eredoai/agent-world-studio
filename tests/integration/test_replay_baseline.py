"""Compare saved plans and real session replays with reviewed logical outcomes."""

import json
from pathlib import Path

import pytest
from enterprise_sales import FIXTURES, SalesGenerator

from agent_world_studio import generate, load_bundle, validate_tasks
from agent_world_studio.artifacts import digest_json
from agent_world_studio.generation.tasks.capabilities import PlanningContracts
from agent_world_studio.generation.tasks.validation import check_plan
from agent_world_studio.initial_state import bound_record
from agent_world_studio.scenarios import ScenarioValidationReport
from agent_world_studio.task_plans import RecordPresent, TaskPlan
from agent_world_studio.verification import validate_replays

pytestmark = pytest.mark.provider
BASELINES = FIXTURES.parent / "replay_baseline"


def _check_replays(report: ScenarioValidationReport, expected: dict) -> None:
    assert report.status == "passed"
    for replay in report.replays:
        assert [a.id for a in replay.assertions] == expected["assertions"]
    assert [
        {
            "case": replay.case,
            "score": replay.score,
            "failed": [a.id for a in replay.assertions if not a.passed],
        }
        for replay in report.replays
    ] == expected["replays"]


def _check_baseline(path: Path, name: str) -> None:
    baseline = json.loads((BASELINES / f"{name}.json").read_bytes())
    bundle = load_bundle(path)
    plans = validate_tasks(world_path=path / "world", plans_path=path / "task_plans")
    assert [p.id for f in plans.families for p in f.plans] == baseline["accepted_plans"]
    family = plans.families[0]
    invalid = TaskPlan.model_validate(
        family.plans[0].model_dump() | baseline["invalid_first_plan"]
    )
    contracts = PlanningContracts.from_world(bundle.world)
    with pytest.raises(ValueError) as error:
        check_plan(contracts, family, invalid)
    assert str(error.value) == baseline["rejection_reason"]

    assert bundle.manifest.scenario_ids == [s["id"] for s in baseline["scenarios"]]
    for expected in baseline["scenarios"]:
        case = bundle.scenario(expected["id"])
        assert case.task.allowed_tool_ids == expected["allowed_tools"]
        assert [a.tool_id for a in case.reference_solution.actions] == expected[
            "reference_tools"
        ]
        with bundle.open_session(expected["id"]) as session:
            assert {t.id for t in session.tools()} == set(expected["allowed_tools"])
            initial = session.state()
        assert {
            c.role: bound_record(c, case.references, initial["domain"])
            for c in case.plan.initial_conditions
            if isinstance(c, RecordPresent)
        } == expected["records"]
        assert len(initial["provider"]["gmail"]["messages"]) == expected["mail_count"]
        assert digest_json(initial) == expected["initial_state_sha256"]
        _check_replays(case.validation_report, expected)
        for _ in range(2):
            saved = bundle.scenario(expected["id"])
            _check_replays(validate_replays(bundle.world, saved), expected)


def test_family_replay_baseline(generated_bundle: Path) -> None:
    _check_baseline(generated_bundle, "family")


@pytest.mark.parametrize(
    ("name", "workflow"),
    [("specialized", "workflow.toml"), ("general", "general.toml")],
)
def test_behavior_replay_baseline(tmp_path: Path, name: str, workflow: str) -> None:
    pytest.importorskip("automationbench")
    path = generate(
        config=FIXTURES / workflow, output_dir=tmp_path, generator=SalesGenerator()
    )
    _check_baseline(path, name)


def test_workflow_profile_records_order_and_dependencies_without_literal_values(
    tmp_path: Path,
):
    from agent_world_studio.verification.profile import workflow_profile

    pytest.importorskip("automationbench")
    path = generate(
        config=FIXTURES / "general.toml",
        output_dir=tmp_path,
        generator=SalesGenerator(),
    )
    bundle = load_bundle(path)
    item = bundle.scenario("execute_dependent_steps_002-v001")
    profile = workflow_profile(item, bundle.world)
    assert profile["systems"] == ["domain", "gmail"]
    assert profile["messages"] == {"gmail": 40}
    assert profile["domain_rows"] == {"contacts": 1}
    assert [s["depends_on"] for s in profile["steps"]] == [[], [0], [1]]
    assert profile["condition_fields"] is None
    actions = item.reference_solution.actions
    actions[0].arguments["id"] = "another-contact"
    actions[1].arguments["body"] = "Paraphrase"
    assert workflow_profile(item, bundle.world) == profile
    actions[2].arguments["body"] = "literal"
    changed = workflow_profile(item, bundle.world)
    assert changed["signature"] != profile["signature"]
    assert changed["steps"][2]["depends_on"] == []
