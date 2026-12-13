"""Report per-task transitions and totals from all runners' atomic records."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from shutil import get_terminal_size
from threading import Event, Thread
from time import monotonic
from typing import TextIO

from ..llm.usage import Usage, combined
from .evidence import read_private_grade
from .recording import RunRecorder
from .results import AttemptFailure, AttemptGrade


def _usage_text(usage: Usage | None) -> str:
    tokens = (
        f"{usage.total_tokens:,}"
        if usage and usage.total_tokens is not None
        else "not reported"
    )
    cost = (
        f"${usage.cost_usd:f}"
        if usage and usage.cost_usd is not None
        else "not reported"
    )
    return f"tokens: {tokens} | USD: {cost}"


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
    states: dict[str, str] = {}
    totals: dict[str, Usage | None] = {}
    judges: dict[str, Usage | None] = {}
    print(
        f"Evaluating {config.company} | {config.backend} | scenarios: {len(keys)}",
        file=stream,
        flush=True,
    )

    def snapshot(done: bool) -> tuple[list[str], str]:
        files = set(os.listdir(progress))
        changes = []
        for index, key in enumerate(keys, 1):
            previous = states.get(key)
            failure = f"{key}.failure.json"
            grade = f"{key}.grade.json"
            detail = ""
            if failure in files:
                if previous == "Error":
                    continue
                error = AttemptFailure.model_validate_json(
                    (progress / failure).read_bytes()
                )
                totals.pop(key, None)
                judges.pop(key, None)
                state = "Error"
                detail = f" ({error.error})"
            elif grade in files:
                if previous in ("Passed", "Incorrect"):
                    continue
                data = AttemptGrade.model_validate_json((progress / grade).read_bytes())
                data.episode.check_identity(config, key)
                state = "Passed" if data.episode.score else "Incorrect"
                checks = data.episode.assertions
                detail = f" ({sum(checks.values())}/{len(checks)} checks)"
                totals[key] = data.solver_usage
                if "answer_rubric" in checks:
                    record = read_private_grade(run.directory, config, data.episode)
                    if not record or record.judge:
                        judges[key] = record.judge_usage if record else None
                        totals[key] = combined([data.solver_usage, judges[key]])
                detail += f" | {_usage_text(totals[key])}"
                if key in judges:
                    detail += f" | judge {_usage_text(judges[key])}"
            elif f"{key}.start.json" in files:
                state = "Interrupted" if done else "Running"
            elif done:
                state = "Not started"
            else:
                continue
            if state != previous:
                changes.append(f"[{index}/{len(keys)}] {key} | {state}{detail}")
                states[key] = state

        values = list(states.values())
        passed, incorrect = values.count("Passed"), values.count("Incorrect")
        counts = (
            f"{passed + incorrect}/{len(keys)} graded | {passed} passed | "
            f"{incorrect} incorrect | errors: {values.count('Error')}"
        )
        if done:
            for label in ("Interrupted", "Not started"):
                if count := values.count(label):
                    counts += f" | {count} {label.lower()}"
        else:
            counts += f" | {values.count('Running')} active | {len(keys) - len(values)} pending"
        return changes, counts

    def report() -> None:
        last_update = 0.0
        while True:
            done = stopped.is_set()
            try:
                changes, counts = snapshot(done)
            except (OSError, ValueError):
                # The runner owns validation and reports the underlying failure.
                print("Evaluation progress unavailable", file=stream, flush=True)
                return
            now = monotonic()
            elapsed = f"{now - started:.0f}s"
            if interactive:
                width = max(1, get_terminal_size().columns - 1)
                stream.write("\r" + " " * width + "\r")
            for change in changes:
                print(change, file=stream)
            if done:
                if totals:
                    print(
                        f"Graded tasks | {_usage_text(combined(totals.values()))}",
                        file=stream,
                    )
                if judges:
                    print(
                        f"Judge | {_usage_text(combined(judges.values()))}", file=stream
                    )
                print(f"{outcome} | {elapsed} | {counts}", file=stream, flush=True)
                return
            line = f"{elapsed} | {counts}"
            if interactive:
                if width >= 110:
                    finished = sum(state != "Running" for state in states.values())
                    filled = 12 * finished // len(keys)
                    line = f"[{'#' * filled:<12}] {line}"
                print(line[:width], end="", file=stream, flush=True)
            elif changes or now - last_update >= 10:
                print(line, file=stream, flush=True)
                last_update = now
            stopped.wait(0.25)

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
