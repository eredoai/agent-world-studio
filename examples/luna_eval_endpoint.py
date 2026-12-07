"""Loopback Chat Completions transport for evaluating a Luna model via Codex CLI."""

import argparse
import asyncio
import json
import shutil
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from aiohttp import web
from pydantic import BaseModel, ConfigDict
from verifiers.v1.dialects.chat import ChatDialect


class FunctionCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    arguments: str


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str
    tool_calls: list[FunctionCall]


async def model_turn(
    executable: str, model: str, messages: list, tools: list
) -> tuple[Decision, dict]:
    prompt = (
        "Play the assistant in the supplied conversation and produce its next message. "
        "Use the published functions by returning their names and JSON-encoded argument objects. "
        "The runner executes those calls and supplies the results on your next turn. "
        "Return an empty tool_calls array when finished. Use only this conversation and tool catalog.\n"
        + json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False)
    )
    with tempfile.TemporaryDirectory() as tmp:
        schema = Path(tmp, "schema.json")
        schema.write_text(json.dumps(Decision.model_json_schema()))
        proc = await asyncio.create_subprocess_exec(
            executable,
            "exec",
            "--model",
            model,
            "--ephemeral",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--cd",
            tmp,
            "--sandbox",
            "read-only",
            "--disable",
            "shell_tool",
            "--disable",
            "unified_exec",
            "--disable",
            "apps",
            "-c",
            'web_search="disabled"',
            "--json",
            "--output-schema",
            str(schema),
            "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=tmp,
        )
        try:
            # The runner owns the episode deadline. Disconnecting cancels this handler.
            stdout, _ = await proc.communicate(prompt.encode())
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    if proc.returncode:
        raise RuntimeError(f"Luna CLI exited with status {proc.returncode}")
    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    items = [
        e["item"] for e in events if e["type"] in {"item.started", "item.completed"}
    ]
    if any(i["type"] not in {"agent_message", "reasoning"} for i in items):
        raise RuntimeError("Luna attempted an out-of-band action")
    decisions = [
        e["item"]["text"]
        for e in events
        if e["type"] == "item.completed" and e["item"]["type"] == "agent_message"
    ]
    (usage,) = [e["usage"] for e in events if e["type"] == "turn.completed"]
    return Decision.model_validate_json(decisions[-1]), usage


def serve(executable: str, model: str, max_concurrency: int) -> web.Application:
    capacity = asyncio.Semaphore(max_concurrency)

    async def complete(request: web.Request) -> web.Response:
        body = await request.json()
        if body.get("model") != model:
            raise web.HTTPBadRequest(text=f"This endpoint serves {model}")
        async with capacity:
            decision, usage = await model_turn(
                executable, model, body["messages"], body.get("tools", [])
            )
        calls = [
            {
                "id": f"call_{uuid4().hex}",
                "type": "function",
                "function": call.model_dump(),
            }
            for call in decision.tool_calls
        ]
        message = {"role": "assistant", "content": decision.content or None}
        if calls:
            message["tool_calls"] = calls
        response = {
            "id": f"chatcmpl-{uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls" if calls else "stop",
                    "message": message,
                }
            ],
            "usage": {
                "prompt_tokens": usage["input_tokens"],
                "completion_tokens": usage["output_tokens"],
                "total_tokens": usage["input_tokens"] + usage["output_tokens"],
            },
        }
        if body.get("stream"):
            return web.Response(
                body=b"".join(ChatDialect().stream_events(response)),
                content_type="text/event-stream",
            )
        return web.json_response(response)

    app = web.Application()
    app.router.add_post("/v1/chat/completions", complete)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--codex", default="codex", help="Codex CLI executable or local launcher"
    )
    parser.add_argument("--model", default="gpt-5.6-luna")
    parser.add_argument("--port", type=int, default=18732)
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=2,
        help="Maximum simultaneous model turns",
    )
    args = parser.parse_args()
    if args.max_concurrency < 1:
        parser.error("--max-concurrency must be positive")
    command = shutil.which(args.codex)
    if command is None:
        parser.error(f"Cannot find {args.codex}")
    web.run_app(
        serve(str(Path(command).absolute()), args.model, args.max_concurrency),
        host="127.0.0.1",
        port=args.port,
        handler_cancellation=True,
    )
