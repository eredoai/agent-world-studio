import re
from io import StringIO

import pytest

from agent_world_studio.generation.progress import console_progress, generation_stage


def test_terminal_shows_active_work_and_completed_stage_counts(monkeypatch):
    pytest.importorskip("rich")
    from rich.text import Text

    terminal = StringIO()
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("TTY_INTERACTIVE", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)

    with console_progress(terminal) as progress:
        with generation_stage(progress, "generating the world") as summary:
            with (
                progress("generating the company profile"),
                progress("generating the domain model"),
            ):
                active = terminal.getvalue()
                assert "generating the company profile" in active
                assert "generating the domain model" in active
                assert re.search(r"\x1b\[\d+(?:;\d+)*m", active)
            summary.counts = {"Entities": 2, "Tools": 7}
    transcript = Text.from_ansi(terminal.getvalue()).plain
    assert "✓ Finished generating the world" in transcript
    assert "Entities: 2 · Tools: 7" in transcript
