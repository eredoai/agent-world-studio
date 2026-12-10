"""Trusted control pipe to the Studio interpreter for one rollout."""

import json
import os
import signal
import subprocess
from queue import Empty, Queue
from threading import Thread


class EpisodeWorker:
    def __init__(self, command: list[str]) -> None:
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            start_new_session=os.name == "posix",
        )
        self._lines: Queue[str] = Queue()
        self._reader = Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        reader = self.process.stdout
        assert reader is not None
        try:
            for line in reader:
                self._lines.put(line)
        finally:
            self._lines.put("")

    def receive(self) -> dict:
        try:
            line = self._lines.get(timeout=120)
        except Empty as error:
            raise TimeoutError("Studio worker timed out") from error
        if not line:
            raise RuntimeError(
                f"Studio worker exited before replying (status {self.process.poll()})"
            )
        return json.loads(line)

    def request(self, method: str, **arguments: str) -> dict:
        writer = self.process.stdin
        assert writer is not None
        writer.write(json.dumps({"method": method, **arguments}) + "\n")
        writer.flush()
        return self.receive()

    def close(self) -> None:
        assert self.process.stdin is not None and self.process.stdout is not None
        try:
            self.process.stdin.close()
        finally:
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    os.killpg(self.process.pid, signal.SIGKILL)
                else:
                    self.process.kill()
                self.process.wait()
            self._reader.join()
            self.process.stdout.close()
