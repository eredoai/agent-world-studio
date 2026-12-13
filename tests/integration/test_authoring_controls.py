"""General graders must accept public alternatives and reject omitted outcomes."""

import pytest
from enterprise_sales import BUYER, FIXTURES, SalesGenerator

from agent_world_studio import generate, load_bundle
from agent_world_studio.artifacts import digest_json
from agent_world_studio.evaluation.config import EvaluationConfig
from agent_world_studio.evaluation.recording import RunRecorder
from agent_world_studio.general_tasks import GeneralVerifier, QueryCheck
from agent_world_studio.runtime.bundle import EvaluationBundle
from agent_world_studio.scenarios import (
    InfeasibleScenario,
    ReferenceSolution,
    ScenarioValidationReport,
    ToolCall,
)
from agent_world_studio.verification.acceptance import accept_scenario
from agent_world_studio.verification.authoring import AuthoringControls, Obligation

pytestmark = pytest.mark.provider


@pytest.fixture(scope="module")
def sales(tmp_path_factory):
    pytest.importorskip("automationbench")
    return load_bundle(
        generate(
            config=FIXTURES / "general.toml",
            output_dir=tmp_path_factory.mktemp("controls"),
            generator=SalesGenerator(),
        )
    )


@pytest.fixture
def proposal(sales):
    item = sales.scenario("execute_dependent_steps_002-v001")
    item.validation_report = ScenarioValidationReport(status="unverified")
    saved = sales.report.generation["authoring"][item.scenario.id]
    controls = AuthoringControls(
        obligations=saved["obligations"],
        equivalent_actions=None,
        final_answer_clause=None,
    )
    return item, controls


def admit(world, item, controls):
    item.scenario.verifier_revision = digest_json(item.verifier.model_dump(mode="json"))
    return accept_scenario(world, item, controls=controls)


@pytest.mark.parametrize(
    ("query", "reason"),
    [
        (
            "SELECT id, upper(json_extract(data,'$.email')) AS recipient "
            "FROM before_rows WHERE entity='contacts'",
            "Changed evidence columns.*recipient",
        ),
        (
            "SELECT id FROM before_rows WHERE entity='contacts' "
            "AND json_extract(data,'$.email') IS NOT NULL",
            "0 rows",
        ),
    ],
)
def test_hidden_rubric_inputs_fail_before_judging_and_before_dispatch(
    sales, tmp_path, query, reason
):
    key = "summarize_001-v001"
    item = sales.scenario(key)
    rubric = item.verifier.general.rubric
    rubric.evidence_sql = query
    rubric.source_ids = [item.domain_rows["contacts"][0]["id"]]
    item.scenario.verifier_revision = digest_json(item.verifier.model_dump(mode="json"))
    with pytest.raises(InfeasibleScenario, match=reason):
        accept_scenario(sales.world, item, judge=lambda _: pytest.fail("called judge"))

    bundle = EvaluationBundle(sales.world, sales.manifest, {key: item}, sales.report)
    config = EvaluationConfig(
        backend="inspect-ai",
        model="scripted",
        bundle=tmp_path / "bundle",
        base_url="http://127.0.0.1:1",
        output_dir=tmp_path / "eval",
        scenario_ids=[key],
    )
    with pytest.raises(InfeasibleScenario, match=reason):
        RunRecorder.create(config, bundle)
    assert not config.output_dir.exists()

    # A read tool in the world catalog only helps once this task permits it.
    item.task.allowed_tool_ids.append("get_contact")
    item.plan.allowed_tool_ids = item.task.allowed_tool_ids
    assert RunRecorder.create(config, bundle).config.scenario_ids == [key]


def test_confirmation_requires_its_own_assertion(sales, proposal):
    item, controls = proposal
    controls.final_answer_clause = "Confirm that only the expiry changed."
    item.task.instruction += " " + controls.final_answer_clause
    with pytest.raises(InfeasibleScenario, match="matching final_answer check"):
        admit(sales.world, item, controls)


