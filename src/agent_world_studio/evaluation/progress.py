"""Report progress from the atomic attempt records shared by all runners."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from shutil import get_terminal_size
from threading import Event, Thread
from time import monotonic
from typing import TextIO

from .recording import RunRecorder
from .results import AttemptGrade


@contextmanager
def evaluation_progress(run: RunRecorder, stream: TextIO | None) -> Iterator[None]:
    if stream is None:
        yield
        return

    config = run.config
    keys = config.scenario_ids
    progress = run.directory / "progress"
    interactive = stream.isatty() and os.environ.get("TERM") != "dumb"
    started = monotonic()
    stopped = Event()
    scores: dict[str, int] = {}
    print(
        f"Evaluating {config.company} | {config.backend} | scenarios: {len(keys)}",
        file=stream,
        flush=True,
    )

    def snapshot() -> tuple[str, list[str]]:
        # Runner processes publish grades once. Read each grade only on arrival.
        files = set(os.listdir(progress))
        active = []
        errors = 0
        for key in keys:
            grade = f"{key}.grade.json"
            if f"{key}.failure.json" in files:
                errors += 1
                scores.pop(key, None)
            elif grade in files:
                if key not in scores:
                    data = AttemptGrade.model_validate_json(
                        (progress / grade).read_bytes()
                    )
                    data.episode.check_identity(config, key)
                    scores[key] = data.episode.score
            elif f"{key}.start.json" in files:
                active.append(key)

        passed = sum(scores.values())
        counts = (
            f"{len(scores)}/{len(keys)} graded | {passed} passed | "
            f"{len(scores) - passed} incorrect | errors: {errors}"
        )
        return counts, active

    def report() -> None:
        previous = ""
        last_update = 0.0
        while True:
            done = stopped.is_set()
            try:
                counts, active = snapshot()
            except (OSError, ValueError):
                # The runner owns validation and reports the underlying failure.
                print("Evaluation progress unavailable", file=stream, flush=True)
                return
            now = monotonic()
            elapsed = f"{now - started:.0f}s"
            if done:
                summary = f"{outcome} | {elapsed} | {counts}"
                if interactive:
                    summary = "\r" + summary.ljust(get_terminal_size().columns - 1)
                print(summary, file=stream, flush=True)
                return
            width = get_terminal_size().columns - 1 if interactive else None
            prefix = f"{elapsed} | "
            if width and width >= 95:
                filled = 12 * len(scores) // len(keys)
                prefix = f"[{'#' * filled:<12}] {prefix}"
            if active:
                counts += f" | {len(active)} active"
                for i, key in enumerate(active[:2]):
                    name = (": " if i == 0 else ", ") + key
                    if width is not None and len(prefix + counts + name) > width:
                        break
                    counts += name
            line = prefix + counts
            if width is not None:
                print("\r" + line[:width].ljust(width), end="", file=stream, flush=True)
            elif counts != previous or now - last_update >= 10:
                print(line, file=stream, flush=True)
                previous, last_update = counts, now
            stopped.wait(1)

    outcome = "Evaluation failed"
    indicator = Thread(target=report, daemon=True)
    indicator.start()
    try:
        yield
    except KeyboardInterrupt:
        outcome = "Evaluation cancelled"
        raise
    else:
        if (run.directory / "results.json").is_file():
            outcome = "Evaluation finished"
    finally:
        stopped.set()
        indicator.join()
