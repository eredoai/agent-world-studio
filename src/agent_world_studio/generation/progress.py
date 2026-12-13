"""Live terminal progress and plain-text logs for generation commands."""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from time import monotonic
from typing import TextIO

from ..llm.usage import Usage

type StageProgress = Callable[[str], AbstractContextManager[object]]


@dataclass
class StageSummary:
    usage: Usage | None = None
    counts: dict[str, int] = field(default_factory=dict)


@contextmanager
def generation_stage(progress: StageProgress, action: str) -> Iterator[StageSummary]:
    """Collect output counts even when a caller supplies its own stage context."""
    with progress(action) as stage:
        yield stage if isinstance(stage, StageSummary) else StageSummary()


@contextmanager
def console_progress(stream: TextIO) -> Iterator[StageProgress]:
    from rich.console import Console
    from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
    from rich.text import Text

    console = Console(file=stream, highlight=False)
    interactive = (
        stream.isatty() and console.is_interactive and not console.options.ascii_only
    )
    live = Progress(
        SpinnerColumn(style="cyan"),
        TextColumn("{task.fields[label]}", markup=False, style="cyan"),
        TimeElapsedColumn(),
        console=console,
        transient=True,
        redirect_stdout=False,
        redirect_stderr=False,
        disable=not interactive,
    )
    total = Usage()
    stages = 0

    def usage_line(usage: Usage) -> Text:
        tokens = (
            f"{usage.total_tokens:,}"
            if usage.total_tokens is not None
            else "Not reported"
        )
        cost = f"${usage.cost_usd:f}" if usage.cost_usd is not None else "Not reported"
        return Text.assemble(
            "Tokens: ",
            (tokens, "bold cyan"),
            (" · " if interactive else " | ", "dim"),
            "Cost (USD): ",
            (cost, "bold cyan"),
        )

    lock = Lock()
    stopped = Event()

    def log_activity() -> None:
        while not stopped.wait(10):
            with lock:
                stages = ", ".join(
                    f"{task.description} ({task.elapsed:.0f}s)" for task in live.tasks
                )
                if stages:
                    print(f"Still running: {stages}", file=stream, flush=True)

    @contextmanager
    def stage(action: str) -> Iterator[StageSummary]:
        nonlocal stages
        summary = StageSummary()
        start = monotonic()
        with lock:
            top_level = not live.task_ids
            if interactive and top_level:
                console.rule(
                    Text(action.capitalize(), style="bold cyan"),
                    align="left",
                    style="cyan",
                )
            task_id = live.add_task(
                action, total=None, label="Stage elapsed" if top_level else action
            )
            if not interactive:
                print(f"Started {action}", file=stream, flush=True)
        outcome = "Failed while"
        try:
            yield summary
        except (KeyboardInterrupt, asyncio.CancelledError):
            outcome = "Cancelled while"
            raise
        else:
            outcome = "Finished"
        finally:
            with lock:
                elapsed = monotonic() - start
                live.remove_task(task_id)
                icon, style = {
                    "Finished": ("✓", "green"),
                    "Cancelled while": ("!", "yellow"),
                    "Failed while": ("✗", "red"),
                }[outcome]
                status = f"{icon} {outcome}" if interactive else outcome
                line = Text.assemble(
                    (status, style), f" {action}", (f" ({elapsed:.1f}s)", "dim")
                )
                if outcome == "Finished" and summary.counts:
                    line.append("\n  ")
                    separator = Text(" · " if interactive else " | ", style="dim")
                    line.append(
                        separator.join(
                            Text.assemble(f"{label}: ", (str(count), "bold cyan"))
                            for label, count in summary.counts.items()
                        )
                    )
                if summary.usage is not None:
                    stages += 1
                    total.add(summary.usage)
                    line.append("\n  ")
                    line.append(usage_line(summary.usage))
                if interactive:
                    console.print(line)
                else:
                    print(line.plain, file=stream, flush=True)

    with live:
        if not interactive:
            indicator = Thread(target=log_activity, daemon=True)
            indicator.start()
        try:
            yield stage
        finally:
            if not interactive:
                stopped.set()
                indicator.join()
            if stages > 1:
                line = Text.assemble(
                    ("Generation total  ", "bold cyan"), usage_line(total)
                )
                if interactive:
                    console.print(line)
                else:
                    print(line.plain, file=stream, flush=True)