def test_archived_controls_cannot_reuse_an_unrelated_paraphrase_judgment(sales):
    key = "summarize_001-v001"
    item = sales.scenario(key)
    report = sales.report
    controls = report.generation["authoring"][key]
    bundle = EvaluationBundle(sales.world, sales.manifest, {key: item}, report)
    assert bundle.replay(key).status == "passed"
    controls["equivalent_answer"] = "This is a different answer."
    with pytest.raises(InfeasibleScenario, match="No saved authoring decision"):
        bundle.replay(key)
    controls["expected_evidence_rows"] = 2
    with pytest.raises(InfeasibleScenario, match="Expected 2 rubric evidence rows"):
        bundle.replay(key)


def test_offline_replay_rejects_omission_that_still_satisfies_the_grader(sales):
    key = "execute_dependent_steps_002-v001"
    item = sales.scenario(key)
    report = sales.report
    controls = report.generation["authoring"][key]
    controls["obligations"]["linked_receipt"]["omission"]["actions"] = [
        a.model_dump(mode="json") for a in item.reference_solution.actions
    ]
    bundle = EvaluationBundle(sales.world, sales.manifest, {key: item}, report)
    with pytest.raises(InfeasibleScenario, match="Omitting linked_receipt must fail"):
        bundle.replay(key)


def test_an_unprobed_effect_and_a_starting_only_check_fail_admission(sales, proposal):
    item, controls = proposal
    existing = controls.obligations["linked_receipt"]
    controls.obligations["already_exists"] = Obligation(
        kind="effect", clause=existing.clause
    )
    item.verifier.general.checks.append(
        QueryCheck(
            id="already_exists",
            sql="SELECT EXISTS(SELECT 1 FROM before_rows WHERE entity='contacts')",
        )
    )
    with pytest.raises(InfeasibleScenario, match="omission control for already_exists"):
        admit(sales.world, item, controls)
    controls.obligations["already_exists"].omission = existing.omission
    with pytest.raises(
        InfeasibleScenario, match="already_exists passes without any action"
    ):
        admit(sales.world, item, controls)


def test_exact_deadline_must_have_a_public_source_before_a_write(sales, proposal):
    item, controls = proposal
    deadline = "2025-04-10T17:00:00+00:00"
    solution = item.reference_solution
    for actions in (
        solution.actions,
        solution.side_effect_actions,
        solution.wrong_actions,
    ):
        actions[2].arguments["subject"] = deadline
    item.verifier.general.checks[
        0
    ].sql += f" AND json_extract(notice.m,'$.subject')='{deadline}'"
    with pytest.raises(
        InfeasibleScenario, match="Graded timestamp .*used before discovery"
    ):
        admit(sales.world, item, controls)
    request = item.task.instruction
    item.task.instruction += " Use the deadline 2025-04-10T17:00:00Z as the subject."
    item.validation_report = admit(sales.world, item, controls)
    assert item.validation_report.status == "passed"

    item.task.instruction = request + " Use April 10, 2025 at 17:00 UTC as the subject."
    assert accept_scenario(sales.world, item).status == "passed"
    item.task.instruction = request + " Use April 10, 2025 at 16:00 UTC as the subject."
    with pytest.raises(
        InfeasibleScenario, match="Graded timestamp .*used before discovery"
    ):
        accept_scenario(sales.world, item)


