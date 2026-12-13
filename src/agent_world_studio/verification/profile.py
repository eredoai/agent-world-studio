"""Describe reference workflows without using solver performance or copying case values."""

from pydantic import JsonValue

from ..artifacts import digest_json
from ..models import DomainToolSpec, JsonObject
from ..runtime.world import WorldDefinition
from ..scenarios import ScenarioArtifacts
from .slack import slack_messages


def _argument_shape(value: JsonValue, dependencies: set[int]) -> JsonValue:
    if isinstance(value, list):
        return [_argument_shape(part, dependencies) for part in value]
    if not isinstance(value, dict):
        return type(value).__name__
    if "$result" in value:
        step, *path = value["$result"]
        dependencies.add(step)
        # A different result index can select a different record in the same workflow.
        return {"$result": [step, *("*" if isinstance(p, int) else p for p in path)]}
    return {name: _argument_shape(arg, dependencies) for name, arg in value.items()}


def workflow_profile(item: ScenarioArtifacts, world: WorldDefinition) -> JsonObject:
    """Count explicit dependencies only. Typed reference calls may inline earlier values."""
    tools = {tool.id: tool for tool in world.catalog.tools}
    apps = {service.id: service.app for service in world.services.services}
    steps = []
    shapes = []
    tables = set()
    systems = set()
    for action in item.reference_solution.actions:
        tool = tools[action.tool_id]
        if isinstance(tool, DomainToolSpec):
            tables.add(tool.entity)
            systems.add("domain")
        else:
            systems.add(apps[tool.service_id])
        dependencies = set()
        shapes.append(_argument_shape(action.arguments, dependencies))
        steps.append({"tool": action.tool_id, "depends_on": sorted(dependencies)})

    plan = item.plan
    # The typed plan exposes decisions and arithmetic directly. A general
    # SQL grader has no equivalent declaration, so leave those counts unknown.
    decisions = calculations = None
    if plan.behavior_kind != "general":
        decisions = [
            effect.condition.source.field for effect in plan.writes if effect.condition
        ]
        calculations = [
            effect.calculation.operation for effect in plan.writes if effect.calculation
        ]
    rows = {name: len(item.domain_rows.get(name, [])) for name in sorted(tables)}
    messages = {}
    seed = item.provider_seed
    if "gmail" in systems:
        mailbox = seed.get("gmail", {})
        if item.verifier.provider == "env0":
            mailbox = mailbox.get("users", {}).get("default", {})
        messages["gmail"] = len(mailbox.get("messages", []))
    if "slack" in systems:
        slack = seed.get("slack")
        messages["slack"] = (
            len(slack_messages(slack, item.verifier.provider)) if slack else 0
        )
    return {
        "signature": digest_json(
            {
                "steps": steps,
                "arguments": shapes,
                "decisions": decisions,
                "calculations": calculations,
                "policies": sorted(plan.policy_ids),
            }
        ),
        "steps": steps,
        "systems": sorted(systems),
        "domain_rows": rows,
        "messages": messages,
        "condition_fields": decisions,
        "calculations": calculations,
        "policy_ids": plan.policy_ids,
        "difficulty_target": item.task.difficulty,
    }
