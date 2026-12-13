"""Exercise the pinned Halo dispatcher in its separate Python 3.12 environment."""

import asyncio
import sys
from pathlib import Path

from halo.environments.rollouts.episode_loop import EpisodeDispatcher

from agent_world_studio_halo import StudioEnvironment, StudioWorker
from agent_world_studio_halo.native import _environment

WORKER = """
import sys, time
from pathlib import Path

def rendezvous(name):
    Path(name).touch()
    for _ in range(300):
        if Path(name + ".continue").exists():
            return
        time.sleep(0.01)
    sys.exit(7)

print('{"ready":"slow"}', flush=True)
input()
rendezvous("grading")
print('{"score":1}', flush=True)
sys.stdin.read()
rendezvous("closing")
"""


async def check() -> None:
    env = StudioEnvironment(
        {"id": "slow", "instruction": "solve", "tools": []},
        [sys.executable, "-c", WORKER],
        max_turns=1,
        timeout=10,
    )
    episode = EpisodeDispatcher(env)
    try:
        ids, _ = await episode.reset(["solve"], [{}])
        (worker,) = env.workers.values()
        grading = asyncio.create_task(episode.step(ids, ["done"], [{}]))
        async with asyncio.timeout(5):
            while not Path("grading").exists():
                await asyncio.sleep(0.01)
        Path("grading.continue").touch()
        (step,) = await grading
        assert step.done and step.trajectory.total_reward == 1
        env.cleanup(ids)
        Path("closing.continue").touch()
    finally:
        await asyncio.to_thread(env.close)
    assert worker.process.returncode == 0


def check_incomplete_reply() -> None:
    script = """import sys
print('{"score":', end="", flush=True)
sys.stdin.read()
"""
    worker = StudioWorker([sys.executable, "-c", script], timeout=0.5)
    try:
        worker.receive()
    except TimeoutError:
        pass
    else:
        raise AssertionError("Incomplete reply consumed as a score")
    finally:
        worker.close()
    assert worker.process.returncode == 0


def check_registration() -> None:
    ids = [
        "mail.send",
        "mail__send",
        "mail.get",
        "studio_tool_1",
        "x" * 70,
        "a.b__c",
        "a__b.c",
    ]
    task = {
        "id": "names",
        "instruction": "solve",
        "tools": [{"id": key, "description": key, "parameters": {}} for key in ids],
    }
    config = dict(task=task, worker_command=[], max_turns=1, timeout=10)

    def registered(portable):
        env = _environment(config) if portable else StudioEnvironment(**config)
        try:
            return {
                tool["function"]["name"]: tool["function"]["description"]
                for tool in env.get_tools_schema()
            }
        finally:
            env.close()

    assert registered(False) == {key: key for key in ids}
    portable = registered(True)
    assert len(portable) == len(ids) and set(portable.values()) == set(ids)
    assert portable["mail__get"] == "mail.get"
    assert portable["mail__send"] == "mail__send"
    assert portable["studio_tool_1"] == "studio_tool_1"
    assert portable["a__b__c"] == "a.b__c"
    assert {portable[f"studio_tool_{n}"] for n in (2, 3, 4)} == {
        "mail.send",
        "a__b.c",
        "x" * 70,
    }
    task["tools"].reverse()
    assert registered(True) == portable
    task["tools"].append(task["tools"][0])
    for mode in (True, False):
        try:
            registered(mode)
        except ValueError as error:
            assert "Duplicate Halo tool name" in str(error)
        else:
            raise AssertionError("Duplicate tool ID replaced a registered handler")


if __name__ == "__main__":
    asyncio.run(check())
    check_incomplete_reply()
    check_registration()
