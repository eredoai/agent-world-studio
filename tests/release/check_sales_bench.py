"""Check the Sales Bench release from its checkout using its Python environment."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

CLI = [sys.executable, "sales_bench.py"]
TASK = "confirmed_contact_role_correction_001-v001"


def output(*args: str) -> object:
    return json.loads(subprocess.check_output([*CLI, *args], timeout=90))


def test_published_catalog_and_seed() -> None:
    manifest = output("tasks")
    assert (
        manifest["bundle_revision"]
        == "9dc09a0e8762da1dc87074892950dbcdcdebaaa071f84493155865315ec2d76e"
    )
    assert len(manifest["tasks"]) == 20
    assert {item["app"] for item in output("apps")} == {"gmail", "slack"}
    assert len(output("tools")) == 54
    counts = output("tables", "--task", TASK)["row_counts"]
    assert counts == {
        "accounts": 2,
        "contacts": 32,
        "opportunities": 0,
        "follow_ups": 0,
        "leads": 0,
    }
    contacts = output("rows", "contacts", "--task", TASK)
    assert any(
        row["id"] == "fd7f03c2c5ea1fd4" and row["job_title"] == "Procurement Analyst"
        for row in contacts
    )
    messages = output("app-data", "gmail", "--task", TASK, "--collection", "messages")
    assert any(message["subject"] == "Case fd7f03c2c5ea1fd4" for message in messages)
    users = output("app-data", "slack", "--task", TASK, "--collection", "users")
    assert len(users) >= 12


@contextmanager
def mcp_server():
    with (
        subprocess.Popen(
            [*CLI, "serve", "--task", TASK],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as process,
        ThreadPoolExecutor(max_workers=1) as reader,
    ):
        ids = count(1)

        def write(message: dict) -> None:
            process.stdin.write(
                json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n"
            )
            process.stdin.flush()

        def request(method: str, params: dict) -> dict:
            number = next(ids)
            write({"id": number, "method": method, "params": params})
            # Windows pipes support blocking reads but cannot be polled with select().
            line = reader.submit(process.stdout.readline).result(timeout=90)
            response = json.loads(line)
            assert response["id"] == number, response
            return response

        try:
            initialized = request(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "release-test", "version": "1"},
                },
            )
            expected = output("task", TASK)
            assert initialized["result"]["instructions"] == expected["instruction"]
            write({"method": "notifications/initialized"})
            tools = request("tools/list", {})["result"]["tools"]
            assert {tool["name"] for tool in tools} == set(expected["allowed_tool_ids"])
            yield request
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
        assert process.returncode == 0


def test_mcp_reads_writes_and_isolates_two_attempts() -> None:
    def call(request, tool: str, arguments: dict) -> dict:
        result = request("tools/call", {"name": tool, "arguments": arguments})["result"]
        assert not result.get("isError"), result
        return json.loads(result["content"][0]["text"])

    def contact(request) -> dict:
        records = call(
            request, "contacts_search", {"filters": {"email": "maya.chen@example.test"}}
        )["records"]
        return next(row for row in records if row["id"] == "fd7f03c2c5ea1fd4")

    def channel(request) -> list:
        return call(
            request,
            "deal_team_messaging.slack_list_channel_messages",
            {"channel": "Cea56042ccd"},
        )["messages"]

    with mcp_server() as first, mcp_server() as second:
        assert (
            contact(first)["job_title"]
            == contact(second)["job_title"]
            == "Procurement Analyst"
        )
        original = channel(second)
        assert original and channel(first) == original
        mail = call(
            first,
            "buyer_email.gmail_get_email_by_id",
            {"message_id": "75b556714237ddd8"},
        )
        assert mail["message"]["subject"] == "Case fd7f03c2c5ea1fd4"
        call(
            first,
            "contacts_update",
            {
                "id": "fd7f03c2c5ea1fd4",
                "changes": {"job_title": "Strategic Sourcing Lead"},
            },
        )
        call(
            first,
            "deal_team_messaging.slack_send_channel_message",
            {"channel": "Cea56042ccd", "text": "Release test handoff"},
        )
        assert contact(first)["job_title"] == "Strategic Sourcing Lead"
        assert contact(second)["job_title"] == "Procurement Analyst"
        assert any(
            message["text"] == "Release test handoff" for message in channel(first)
        )
        assert channel(second) == original
        denied = first("tools/call", {"name": "follow_ups_create", "arguments": {}})
        assert "Unknown tool" in denied["error"]["message"]


def test_evaluate_uses_supplied_model_endpoint_and_key() -> None:
    requests = []
    email_filter = {"email": "maya.chen@example.test"}
    search_inputs = [json.dumps(email_filter), email_filter]

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers["Authorization"], request))
            turn = len(requests) - 1
            message = {"role": "assistant", "content": "Done."}
            finish_reason = "stop"
            if turn < len(search_inputs):
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"search_{turn}",
                            "type": "function",
                            "function": {
                                "name": "contacts_search",
                                "arguments": json.dumps(
                                    {"filters": search_inputs[turn]}
                                ),
                            },
                        }
                    ],
                }
                finish_reason = "tool_calls"
            body = json.dumps(
                {
                    "id": "release-check",
                    "object": "chat.completion",
                    "created": 0,
                    "model": request["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": message,
                            "finish_reason": finish_reason,
                        }
                    ],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with (
        HTTPServer(("127.0.0.1", 0), Endpoint) as server,
        TemporaryDirectory() as destination,
    ):
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            report = output(
                "evaluate",
                "--model",
                "fieldstone-test-model",
                "--endpoint",
                f"http://127.0.0.1:{server.server_port}/v1",
                "--api-key",
                "fixture-credential",
                "--task",
                TASK,
                "--max-turns",
                "3",
                "--timeout-seconds",
                "30",
                "--output",
                destination,
            )
        finally:
            server.shutdown()
            thread.join()
        first, retry, final = [body for _, _, body in requests]
        assert all(path == "/v1/chat/completions" for path, _, _ in requests)
        assert all(auth == "Bearer fixture-credential" for _, auth, _ in requests)
        assert first["model"] == report["model"] == "fieldstone-test-model"
        error = retry["messages"][-1]
        assert error["tool_call_id"] == "search_0"
        assert "invalid_arguments" in error["content"]
        result = final["messages"][-1]
        assert result["tool_call_id"] == "search_1"
        records = json.loads(result["content"])["records"]
        assert any(row["id"] == "fd7f03c2c5ea1fd4" for row in records)
        assert all(row["email"] == email_filter["email"] for row in records)
        parameters = {
            tool["function"]["name"]: tool["function"]["parameters"]
            for tool in first["tools"]
        }
        filters = parameters["contacts_search"]["properties"]["filters"]
        assert filters["type"] == "object"
        assert set(filters["properties"]) == {"account", "email"}
        assert filters["properties"]["email"]["type"] == "string"
        assert filters["additionalProperties"] is False
        changes = parameters["contacts_update"]["properties"]["changes"]
        assert changes["type"] == "object" and changes["required"] == ["job_title"]
        (attempt,) = report["episodes"]
        assert (attempt["scenario_id"], attempt["score"], attempt["tool_calls"]) == (
            TASK,
            0,
            2,
        )
        directory = Path(report["directory"])
        assert json.loads((directory / "results.json").read_text()) == report
        assert (directory / "halo.jsonl").stat().st_size > 0
        assert "fixture-credential" not in (directory / "config.json").read_text()


if __name__ == "__main__":
    test_published_catalog_and_seed()
    test_mcp_reads_writes_and_isolates_two_attempts()
    test_evaluate_uses_supplied_model_endpoint_and_key()
    print(
        "Passed catalog, seed, MCP, attempt isolation and authenticated Halo endpoint checks."
    )
