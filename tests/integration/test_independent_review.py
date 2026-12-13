"""Withhold authored outcomes during assessment and preserve both reviewer decisions."""

import pytest

from enterprise_sales import FIXTURES, SalesGenerator
from agent_world_studio import generate, load_bundle, revalidate_scenarios
from agent_world_studio.artifacts import digest_json, write_json
from agent_world_studio.scenarios import InfeasibleScenario
from agent_world_studio.verification.independent import (
    Assessment,
    AssessmentRecord,
    Comparison,
    Finding,
    IndependentReview,
    Reviewer,
    require_clear_review,
    review_scenario,
)

pytestmark = pytest.mark.provider
ASSESSOR = Reviewer(kind="human", name="operations")
COMPARATOR = Reviewer(kind="script", name="sales-review", revision="v1")


@pytest.fixture(scope="module")
def sales_path(tmp_path_factory):
    pytest.importorskip("automationbench")
    return generate(
        config=FIXTURES / "general.toml",
        output_dir=tmp_path_factory.mktemp("sales"),
        generator=SalesGenerator(),
    )


@pytest.fixture(scope="module")
def sales(sales_path):
    return load_bundle(sales_path)


def summary_assessment():
    return Assessment(
        verdict="supported",
        obligations=[
            Finding(
                clause="stage, seat count and approved annual price per seat",
                evidence="The identified opportunity exposes stage, seats and unit_price.",
                tool_path=["get_opportunity"],
                missing_facts=[],
                missing_permissions=[],
            )
        ],
        repair=None,
    )


def test_reviewed_bundle_only_contains_cleared_cases(sales, sales_path, tmp_path):
    key = "summarize_001-v001"
    missing = "execute_dependent_steps_002-v001"
    reviews = tmp_path / "reviews"
    private_note = "private cross-check 1a30dd"
    decision = review_scenario(
        sales.world,
        sales.scenario(key),
        assess=lambda _: summary_assessment(),
        assessor=ASSESSOR,
        compare=lambda _: Comparison(rationale=private_note, conflicts=[]),
        comparator=COMPARATOR,
        output_dir=reviews / key,
    )
    root = revalidate_scenarios(
        bundle_path=sales_path, output_dir=tmp_path / "cleared", require_reviews=reviews
    )
    cleared = load_bundle(root)
    assert cleared.manifest.scenario_ids == [key]
    assert cleared.replay(key).status == "passed"
    assert cleared.report.revalidation.review_digests == {
        key: digest_json(decision.model_dump(mode="json"))
    }
    assert (
        "Missing complete independent review"
        in cleared.report.revalidation.rejections[missing]
    )
    assert set(cleared.report.generation["authoring"]) == {key}
    assert private_note not in (root / "validation_report.json").read_text()
    assert not (root / "scenarios" / missing).exists()
    assert load_bundle(sales_path).manifest == sales.manifest


def test_review_binds_the_sealed_inputs_and_cannot_override_a_conflict(
    sales, sales_path, tmp_path
):
    key = "summarize_001-v001"
    item = sales.scenario(key)
    reviews = tmp_path / "reviews"
    decision = review_scenario(
        sales.world,
        item,
        assess=lambda _: summary_assessment(),
        assessor=ASSESSOR,
        compare=lambda _: Comparison(
            rationale="Private finding", conflicts=["Private gap"]
        ),
        comparator=COMPARATOR,
        output_dir=reviews / key,
    )
    root = tmp_path / "output"
    with pytest.raises(InfeasibleScenario, match="No scenarios passed"):
        revalidate_scenarios(
            bundle_path=sales_path, output_dir=root, require_reviews=reviews
        )
    assert not (root / "manifest.json").exists()
    report = (root / "validation_report.json").read_text()
    assert "Independent review requires human_review" in report
    assert "Private gap" not in report

    for change in ("instruction", "reference", "verifier"):
        other = sales.scenario(key)
        if change == "instruction":
            other.task.instruction += " Include the buyer's name."
        elif change == "reference":
            other.reference_solution.final_answer = "Alternative answer"
        else:
            other.verifier.general.rubric.criterion += " Must include the buyer."
        with pytest.raises(InfeasibleScenario, match="inputs differ"):
            require_clear_review(sales.world, other, reviews)

    decision.next_step = "clear"
    write_json(reviews / key / "review.json", decision)
    with pytest.raises(InfeasibleScenario, match="Inconsistent"):
        require_clear_review(sales.world, item, reviews)
    decision.assessment.obligations[0].evidence = "Changed after comparison"
    write_json(reviews / key / "review.json", decision)
    with pytest.raises(InfeasibleScenario, match="differs from the initial assessment"):
        require_clear_review(sales.world, item, reviews)


