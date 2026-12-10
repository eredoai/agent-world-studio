"""Serve the authored Sales responses on the workflow's local generation endpoint.

From the repository root, choose a fresh output directory and run the fixture server.
Use general.toml in place of workflow.toml to exercise a semantic answer and a
dependent pair of Gmail sends. Keep SALES_FIXTURE_KEY set when scoring that bundle.

    run_dir=$(mktemp -d)
    cp tests/fixtures/enterprise_sales/workflow.toml "$run_dir/sales.toml"
    uv run --locked --extra generation --extra automationbench python \
        tests/integration/serve_sales_fixture.py "$run_dir/sales.toml"

In another shell, set run_dir to the same path and generate the bundle:

    export SALES_FIXTURE_KEY=fixture
    uv run --locked --extra generation --extra automationbench agws generate --config "$run_dir/sales.toml"
    uv run --locked --extra automationbench agws validate --bundle "$run_dir/run/bundles/default"

Serve the resulting reference actions on the separate evaluation endpoint:

    uv run --locked --all-packages --extra automationbench python \
        tests/integration/prime/scripted_model.py "$run_dir/sales.toml"

In a third shell, evaluate the controls using the same run_dir:

    uv run --locked --extra automationbench --extra inspect agws evaluate --config "$run_dir/sales.toml"
"""

import argparse
import json
import re
import sys
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from enterprise_sales import (
    WORLD,
    case_population,
    company_data,
    plan_response,
    general_plan,
    general_population,
    general_case,
    grade_summary,
)


def response_for(prompt: str) -> dict:
    if prompt.startswith("{"):
        return grade_summary(json.loads(prompt))
    schemas = [
        *WORLD,
        "BehaviorProposal",
        "GeneralBehaviorProposal",
        "GeneralCase",
        "GeneralPopulation",
        "CasePopulation",
        "CompanyData",
        "NegativeCase",
    ]
    schema = next(
        name for name in schemas if re.search(r'"title":\s*"' + name + '"', prompt)
    )
    if schema in WORLD:
        return WORLD[schema]
    if schema in ("BehaviorProposal", "GeneralBehaviorProposal"):
        behavior = next(
            line.removeprefix("Selected behavior: ")
            for line in prompt.splitlines()
            if line.startswith("Selected behavior: ")
        )
        return (
            general_plan(behavior)
            if schema == "GeneralBehaviorProposal"
            else plan_response(behavior)
        )
    if schema in ("CasePopulation", "GeneralPopulation", "GeneralCase"):
        context = next(
            json.loads(line) for line in prompt.splitlines() if line.startswith("{")
        )
        if schema == "GeneralPopulation":
            return general_population(
                context["plan"]["behavior_id"], context["baseline"]["domain_rows"]
            )
        if schema == "GeneralCase":
            (record_id,) = context["references"]["roles"].values()
            return general_case(context["plan"]["behavior_id"], record_id)
        return case_population(
            context["task"]["behavior_kind"], context["baseline"]["domain_rows"]
        )
    if schema == "CompanyData":
        return company_data()
    return {"wrong_value": "3120"}


class SalesHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = request["messages"]
        if len(messages) > 2:
            print(messages[-1]["content"], file=sys.stderr, flush=True)
        response = response_for(messages[1]["content"])
        content = json.dumps(
            {"choices": [{"message": {"content": json.dumps(response)}}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    with args.config.open("rb") as source:
        config = tomllib.load(source)
    url = urlsplit(config["generation"]["models"]["default"]["base_url"])
    if url.hostname != "127.0.0.1" or url.path != "/v1" or url.port is None:
        parser.error("Configure a loopback base_url with an explicit port and /v1.")
    with ThreadingHTTPServer((url.hostname, url.port), SalesHandler) as server:
        server.serve_forever()
