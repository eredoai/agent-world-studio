"""Private stdio control channel for local evaluation adapters."""

import argparse
import asyncio
import json
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from ..models import ModelSettings
from ..runtime.bundle import load_bundle
from ..runtime.episode import StudioEpisode, open_episode

if TYPE_CHECKING:
    from ..verification.judge import RubricJudge
    from .recording import RunRecorder


def _reply(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False), flush=True)


async def _handle(
    episode: StudioEpisode,
    request: dict,
    recorder: "RunRecorder | None",
    judge: "RubricJudge | None",
) -> dict:
    match request["method"]:
        case "halo_tools" if recorder is not None:
            from .halo_native import record_tool_names

            record_tool_names(recorder, episode, request)
            return {}
        case "call":
            result = episode.session.execute(request["tool"], request["arguments"])
            return result.model_dump(mode="json")
        case "grade":
            answer = request.get("final_answer", "")
            if recorder is not None:
                result = await recorder.grade(episode, answer)
                return result.model_dump(mode="json")
            grade = await asyncio.to_thread(episode.prepare_grade(answer, judge=judge))
            return episode.diagnostics(grade) | {"score": grade.score}
        case "reset":
            episode.reset()
            return {"reset": True}
        case _:
            raise ValueError("Unknown worker method")


async def _serve(
    episode: StudioEpisode,
    *,
    mcp: bool,
    recorder: "RunRecorder | None",
    judge: "RubricJudge | None",
) -> None:
    async with AsyncExitStack() as stack:
        ready = {"ready": episode.scenario.scenario.id}
        if recorder is not None:
            await stack.enter_async_context(recorder.heartbeat(ready["ready"]))
        if mcp:
            from ..runtime.http_tools import serve_tools

            ready["prompt"] = episode.scenario.task.instruction
            ready["url"] = await stack.enter_async_context(
                serve_tools(episode.session, ready["prompt"])
            )
        _reply(ready)
        while line := await asyncio.to_thread(sys.stdin.readline):
            _reply(await _handle(episode, json.loads(line), recorder, judge))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle")
    parser.add_argument("revision", nargs="?")
    parser.add_argument("scenario", nargs="?")
    grading = parser.add_mutually_exclusive_group()
    grading.add_argument(
        "--record-directory", type=Path, help="Trusted evaluation run directory"
    )
    grading.add_argument(
        "--judge-settings", help="Trusted rubric model settings as JSON"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--mcp", action="store_true")
    args = parser.parse_args()
    if args.list:
        if args.revision or args.scenario:
            parser.error("Task listing takes only a bundle path")
        selected = None
        revision = None
        if args.record_directory:
            from .recording import RunRecorder

            config = RunRecorder.open(args.record_directory).config
            selected = config.scenario_ids
            revision = config.bundle_revision
        bundle = load_bundle(
            args.bundle, scenario_ids=selected, expected_revision=revision
        )
        manifest = bundle.manifest
        _reply(
            [
                {
                    "id": key,
                    "prompt": bundle.scenario(key).task.instruction,
                    "bundle_revision": manifest.bundle_revision,
                }
                for key in selected or manifest.scenario_ids
            ]
        )
        return
    if not args.revision or not args.scenario:
        parser.error("Opening an episode requires its bundle revision and scenario ID")
    bundle = load_bundle(
        args.bundle, scenario_id=args.scenario, expected_revision=args.revision
    )
    recorder = None
    if args.record_directory is not None:
        from .recording import RunRecorder

        recorder = RunRecorder.open(args.record_directory)
        if recorder.config.bundle_revision != args.revision:
            raise ValueError("Worker bundle revision differs from its evaluation run")
    judge = None
    if args.judge_settings is not None:
        from ..verification.judge import model_judge

        judge = model_judge(ModelSettings.model_validate_json(args.judge_settings))
    with open_episode(bundle, args.scenario) as episode:
        asyncio.run(_serve(episode, mcp=args.mcp, recorder=recorder, judge=judge))


if __name__ == "__main__":
    main()