def test_comparison_sees_solution_only_after_an_independent_record(sales, tmp_path):
    item = sales.scenario("summarize_001-v001")
    grader = item.verifier.general
    grader.rubric.criterion += " Also state the buyer email."
    out = tmp_path / "review"
    first = summary_assessment()

    def assess(context):
        assert set(context.model_dump()) == {"instruction", "tools", "reviewer_only"}
        assert [t.id for t in context.tools] == ["get_opportunity"]
        assert context.instruction == item.task.instruction
        assert (
            context.reviewer_only.initial_state["domain"]["opportunities"]
            == item.domain_rows["opportunities"]
        )
        for private in (
            item.reference_solution.final_answer,
            grader.checks[0].sql,
            grader.rubric.criterion,
        ):
            assert private not in context.model_dump_json()
        context.tools.clear()
        return first

    def compare(revealed):
        saved = AssessmentRecord.model_validate_json(
            (out / "assessment.json").read_bytes()
        )
        assert saved.assessment == revealed.assessment == first
        assert saved.assessor == ASSESSOR
        assert revealed.context.tools[0].id == "get_opportunity"
        assert revealed.reference == item.reference_solution
        assert revealed.verifier == item.verifier
        revealed.assessment.verdict = "uncertain"
        revealed.reference.actions.clear()
        return Comparison(
            rationale="The grader asks for an extra fact.",
            conflicts=["No public clause requires the buyer email."],
        )

    review = review_scenario(
        sales.world,
        item,
        assess=assess,
        assessor=ASSESSOR,
        compare=compare,
        comparator=COMPARATOR,
        output_dir=out,
    )
    assert item.reference_solution.actions
    assert review.assessment == first
    assert review.comparator == COMPARATOR
    assert review.next_step == "human_review"
    assert (
        IndependentReview.model_validate_json((out / "review.json").read_bytes())
        == review
    )
    assert not out.stat().st_mode & 0o077


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"tool_path": ["get_contact"]}, "unavailable tools"),
        ({"clause": "check the buyer email"}, "solver's instruction"),
        ({"tool_path": []}, "Provide a tool path"),
        ({"missing_facts": ["unit price"]}, "unresolved gaps"),
    ],
)
def test_invalid_assessment_never_reveals_grader(sales, tmp_path, override, reason):
    assessment = summary_assessment()
    assessment.obligations[0] = assessment.obligations[0].model_copy(update=override)
    with pytest.raises(ValueError, match=reason):
        review_scenario(
            sales.world,
            sales.scenario("summarize_001-v001"),
            assess=lambda _: assessment,
            assessor=ASSESSOR,
            compare=lambda _: pytest.fail("Revealed private grader"),
            comparator=COMPARATOR,
            output_dir=tmp_path / "invalid",
        )


def test_operational_failure_keeps_the_sealed_assessment(sales, tmp_path):
    out = tmp_path / "error"

    def unavailable(_):
        raise TimeoutError("Reviewer unavailable")

    with pytest.raises(TimeoutError):
        review_scenario(
            sales.world,
            sales.scenario("summarize_001-v001"),
            assess=lambda _: summary_assessment(),
            assessor=ASSESSOR,
            compare=unavailable,
            comparator=COMPARATOR,
            output_dir=out,
        )
    assert (out / "assessment.json").exists()
    assert not (out / "review.json").exists()


@pytest.mark.parametrize(
    ("verdict", "route"),
    [
        ("supported", "clear"),
        ("ambiguous", "repair"),
        ("blocked", "repair"),
        ("uncertain", "human_review"),
    ],
)
def test_review_routes_and_separates_company_policy(
    generated_bundle, tmp_path, verdict, route
):
    bundle = load_bundle(generated_bundle)
    item = bundle.scenario("dispatch_note_001-v001")

    def assess(context):
        assert context.reviewer_only.policies == bundle.world.company.policies
        assert any(
            p.text not in context.instruction for p in context.reviewer_only.policies
        )
        return Assessment(
            verdict=verdict,
            obligations=[
                Finding(
                    clause=item.task.instruction,
                    evidence="The instruction identifies the order and the source message.",
                    tool_path=["orders.get", "company_email.get", "orders.update_note"],
                    missing_facts=[],
                    missing_permissions=[],
                )
            ],
            repair=None if verdict == "supported" else "Clarify which note to apply.",
        )

    review = review_scenario(
        bundle.world,
        item,
        assess=assess,
        assessor=ASSESSOR,
        compare=lambda _: Comparison(
            rationale="No additional conflicts.", conflicts=[]
        ),
        comparator=COMPARATOR,
        output_dir=tmp_path / "private",
    )
    assert review.next_step == route
