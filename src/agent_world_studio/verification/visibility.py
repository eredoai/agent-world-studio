"""Check whether a rubric query relies on domain fields outside its read scope."""

from ..artifacts import digest_json
from ..generation.tasks.capabilities import readable_fields
from ..models import DomainToolSpec, JsonObject, ToolSpec
from ..runtime.session import WorldState
from ..scenarios import InfeasibleScenario, ScenarioArtifacts
from .queries import VerifierQueryError, attempt_database, run_query


def check_rubric_visibility(
    item: ScenarioArtifacts,
    initial: WorldState,
    tools: list[ToolSpec],
    *,
    expected_evidence_rows: int | None = None,
) -> None:
    general = item.verifier.general
    if general is None or general.rubric is None:
        return
    rubric = general.rubric
    fields: dict[str, set[str]] = {}
    for tool in tools:
        if isinstance(tool, DomainToolSpec):
            fields.setdefault(tool.entity, set()).update(readable_fields(tool))

    # Keep row identity and cardinality intact. Discovery of the actual keys
    # is checked separately on the reference trace.
    projected = {}
    for entity, rows in initial["domain"].items():
        allowed = {"id", *fields.get(entity, ())}
        projected[entity] = [
            {k: v for k, v in row.items() if k in allowed} for row in rows
        ]

    def select(state: WorldState) -> list[JsonObject]:
        with attempt_database(state, state, []) as db:
            return run_query(
                db,
                rubric.evidence_sql,
                clock=item.scenario.clock,
                answer="",
                evidence=True,
            )

    facts = select(initial)
    if expected_evidence_rows is not None and len(facts) != expected_evidence_rows:
        raise InfeasibleScenario(
            f"Expected {expected_evidence_rows} rubric evidence rows, selected {len(facts)}"
        )
    if projected == initial["domain"]:
        return
    problem = (
        f"{item.scenario.id}: rubric evidence depends on domain fields outside "
        "the allowed read tools. Select facts and filters from readable fields."
    )
    try:
        visible = select({"domain": projected, "provider": initial["provider"]})
    except VerifierQueryError as error:
        raise InfeasibleScenario(f"{problem} {error}") from error
    if digest_json(facts) != digest_json(visible):
        if len(facts) != len(visible):
            raise InfeasibleScenario(
                f"{problem} Row count changed from {len(facts)} to {len(visible)}."
            )
        changed = sorted(
            {
                key
                for full, public in zip(facts, visible, strict=True)
                for key in full
                if digest_json(full[key]) != digest_json(public[key])
            }
        )
        raise InfeasibleScenario(f"{problem} Changed evidence columns: {changed}")
