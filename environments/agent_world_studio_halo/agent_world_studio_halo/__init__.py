"""White Circle Halo evaluation of a Studio scenario."""

import asyncio
import json
import os
import re
import select
import signal
import subprocess
import sys
from contextlib import suppress
from functools import partial
from itertools import count
from pathlib import Path
from threading import Lock
from time import monotonic
from types import SimpleNamespace
from typing import Any

from halo.environments.episodes.episode_scoring import EpisodeGrade
from halo.environments.episodes.messages import Trajectory
from halo.environments.protocols.native_tool_use import NativeToolUseEnvironment
from halo.environments.rollout_config import RolloutConfig
from halo.environments.rollouts.eval_runner import (
    collect_results,
    write_trajectories_jsonl,
)
from halo.environments.tools.definitions import NativeTool, NativeToolRegistry
from halo.inference.openai_client import build_openai_client

from .metadata import runner_metadata


class MeteredClient:
    """Capture each Chat Completions usage before Halo drops pricing and defaults missing counts to zero."""

    def __init__(self, client) -> None:
        self.base_url = client.base_url
        self.post = client.post
        self._create = client.chat.completions.create
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.usage: list[dict | None] = []

    async def create(self, **request):
        response = await self._create(**request)
        usage = response.usage
        self.usage.append(
            usage.model_dump(
                include={
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                    "cost",
                    "prompt_tokens_details",
                }
            )
            if usage
            else None
        )
        return response


class StudioWorker:
    """One private pipe and one seeded Studio session per attempt."""

    def __init__(
        self, command: list[str], timeout: float, *, shared_controller: bool = False
    ) -> None:
        self.request_timeout = timeout if shared_controller else None
        self.deadline = monotonic() + timeout
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
            start_new_session=os.name == "posix",
        )

    def _remaining(self) -> float:
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Studio worker timed out")
        return remaining

    def receive(self) -> dict:
        # Read a single outstanding reply. Readiness only guarantees one
        # byte, so a stalled partial line must still obey the deadline.
        reader = self.process.stdout
        line = bytearray()
        while not line.endswith(b"\n"):
            if not select.select([reader], [], [], self._remaining())[0]:
                raise TimeoutError("Studio worker timed out")
            chunk = reader.read(65536)
            if not chunk:
                raise RuntimeError("Studio worker closed before sending its result")
            line.extend(chunk)
        return json.loads(line)

    def request(self, **message) -> dict:
        if self.request_timeout is not None:
            # A single native controller serves every episode in the run.
            self.deadline = monotonic() + self.request_timeout
        writer = self.process.stdin
        pending = memoryview((json.dumps(message) + "\n").encode())
        while pending:
            if not select.select([], [writer], [], self._remaining())[1]:
                raise TimeoutError("Studio worker timed out")
            written = writer.write(pending[: select.PIPE_BUF])
            pending = pending[written:]
        return self.receive()

    def close(self) -> None:
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                with suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)
            else:
                self.process.kill()
            self.process.wait()
        finally:
            self.process.stdout.close()


def function_names(ids: list[str]) -> dict[str, str]:
    """Assign unique Chat Completions names while retaining qualified Studio IDs."""
    valid = re.compile(r"[A-Za-z0-9_-]{1,64}").fullmatch
    names = {key: key for key in ids if valid(key)}
    used = set(names.values())
    for key in sorted(set(ids) - names.keys()):
        candidate = key.replace(".", "__")
        if valid(candidate) and candidate not in used:
            names[key] = candidate
            used.add(candidate)
    aliases = (f"studio_tool_{n}" for n in count(1))
    for key in sorted(set(ids) - names.keys()):
        candidate = next(aliases)
        while candidate in used:
            candidate = next(aliases)
        names[key] = candidate
    return names