@pytest.fixture
def clarify(proposal):
    item, controls = proposal
    clause = "Ask for any one of trip date, pickup area or receipt reference."
    item.task.instruction = "Reply in the existing Berlin request thread. " + clause
    find = "buyer_mail.gmail_find_email"
    reply = "buyer_mail.gmail_reply_to_email"
    item.task.allowed_tool_ids = item.plan.allowed_tool_ids = [find, reply]
    item.task.required_tool_ids = item.plan.required_tool_ids = [find, reply]
    thread = next(
        m["thread_id"]
        for m in item.provider_seed["gmail"]["messages"]
        if m["subject"] == "Berlin request"
    )

    def actions(body):
        return [
            ToolCall(
                tool_id=find, arguments={"query": "subject:Berlin", "format": "full"}
            ),
            ToolCall(
                tool_id=reply,
                arguments={
                    "message_id": {"$result": [0, "messages", 0, "id"]},
                    "body": body,
                },
            ),
        ]

    original = "Can you confirm the trip date, pickup area or receipt reference?"
    wrong = actions("Thanks for contacting us.")
    item.reference_solution = ReferenceSolution(
        actions=actions(original),
        wrong_actions=wrong,
        side_effect_actions=[],
    )
    choices = ["trip date", "pickup area", "receipt reference"]
    controls.obligations = {
        "clarify": Obligation(
            kind="delivery",
            clause=clause,
            any_one=choices,
            prose={"action": 1, "path": ["body"]},
            omission={"actions": wrong, "final_answer": ""},
        )
    }
    controls.equivalent_actions = actions("Could you send the receipt reference?")
    body = "json_extract(m.value,'$.body_plain')"
    sql = (
        "SELECT EXISTS(SELECT 1 FROM after_apps a,json_each(a.data,'$.messages') m "
        f"WHERE a.app='gmail' AND json_extract(m.value,'$.thread_id')='{thread}' "
        f"AND json_extract(m.value,'$.to[0]')='{BUYER}' AND ("
    )
    terms = [f"instr(lower({body}), '{choice}')>0" for choice in choices]
    item.verifier.general = GeneralVerifier(
        emails=[{"recipient": BUYER}],
        checks=[QueryCheck(id="clarify", sql=sql + " OR ".join(terms) + "))")],
    )
    return item, controls, sql, terms, body, original


def test_asking_for_any_one_detail_in_a_real_thread_is_sufficient(sales, clarify):
    item, controls, sql, terms, _, _ = clarify
    check = item.verifier.general.checks[0]
    valid = check.sql
    check.sql = sql + " AND ".join(terms) + "))"
    with pytest.raises(InfeasibleScenario, match="Equivalent positive control failed"):
        admit(sales.world, item, controls)
    check.sql = valid
    assert admit(sales.world, item, controls).status == "passed"
    controls.equivalent_actions[1].arguments["body"] = (
        "Please send the trip date and pickup area."
    )
    with pytest.raises(InfeasibleScenario, match="exactly one eligible option"):
        admit(sales.world, item, controls)


def test_replay_only_uses_message_dates_returned_by_gmail(sales, clarify):
    item, controls, sql, terms, body, _ = clarify
    item.task.instruction += " Mention the timestamp of the original email."
    stamp = "2025-04-07 08:15:12 UTC"
    for actions in (item.reference_solution.actions, controls.equivalent_actions):
        actions[1].arguments["body"] += f" Your request arrived at {stamp}."
    item.verifier.general.checks[0].sql = (
        sql + " OR ".join(terms) + f") AND instr({body}, '{stamp}')>0)"
    )
    item.validation_report = admit(sales.world, item, controls)
    assert accept_scenario(sales.world, item).status == "passed"
    # Minimal lookup still returns the ID needed to reply but withholds the date.
    item.reference_solution.actions[0].arguments["format"] = "minimal"
    with pytest.raises(
        InfeasibleScenario, match="Graded timestamp .*used before discovery"
    ):
        accept_scenario(sales.world, item)


def test_requiring_unrequested_verbatim_prose_fails_paraphrase(sales, clarify):
    item, controls, sql, _, body, original = clarify
    obligation = controls.obligations["clarify"]
    obligation.any_one = None
    controls.equivalent_actions[1].arguments["body"] = (
        "Please share the receipt reference, trip date or pickup area."
    )
    check = item.verifier.general.checks[0]
    allowed = check.sql
    check.sql = sql + f"{body}='{original}'))"
    with pytest.raises(InfeasibleScenario, match="Equivalent positive control failed"):
        admit(sales.world, item, controls)
    check.sql = allowed
    assert admit(sales.world, item, controls).status == "passed"
