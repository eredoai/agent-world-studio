import asyncio
import json
import subprocess
import sys
from collections.abc import Iterator
from functools import cached_property
from pathlib import Path

import verifiers.v1 as vf
from verifiers.v1.mcp import SharedToolServer

from .worker import EpisodeWorker


class StudioTaskData(vf.TaskData):
    id: str
    prompt: str
    bundle_revision: str


class StudioTask(vf.Task[StudioTaskData]):
    """Public, content-identified scenario used by the solver."""

    worker: EpisodeWorker

    @vf.reward
    async def studio(self, trace: vf.Trace) -> float:
        responses = trace.assistant_messages
        final_answer = ""
        if responses and not responses[-1].tool_calls:
            final_answer = responses[-1].content or ""
        result = await asyncio.to_thread(
            self.worker.request, "grade", final_answer=final_answer
        )
        score = result.pop("score")
        trace.info["studio"] = result
        return float(score)


class StudioTasksetConfig(vf.TasksetConfig):
    world_path: Path | None = None
    studio_python: Path | None = None
    judge_settings: str | None = None


class StudioTaskset(vf.Taskset[StudioTask, StudioTasksetConfig]):
    @cached_property
    def worker_command(self) -> list[str]:
        if self.config.world_path is None:
            raise ValueError("Set env.taskset.world_path to a published Studio bundle")
        python = self.config.studio_python
        if python is None and sys.version_info < (3, 13):
            raise ValueError(
                "Set env.taskset.studio_python to a Studio Python 3.13+ interpreter"
            )
        # Preserve the venv launcher symlink, which selects its installed packages.
        return [
            str(python.absolute()) if python else sys.executable,
            "-I",
            "-m",
            "agent_world_studio.evaluation.worker",
            str(self.config.world_path.resolve()),
        ]

    @cached_property
    def _public_tasks(self) -> list[StudioTaskData]:
        listing = subprocess.run(
            [*self.worker_command, "--list"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            check=True,
            timeout=120,
        )
        return [
            StudioTaskData.model_validate(row) for row in json.loads(listing.stdout)
        ]

    def load(self) -> Iterator[StudioTask]:
        for data in self._public_tasks:
            yield StudioTask(data, self.config.task)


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
        data = task.data
        command = [*self.taskset.worker_command, data.bundle_revision, data.id, "--mcp"]
        if self.taskset.config.judge_settings is not None:
            command.extend(["--judge-settings", self.taskset.config.judge_settings])
        worker = EpisodeWorker(command)
        try:
            ready = await asyncio.to_thread(worker.receive)
            if ready["ready"] != data.id or ready["prompt"] != data.prompt:
                raise ValueError(
                    "Task identity or instruction differs from the published scenario"
                )
            bound_task = StudioTask(data, task.config)
            bound_task.worker = worker

            def start_attempt(trace: vf.Trace) -> None:
                if trace.attempt > 1:
                    worker.request("reset")

            await agents.agent.run(
                bound_task,
                tools={
                    "": SharedToolServer(url=ready["url"], local=True, external=True)
                },
                on_trace=start_attempt,
            )
        finally:
            await asyncio.to_thread(worker.close)