class StudioEnvironment(NativeToolUseEnvironment):
    def __init__(
        self,
        task: dict,
        worker_command: list[str],
        max_turns: int,
        timeout: int,
        *,
        portable_names: bool = False,
        record_tool_names: bool = False,
    ) -> None:
        self.task = task
        self.worker_command = worker_command
        self.timeout = timeout
        self.workers: dict[int, StudioWorker] = {}
        self._released: list[StudioWorker] = []
        self._launch_lock = Lock()
        self._closed = False
        self._record_names = record_tool_names
        self._portable_names = portable_names
        self._canonical_ids: dict[str, str] = {}
        registry = NativeToolRegistry()
        names = (
            function_names([tool["id"] for tool in task["tools"]])
            if portable_names
            else {}
        )
        for spec in task["tools"]:
            name = names.get(spec["id"], spec["id"])
            # NativeToolRegistry replaces an existing handler on collision.
            if name in self._canonical_ids:
                raise ValueError(f"Duplicate Halo tool name {name!r}")
            self._canonical_ids[name] = spec["id"]
            registry.register(
                NativeTool(
                    name=name,
                    description=spec["description"],
                    input_schema=spec["parameters"],
                    handler=partial(self.call, spec["id"]),
                )
            )
        super().__init__(
            registry, max_turns=max_turns, tool_success_reward=0, tool_error_penalty=0
        )

    def _reset_single(
        self, prompt: str | list[dict[str, str]], context: dict[str, Any] | None = None
    ) -> Trajectory:
        if prompt != self.task["instruction"]:
            raise ValueError("Halo prompt differs from the published scenario")
        trajectory = super()._reset_single(prompt, context)
        # Cancellation can close the environment while Halo's executor is
        # still starting the subprocess.
        with self._launch_lock:
            if self._closed:
                raise RuntimeError("Studio environment already closed")
            worker = StudioWorker(self.worker_command, self.timeout)
            self.workers[id(trajectory)] = worker
        if worker.receive() != {"ready": self.task["id"]}:
            raise ValueError("Unexpected Studio worker identity")
        if self._record_names:
            worker.request(
                method="halo_tools",
                portable_names=self._portable_names,
                solver_to_canonical=self._canonical_ids,
            )
        return trajectory

    def call(self, tool_id: str, /, **arguments) -> str:
        worker = self.workers[id(self.active_trajectory())]
        result = worker.request(method="call", tool=tool_id, arguments=arguments)
        if not result["success"]:
            raise ValueError(json.dumps(result["error"]))
        return json.dumps(result["payload"], ensure_ascii=False)

    def _grade_episode(
        self, trajectory: Trajectory, context: dict[str, Any] | None = None
    ) -> EpisodeGrade:
        last = trajectory.messages[-1]
        final_answer = (
            last.content if last.role == "assistant" and not last.tool_calls else ""
        )
        result = self.workers[id(trajectory)].request(
            method="grade", final_answer=final_answer
        )
        score = result.pop("score")
        trajectory.info["studio"] = result
        return EpisodeGrade(objective=float(score))

    def _release_episode(self, episode_id: int) -> None:
        # Halo dispatches reset, calls and grading to threads but invokes
        # cleanup on the event loop. Signal EOF now and reap at env.close().
        worker = self.workers.pop(id(self._episode(episode_id)))
        worker.process.stdin.close()
        self._released.append(worker)

    def close(self) -> None:
        with self._launch_lock:
            self._closed = True
        for worker in [*self.workers.values(), *self._released]:
            worker.close()
        self.workers.clear()
        self._released.clear()
        super().close()


async def evaluate(request: dict) -> None:
    config = request["config"]
    directory = Path(request["directory"])
    rollout = RolloutConfig(
        model_name=config["model"], request_timeout=config["timeout_seconds"]
    )
    results = {}
    limit = asyncio.Semaphore(config.get("max_concurrency") or 1)

    def event(**message) -> None:
        if request.get("report_events"):
            print("AGWS_EVENT " + json.dumps(message), flush=True)

    event(method="runner", metadata=runner_metadata(rollout))
    async with build_openai_client(
        config["base_url"], os.environ.get(config["api_key_env"]) or "EMPTY"
    ) as client:

        async def run_task(task: dict) -> None:
            command = [
                request["studio_python"],
                "-m",
                "agent_world_studio.evaluation.worker",
                config["bundle"],
                request["bundle_revision"],
                task["id"],
                "--record-directory",
                str(directory),
            ]
            env = StudioEnvironment(
                task,
                command,
                config["max_turns"],
                config["timeout_seconds"],
                record_tool_names=True,
            )
            try:
                async with asyncio.timeout(config["timeout_seconds"]):
                    metered = MeteredClient(client)
                    (row,) = await collect_results(
                        env,
                        [
                            {
                                "id": task["id"],
                                "prompt": task["instruction"],
                                "context": {},
                            }
                        ],
                        metered,
                        rollout=rollout,
                        max_workers=1,
                        collect_trajectories=True,
                    )
                results[task["id"]] = row
                write_trajectories_jsonl(
                    str(directory / "halo.jsonl"),
                    {"model": config["model"]},
                    [results[t["id"]] for t in request["tasks"] if t["id"] in results],
                )
                (sample,) = row["samples"]
                if error := sample.get("error") or sample.get("generation_error"):
                    raise RuntimeError(f"Halo episode {task['id']} failed: {error}")
                event(
                    method="complete",
                    usage=metered.usage,
                    episode=sample["trajectory"]["info"]["studio"]
                    | {"score": sample["reward"]},
                )
            finally:
                await asyncio.to_thread(env.close)

        async def run_with_limit(task: dict) -> None:
            async with limit:
                event(method="start", scenario_id=task["id"])
                try:
                    await run_task(task)
                except BaseException as error:
                    event(
                        method="fail",
                        scenario_id=task["id"],
                        error=type(error).__name__,
                    )
                    raise

        async with asyncio.TaskGroup() as jobs:
            for task in request["tasks"]:
                jobs.create_task(run_with_limit(task))


def main() -> None:
    asyncio.run(evaluate(json.load(sys.stdin)))
