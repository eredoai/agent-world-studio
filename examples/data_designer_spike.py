"""Compare two dispatch-note variants across isolated content-generation environments."""

import argparse
import asyncio
import json
from pathlib import Path
from time import monotonic

from pydantic import BaseModel, ConfigDict

ROOT = Path(__file__).resolve().parents[1]
MODEL = "gpt-5.6-luna"
SYSTEM = "Generate synthetic freight dispatch records. Return a JSON object matching the schema."
PROMPT = (
    "An order has status {{ status }}. Invent a fictional customer name and two different, "
    "short delivery instructions. The customer's request is the original dispatch note. "
    "The dispatcher's confirmation changes one important instruction after shipment. "
    "Return fields customer_name, request and confirmation, all nonempty strings."
)
STATUSES = ("shipped", "paid")


class DispatchContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_name: str
    request: str
    confirmation: str


async def python_rows(endpoint: str) -> list[dict]:
    import httpx
    from agent_world_studio.llm.client import OpenAICompatibleGenerator
    from agent_world_studio.models import ModelSettings

    model = ModelSettings(
        model=MODEL,
        base_url=endpoint,
        api_key_env="GENERATION_API_KEY",
        temperature=0.2,
    )
    requests = 0

    async def count_request(request: httpx.Request) -> None:
        nonlocal requests
        requests += 1

    async with httpx.AsyncClient(event_hooks={"request": [count_request]}) as client:
        generator = OpenAICompatibleGenerator(client)
        rows = []
        for status in STATUSES:
            content = await generator.generate(
                system_prompt=SYSTEM,
                user_prompt=PROMPT.replace("{{ status }}", status),
                response_model=DispatchContent,
                settings=model,
            )
            rows.append({"status": status, "content": content.model_dump()})
        print(f"HTTP requests: {requests}")
        return rows


def designer_rows(endpoint: str, directory: Path) -> list[dict]:
    import data_designer.config as dd
    import pandas as pd
    from data_designer.interface import DataDesigner

    from data_designer.engine.secret_resolver import EnvironmentResolver

    provider = dd.ModelProvider(
        name="local", endpoint=endpoint, api_key="GENERATION_API_KEY"
    )
    designer = DataDesigner(
        model_providers=[provider],
        artifact_path=directory,
        secret_resolver=EnvironmentResolver(),
    )
    model = dd.ModelConfig(
        alias="state",
        model=MODEL,
        provider="local",
        skip_health_check=True,
        inference_parameters=dd.ChatCompletionInferenceParams(temperature=0.2),
    )
    builder = dd.DataDesignerConfigBuilder(model_configs=[model])
    builder.with_seed_dataset(
        dd.DataFrameSeedSource(df=pd.DataFrame({"status": STATUSES}))
    )
    builder.add_column(
        dd.LLMStructuredColumnConfig(
            name="content",
            model_alias="state",
            system_prompt=SYSTEM,
            prompt=PROMPT,
            output_format=DispatchContent,
        )
    )
    result = designer.preview(builder, num_records=len(STATUSES))
    return result.dataset[["status", "content"]].to_dict(orient="records")


class SavedDispatch:
    def __init__(self, status: str, source: DispatchContent):
        self.status = status
        self.content = source

    async def generate[Model: BaseModel](
        self,
        *,
        response_model: type[Model],
        validation_context: object,
        **kwargs: object,
    ) -> Model:
        from agent_world_studio.generation.state.cases import NegativeCase
        from agent_world_studio.generation.state.records import ScenarioContent

        if response_model is NegativeCase:
            value = {"wrong_value": "This is unrelated to the routing instructions."}
        elif response_model is ScenarioContent:
            value = {
                "records": {
                    "order": {"status": self.status, "note": "Awaiting instructions"},
                    "_related_customers": {"name": self.content.customer_name},
                },
                "evidence": {
                    "request": self.content.request,
                    "confirmation": self.content.confirmation,
                },
            }
        else:
            raise ValueError(f"Unexpected generation contract {response_model}")
        return response_model.model_validate(value, context=validation_context)


async def replay(rows: list[dict]) -> None:
    from agent_world_studio.config import parse_world_config
    from agent_world_studio.generation.state.cases import generate_case
    from agent_world_studio.runtime.world import load_world
    from agent_world_studio.scenarios import BundleValidationReport
    from agent_world_studio.task_plans import TaskPlans

    fixtures = ROOT / "tests/fixtures"
    plans = TaskPlans.model_validate_json(
        (fixtures / "task_plans/atlas_logistics/tasks.json").read_bytes()
    )
    family = next(f for f in plans.families if f.id == "dispatch_notes")
    world = load_world(fixtures / "worlds/atlas_logistics")
    config = parse_world_config((ROOT / "configs/examples/example.toml").read_bytes())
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
    if [row["status"] for row in rows] != list(STATUSES):
        raise ValueError("Missing or reordered dispatch variants")
    for index, row in enumerate(rows, 1):
        source = DispatchContent.model_validate(row["content"])
        scenario = await generate_case(
            world,
            family,
            family.plans[0],
            index,
            config,
            SavedDispatch(row["status"], source),
            report,
        )
        outcomes = {
            case.case: case.score for case in scenario.validation_report.replays
        }
        if outcomes != {
            "reference": 1,
            "no_op": 0,
            "wrong_outcome": 0,
            "unrelated_mutation": 0,
        }:
            raise ValueError(f"Unexpected replay scores {outcomes}")
        print(scenario.scenario.id, scenario.scenario.state_revision, outcomes)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["python", "designer", "replay"])
    parser.add_argument("rows", type=Path)
    parser.add_argument("--endpoint", default="http://127.0.0.1:18001/v1")
    args = parser.parse_args()
    start = monotonic()
    if args.mode == "replay":
        asyncio.run(replay(json.loads(args.rows.read_text())))
    else:
        if args.rows.exists():
            raise FileExistsError(args.rows)
        rows = (
            asyncio.run(python_rows(args.endpoint))
            if args.mode == "python"
            else designer_rows(args.endpoint, args.rows.parent)
        )
        args.rows.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    print(f"{args.mode}: {monotonic() - start:.2f} seconds")


if __name__ == "__main__":
    main()
