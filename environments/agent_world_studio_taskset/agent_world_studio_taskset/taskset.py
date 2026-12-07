from collections.abc import Iterator
from functools import cached_property
from pathlib import Path

import verifiers.v1 as vf
from verifiers.v1.mcp import SharedToolServer

from agent_world_studio.runtime.bundle import EvaluationBundle, load_bundle
from agent_world_studio.runtime.episode import StudioEpisode, open_episode

from .tools import serve_tools


class StudioTaskData(vf.TaskData):
    id: str
    prompt: str
    bundle_revision: str


class StudioTask(vf.Task[StudioTaskData]):
    """Public, content-identified scenario used by the solver."""

    episode: StudioEpisode

    @vf.reward
    async def studio(self, trace: vf.Trace) -> float:
        result = self.episode.grade()
        trace.info["studio"] = self.episode.diagnostics(result)
        return float(result.score)


class StudioTasksetConfig(vf.TasksetConfig):
    world_path: Path | None = None


class StudioTaskset(vf.Taskset[StudioTask, StudioTasksetConfig]):
    @cached_property
    def bundle(self) -> EvaluationBundle:
        if self.config.world_path is None:
            raise ValueError("Set env.taskset.world_path to a published Studio bundle")
        return load_bundle(self.config.world_path)

    def load(self) -> Iterator[StudioTask]:
        manifest = self.bundle.manifest
        for scenario_id in manifest.scenario_ids:
            scenario = self.bundle.scenario(scenario_id)
            yield StudioTask(
                StudioTaskData(
                    id=scenario_id,
                    prompt=scenario.task.instruction,
                    bundle_revision=manifest.bundle_revision,
                ),
                self.config.task,
            )


class StudioEnv(vf.SingleAgentEnv):
    async def run(self, task: StudioTask, agents: vf.Agents) -> None:
        agent = self.config.agent
        if (
            agent.harness is None
            or agent.harness.id != "null"
            or agent.runtime.type != "subprocess"
        ):
            raise ValueError(
                "Studio evaluation requires the null harness and subprocess runtime"
            )
        bundle = self.taskset.bundle
        manifest = bundle.manifest
        if task.data.bundle_revision != manifest.bundle_revision:
            raise ValueError("Task revision differs from the worker's bundle revision")
        scenario = bundle.scenario(task.data.id)
        if task.data.prompt != scenario.task.instruction:
            raise ValueError("Task instruction differs from the published scenario")

        with open_episode(bundle, task.data.id) as episode:
            # A selected task can run concurrently. Bind a private copy per rollout.
            bound_task = StudioTask(task.data, task.config)
            bound_task.episode = episode

            def start_attempt(trace: vf.Trace) -> None:
                if trace.attempt > 1:
                    episode.reset()

            async with serve_tools(episode.session, task.data.prompt) as url:
                await agents.agent.run(
                    bound_task,
                    tools={"": SharedToolServer(url=url, local=True, external=True)},
                    on_trace=start_attempt,
                )
