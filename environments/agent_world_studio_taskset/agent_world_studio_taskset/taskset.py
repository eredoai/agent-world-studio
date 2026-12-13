import asyncio
import json
import subprocess
import sys
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

import verifiers.v1 as vf
from verifiers.v1.clients import ModelContext
from verifiers.v1.configs.client import resolve_api_key, resolve_headers
from verifiers.v1.env import RunSlot
from verifiers.v1.mcp import SharedToolServer
from verifiers.v1.utils.trace_store import append_episode

from .worker import EpisodeWorker

if TYPE_CHECKING:
    from agent_world_studio.evaluation.recording import RunRecorder


_run_directory: ContextVar[Path | None] = ContextVar(
    "studio_run_directory", default=None
)


class StudioTaskData(vf.TaskData):
    id: str
    prompt: str
    bundle_revision: str


class StudioTask(vf.Task[StudioTaskData]):
    """Public, content-identified scenario used by the solver."""

    worker: EpisodeWorker

    async def setup(self, trace: vf.Trace, runtime: vf.Runtime) -> None:
        if trace.attempt > 1:
            if await self.worker.request("reset") != {"reset": True}:
                raise RuntimeError("Studio worker did not reset before the retry")

    @vf.reward
    async def studio(self, trace: vf.Trace) -> float:
        responses = trace.assistant_messages
        final_answer = ""
        if responses and not responses[-1].tool_calls:
            final_answer = responses[-1].content or ""
        result = await self.worker.request("grade", final_answer=final_answer)
        score = result.pop("score")
        trace.info["studio"] = result
        return float(score)


class StudioTasksetConfig(vf.TasksetConfig):
    world_path: Path | None = None
    studio_python: Path | None = None
    record_directory: Path | None = None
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
        command = [*self.worker_command, "--list"]
        if directory := self.config.record_directory:
            command.extend(["--record-directory", str(directory.resolve())])
        listing = subprocess.run(
            command,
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
    def _recorder(self, slot: RunSlot, ctx: ModelContext) -> "RunRecorder | None":
        settings = self.taskset.config
        path = settings.world_path.resolve()
        root = path.parent.parent.parent
        published = (
            path.name == "bundle"
            and path.parent.parent.name == "companies"
            and (root / "catalog.json").is_file()
        )
        if settings.record_directory is None and not published:
            return None

        from pydantic import AnyHttpUrl
        from agent_world_studio.evaluation.config import EvaluationConfig
        from agent_world_studio.evaluation.environment import Sampling
        from agent_world_studio.evaluation.recording import RunRecorder
        from agent_world_studio.models import (
            ModelSettings,
            require_secure_model_endpoint,
        )
        from agent_world_studio.publication.catalog import Catalog
        from agent_world_studio.runtime.bundle import load_bundle

        if resolve_api_key(ctx.client) != "EMPTY" or resolve_headers(ctx.client):
            require_secure_model_endpoint(AnyHttpUrl(ctx.client.base_url))
        if settings.record_directory is not None:
            return RunRecorder.open(settings.record_directory)
        company = Catalog.load(root).select(path.parent.name)
        key = slot.task.data.id
        bundle = load_bundle(
            path, scenario_id=key, expected_revision=company.bundle_revision
        )
        config = EvaluationConfig(
            backend="verifiers-v1",
            bundle=path,
            scenario_ids=[key],
            output_dir=root / "results",
            model=ctx.model,
            base_url=ctx.client.base_url,
            api_key_env=ctx.client.api_key_var,
            judge=ModelSettings.model_validate_json(settings.judge_settings)
            if settings.judge_settings
            else None,
        )
        return RunRecorder.create(
            config,
            bundle,
            company=company.id,
            sampling=Sampling.model_validate(ctx.sampling, from_attributes=True),
            limits={
                "max_turns": self.config.agent.max_turns,
                "timeout_seconds": self.config.timeout.episode,
            },
        )

    async def run_slot(
        self,
        slot: RunSlot,
        ctx: ModelContext,
        semaphore: asyncio.Semaphore | None = None,
        on_complete: Callable[[vf.Episode], Awaitable[None]] | None = None,
        on_trace: Callable[[vf.Trace], None] | None = None,
    ) -> vf.Episode:
        recorder = self._recorder(slot, ctx)
        if recorder is None:
            return await super().run_slot(slot, ctx, semaphore, on_complete, on_trace)
        key = slot.task.data.id
        recorder.start(key)
        token = _run_directory.set(recorder.directory)
        try:
            episode = await super().run_slot(
                slot, ctx, semaphore, on_complete, on_trace
            )
            if self.taskset.config.record_directory is None:
                # The native CLI owns its log directory. Preserve its exact trace
                # with the portable score for this independent rollout as well.
                await append_episode(recorder.directory, episode, asyncio.Lock())
            if episode.is_timeout or any(t.is_timeout for t in episode.traces):
                recorder.fail("TimeoutError", key)
            elif not episode.ok:
                recorder.fail("PrimeEpisodeError", key)
            else:
                from agent_world_studio.llm.usage import Usage

                (trace,) = episode.traces
                solver = Usage()
                for call in trace.calls:
                    # Prime splits cache reads out of prompt_tokens.
                    usage = call.usage
                    solver.record(
                        {
                            "prompt_tokens": usage.input_tokens,
                            "completion_tokens": usage.completion_tokens,
                            "prompt_tokens_details": {
                                "cached_tokens": usage.cached_input_tokens
                            },
                            "cost": usage.cost,
                        }
                        if usage
                        else None
                    )
                recorder.complete(
                    trace.info["studio"] | {"score": trace.rewards["studio"].score},
                    solver_usage=solver if solver.calls else None,
                )
                if self.taskset.config.record_directory is None:
                    recorder.finish()
            return episode
        except BaseException as error:
            recorder.fail(type(error).__name__, key)
            raise
        finally:
            _run_directory.reset(token)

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
        if directory := _run_directory.get():
            command.extend(["--record-directory", str(directory)])
        elif judge_settings := self.taskset.config.judge_settings:
            command.extend(["--judge-settings", judge_settings])
        worker = await EpisodeWorker.start(command, timeout=self.config.timeout.episode)
        try:
            ready = await worker.receive()
            if ready["ready"] != data.id or ready["prompt"] != data.prompt:
                raise ValueError(
                    "Task identity or instruction differs from the published scenario"
                )
            bound_task = StudioTask(data, task.config)
            bound_task.worker = worker

            await agents.agent.run(
                bound_task,
                tools={
                    "": SharedToolServer(url=ready["url"], local=True, external=True)
                },
            )
        finally:
            await worker.close()
