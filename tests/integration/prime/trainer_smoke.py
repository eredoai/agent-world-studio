"""Run the built taskset through the pinned Prime-RL training source and env worker."""

import argparse
import asyncio
import json
import sys
import tomllib
from importlib.util import find_spec
from pathlib import Path

from prime_rl.configs.blocks.client import ClientConfig
from prime_rl.configs.components.orchestrator.sources import TrainSourceConfig
from prime_rl.env import set_episode_hook
from prime_rl.env.types import RecordRequest
from prime_rl.env.worker import EnvWorker
from prime_rl.orchestrator.algo import build_algorithm
from prime_rl.orchestrator.clients import InferenceClient
from prime_rl.orchestrator.envs import TrainEnv
from prime_rl.transports.payload import PayloadHook, StoreWriter
from verifiers.v1.trace import TrainRunInfo, TrainWorkInfo


async def check(config: Path, output: Path) -> None:
    assert sys.version_info[:2] == (3, 12) and find_spec("agent_world_studio") is None
    settings = tomllib.loads(config.read_text())["orchestrator"]
    (source,) = settings["train"]["source"]
    source = TrainSourceConfig.model_validate(source)
    clients = InferenceClient(ClientConfig(**settings["model"]["client"]), "scripted")
    output.mkdir(parents=True, exist_ok=True)
    (output / "live").mkdir()
    set_episode_hook(PayloadHook(store=StoreWriter(output, output.resolve().as_uri())))
    worker = EnvWorker(source.env, "tcp://127.0.0.1:0", max_concurrent=2)
    env = TrainEnv(
        source, worker.address, [], clients, None, build_algorithm(source.algo, clients)
    )
    serving = asyncio.create_task(worker.run())
    try:
        await env.start()
        await env.setup()
        tasks = list(env.tasks)
        assert {task.data.id for task in tasks} == set(source.select.include.ids)

        async def rollout(task, model: str) -> dict:
            head = await env.run(
                clients.train_client,
                model,
                env.sampling_at(0),
                None,
                task.data.model_dump(mode="json"),
                run=TrainRunInfo(id="studio-smoke", work=TrainWorkInfo(step=0)),
                record=RecordRequest(),
            )
            record = head.take_record()
            assert record is not None
            (output / f"{model}-{head.id}.json").write_bytes(record.json)
            assert head.ok and head.traces[0].ok, (head.errors, head.traces[0].errors)
            trace = json.loads(record.json)["traces"][0]
            score = trace["rewards"]["studio"]["score"]
            assert head.traces[0].reward == score == int(model == "scripted")
            assert trace["info"]["kind"] == "train"
            diagnostics = trace["info"]["studio"]
            assert diagnostics["bundle_revision"] == task.data.bundle_revision
            assert diagnostics["scenario_id"] == task.data.id
            assert all(diagnostics["assertions"].values()) == bool(score)
            return {
                "scenario": task.data.id,
                "model": model,
                "reward": score,
                "episode": head.id,
            }

        results = await asyncio.gather(
            *(rollout(task, model) for task in tasks for model in ("scripted", "no-op"))
        )
        assert len({item["episode"] for item in results}) == len(results)
        (output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    finally:
        for client in env.env_clients:
            await client.close()
        serving.cancel()
        await serving
        set_episode_hook(None)
        await env.aclose()
        await clients.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    asyncio.run(check(args.config, args.output))
