"""Trusted control pipe to the Studio interpreter for one rollout."""

import asyncio
import json
import os
import signal
from contextlib import suppress
from typing import Self


class EpisodeWorker:
    def __init__(
        self, process: asyncio.subprocess.Process, deadline: float | None
    ) -> None:
        self.process = process
        self.deadline = deadline

    @classmethod
    async def start(cls, command: list[str], *, timeout: float | None) -> Self:
        deadline = (
            None if timeout is None else asyncio.get_running_loop().time() + timeout
        )
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            start_new_session=os.name == "posix",
        )
        return cls(process, deadline)

    def _timeout(self) -> asyncio.Timeout:
        # An already-buffered pipe operation may finish without yielding to
        # asyncio's timeout callback. Never start a retry after expiry.
        if (
            self.deadline is not None
            and asyncio.get_running_loop().time() >= self.deadline
        ):
            raise TimeoutError("Studio worker timed out")
        return asyncio.timeout_at(self.deadline)

    async def receive(self) -> dict:
        reader = self.process.stdout
        assert reader is not None
        async with self._timeout():
            # Exactly one reply is outstanding. A large prompt or assertion
            # inventory can exceed StreamReader.readline's default limit.
            line = bytearray()
            while not line.endswith(b"\n"):
                chunk = await reader.read(65536)
                if not chunk:
                    raise RuntimeError("Studio worker exited before replying")
                line.extend(chunk)
            return json.loads(line)

    async def request(self, method: str, **arguments: str) -> dict:
        writer = self.process.stdin
        assert writer is not None
        async with self._timeout():
            writer.write((json.dumps({"method": method, **arguments}) + "\n").encode())
            await writer.drain()
        return await self.receive()

    async def close(self) -> None:
        # Close stdin and drain any in-flight reply, even after cancellation.
        closing = asyncio.create_task(self.process.communicate())
        try:
            await asyncio.wait({closing}, timeout=5)
        finally:
            if not closing.done():
                with suppress(ProcessLookupError):  # Exited during the grace period.
                    if os.name == "posix":
                        os.killpg(self.process.pid, signal.SIGKILL)
                    else:
                        self.process.kill()
            await closing
