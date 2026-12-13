"""Run in a clean published Sales checkout after locking both interpreter environments."""

import json
import os
import subprocess
import sys
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from agent_world_studio.publication.catalog import Catalog
from agent_world_studio.runtime.bundle import load_bundle
from agent_world_studio.scenarios import ScenarioArtifacts
from agent_world_studio.verification.trajectory import resolve_arguments


@contextmanager
def reference_model(case: ScenarioArtifacts):
    requests = Counter()
    actions = case.reference_solution.actions
    tool_names = {key.replace(".", "__") for key in case.task.allowed_tool_ids}

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.path == "/v1/chat/completions"
            assert self.headers["Authorization"] == "Bearer test-halo-key"
            assert body["model"] == "halo-check"
            assert {t["function"]["name"] for t in body["tools"]} == tool_names
            messages = body["messages"]
            assert (
                next(m["content"] for m in messages if m["role"] == "user")
                == case.task.instruction
            )
            turn = sum(m["role"] == "assistant" for m in messages)
            requests[turn] += 1
            message = {
                "role": "assistant",
                "content": case.reference_solution.final_answer or "Done.",
            }
            reason = "stop"
            if turn < len(actions):
                action = actions[turn]
                observations = [
                    json.loads(m["content"]) for m in messages if m["role"] == "tool"
                ]
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call_{turn}",
                            "type": "function",
                            "function": {
                                "name": action.tool_id.replace(".", "__"),
                                "arguments": json.dumps(
                                    resolve_arguments(action.arguments, observations)
                                ),
                            },
                        }
                    ],
                }
                reason = "tool_calls"
            response = json.dumps(
                {
                    "id": f"chat-{turn}",
                    "model": "halo-check",
                    "object": "chat.completion",
                    "created": 0,
                    "choices": [
                        {"index": 0, "message": message, "finish_reason": reason}
                    ],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                    },
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_request(self, code="-", size="-") -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            thread.join()


def check_native_halo() -> None:
    root = Path.cwd()
    company = Catalog.load(root).select("fieldstone_sales")
    bundle = load_bundle(
        company.bundle(root), expected_revision=company.bundle_revision
    )
    key = "confirmed_contact_role_correction_001-v001"
    case = bundle.scenario(key)
    env = os.environ | {"EVAL_API_KEY": "test-halo-key", "UV_OFFLINE": "1"}
    with reference_model(case) as (url, requests):
        args = ["--model", "halo-check", "--task", key]
        directory = Path(
            subprocess.check_output(
                [
                    "uv",
                    "run",
                    "--locked",
                    "--project",
                    "halo",
                    "halo",
                    "run",
                    "eval-env",
                    "--root",
                    "halo",
                    "--dataset",
                    str(company.bundle(root)),
                    "--base_url",
                    url,
                    *args,
                ],
                env=env,
                text=True,
                timeout=180,
            ).strip()
        )
        native = json.loads((directory / "results.json").read_bytes())
        launcher = json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    str(root / "companies" / company.id / "eval.py"),
                    "evaluate",
                    "--backend",
                    "halo",
                    "--endpoint",
                    url,
                    *args,
                ],
                env=env,
                timeout=180,
            )
        )
    assert requests == Counter(
        {i: 2 for i in range(1 + len(case.reference_solution.actions))}
    )
    assert launcher["episodes"] == native["episodes"]
    expected = next(r for r in case.validation_report.replays if r.case == "reference")
    (episode,) = native["episodes"]
    assert episode["score"] == expected.score == 1
    assert episode["assertions"] == {a.id: a.passed for a in expected.assertions}
    for run in (directory, Path(launcher["directory"])):
        meta, trace = [
            json.loads(line)
            for line in (run / "halo" / key / "trajectory.jsonl")
            .read_text()
            .splitlines()
        ]
        assert meta["type"] == "meta" and meta["env_type"] == "studio"
        assert (
            trace["id"] == key
            and trace["info"]["studio"]["assertions"] == episode["assertions"]
        )
        assert trace["stats"]["tool_calls"] == len(case.reference_solution.actions)
        assert (run / "progress" / f"{key}.start.json").is_file()
        assert (run / "progress" / f"{key}.grade.json").is_file()
        names = json.loads(
            (run / "private" / "halo_tools" / f"{key}.json").read_bytes()
        )
        assert names["portable_names"] is True
        assert names["solver_to_canonical"] == {
            name.replace(".", "__"): name for name in case.task.allowed_tool_ids
        }
    print(
        f"{key} scored 1 with {len(episode['assertions'])} matching assertions through both native Halo and the launcher"
    )


if __name__ == "__main__":
    check_native_halo()
