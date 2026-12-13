from agent_world_studio.generation.state.cases import NegativeCase
from agent_world_studio.generation.state.records import ScenarioContent


class FixtureGenerator:
    async def generate(self, *, response_model, validation_context, **settings):
        if response_model is ScenarioContent:
            layout, evidence = (
                validation_context.layout,
                validation_context.evidence_roles,
            )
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
