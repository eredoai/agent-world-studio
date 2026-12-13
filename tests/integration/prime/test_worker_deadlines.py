import asyncio
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.provider
def test_prime_retry_and_grade_share_one_deadline():
    from agent_world_studio_taskset.worker import EpisodeWorker

    script = """
import json, time
print(json.dumps({"prompt": "a" * 70000}), flush=True)
assert json.loads(input())["method"] == "reset"
time.sleep(0.6)
print(json.dumps({"reset": True}), flush=True)
assert json.loads(input())["method"] == "grade"
time.sleep(0.6)
print(json.dumps({"score": 1}), flush=True)
"""

    async def check():
        worker = await EpisodeWorker.start([sys.executable, "-c", script], timeout=1)
        try:
            assert await worker.receive() == {"prompt": "a" * 70000}
            assert await worker.request("reset") == {"reset": True}
            with pytest.raises(TimeoutError):
                await worker.request("grade")
        finally:
            await worker.close()
        assert worker.process.returncode == 0

    asyncio.run(check())


@pytest.mark.provider
@pytest.mark.parametrize("failure", ["cancel", "lost", "timeout"])
def test_prime_interrupted_grade_is_unscored_and_worker_reaped(failure):
    from agent_world_studio_taskset.worker import EpisodeWorker

    script = """
import sys, time
print('{"ready": true}', flush=True)
input()
print('{"score":', end="", flush=True)
if sys.argv[1] == "lost":
    sys.exit(7)
if sys.argv[1] == "cancel":
    sys.stdin.read()
else:
    time.sleep(60)
"""

    async def check():
        worker = await EpisodeWorker.start(
            [sys.executable, "-c", script, failure],
            timeout=0.5 if failure == "timeout" else None,
        )
        try:
            assert await worker.receive() == {"ready": True}
            if failure == "cancel":
                pending = asyncio.create_task(worker.request("grade"))
                await asyncio.sleep(0)
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            elif failure == "lost":
                with pytest.raises(RuntimeError, match="exited before replying"):
                    await worker.request("grade")
            else:
                with pytest.raises(TimeoutError):
                    await worker.request("grade")
        finally:
            await worker.close()
        assert worker.process.returncode is not None
        if failure == "timeout":
            assert worker.process.returncode != 0
        else:
            assert worker.process.returncode == (7 if failure == "lost" else 0)

    asyncio.run(asyncio.wait_for(check(), timeout=10))


@pytest.mark.halo
@pytest.mark.provider
def test_halo_grading_and_cleanup_do_not_block_the_loop(tmp_path):
    project = (
        Path(__file__).resolve().parents[3] / "environments/agent_world_studio_halo"
    )
    python = project / ".venv/bin/python"
    if not python.is_file():
        pytest.skip("Sync the separate Halo uv project")
    subprocess.run(
        [python, Path(__file__).with_name("halo_worker_probe.py")],
        cwd=tmp_path,
        timeout=60,
        check=True,
    )
