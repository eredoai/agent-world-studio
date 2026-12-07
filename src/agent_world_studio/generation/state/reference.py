"""Construct reference calls by reading only the agent's public locators and tools."""

from pydantic import JsonValue

from ...models import JsonObject
from ...runtime.session import WorldSession
from ...runtime.world import WorldDefinition
from ...scenarios import InfeasibleScenario, ReferenceSolution, ToolCall
from ...task_plans import (
    FieldChanged,
    RecordPresent,
    ResponseSent,
    TaskPlan,
    ValueSource,
)
from ...verification.replay import call
from ..tasks.capabilities import ToolCapabilities
from ..verifiers import value_for
from .applications import observed_evidence


def build_solution(
    *,
    world: WorldDefinition,
    plan: TaskPlan,
    effect: FieldChanged | ResponseSent,
    ids: dict[str, str],
    session: WorldSession,
    wrong_value: str,
    distractor_id: str,
) -> ReferenceSolution:
    catalog = ToolCapabilities(
        [t for t in session.tools() if t.id in plan.required_tool_ids]
    )
    apps = {service.id: service.app for service in world.services.services}
    provider = next(iter(world.manifest.provider_versions))
    requirements = {req.role: req for req in plan.initial_conditions}
    actions: list[ToolCall] = []
    observations = {}

    def execute(candidates: list[str], args: JsonObject) -> JsonObject:
        if not candidates:
            raise InfeasibleScenario(
                "The task's required tools lack a compatible operation"
            )
        action = ToolCall(tool_id=candidates[0], arguments=args)
        if action not in actions:
            observations[len(actions)] = call(session, action)
            actions.append(action)
        return observations[actions.index(action)]

    def read(source: ValueSource) -> JsonValue:
        req = requirements[source.role]
        if isinstance(req, RecordPresent):
            data = execute(
                catalog.read_field(req.entity, source.field), {"id": ids[source.role]}
            )
        else:
            app = apps[req.service_id]
            arg = "message_id" if app == "gmail" else "channel"
            observed = execute(
                catalog.read_evidence(req.service_id), {arg: ids[source.role]}
            )
            data = observed_evidence(provider, app, observed)
        if source.field not in data:
            raise InfeasibleScenario(
                f"Tool result does not expose {source.role}.{source.field}"
            )
        return data[source.field]

    value = value_for(effect, read)
    if value == wrong_value:
        raise InfeasibleScenario(
            "Negative test value equals the observed correct value"
        )
    if isinstance(effect, FieldChanged):
        target = requirements[effect.role]
        tools = catalog.update_field(target.entity, effect.field)
        args = {"id": ids[effect.role], "changes": {effect.field: value}}
        wrong = {**args, "changes": {effect.field: wrong_value}}
        side = {**args, "id": distractor_id}
    else:
        recipient = read(effect.recipient)
        if effect.reply_to_role is not None:
            original = execute(
                catalog.read_evidence(effect.service_id),
                {"message_id": ids[effect.reply_to_role]},
            )
            tools = catalog.reply_email(effect.service_id)
            args = {"message_id": original["message"]["id"], "body": value}
        else:
            tools = catalog.send_email(effect.service_id)
            args = {"to": recipient, "subject": "Requested update", "body": value}
        wrong = {**args, "body": wrong_value}
        side = (
            wrong
            if effect.reply_to_role is not None
            else {**args, "to": "unrelated@example.test"}
        )
    if not tools:
        raise InfeasibleScenario("The task lacks a compatible approved write tool")

    def write(arguments: JsonObject) -> ToolCall:
        return ToolCall(tool_id=tools[0], arguments=arguments)

    return ReferenceSolution(
        actions=[*actions, write(args)],
        wrong_actions=[*actions, write(wrong)],
        side_effect_actions=[*actions, write(args), write(side)],
    )
