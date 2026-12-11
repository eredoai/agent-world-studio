"""Launch the pinned Halo CLI and record its native attempts with Studio's runtime."""

import json
import os
import subprocess
import sys
from pathlib import Path

from pydantic import AnyHttpUrl

from ..models import require_secure_model_endpoint
from ..publication.catalog import Catalog
from ..runtime.bundle import EvaluationBundle, load_bundle
from .config import EvaluationConfig
from .recording import RunRecorder


def evaluate(config: EvaluationConfig, halo_project: Path, *, company: str) -> dict:
    project = halo_project.resolve()
    command = [
        "uv",
        "run",
        "--locked",
        "--no-python-downloads",
        "--project",
        str(project),
        "halo",
        "run",
        "eval-env",
        "--root",
        str(project),
        "--dataset",
        str(config.bundle.resolve()),
        "--company",
        company,
        "--model",
        config.model,
        "--base_url",
        config.base_url,
        "--output-dir",
        str(config.output_dir.resolve()),
        "--max_turns",
        str(config.max_turns),
        "--timeout-seconds",
        str(config.timeout_seconds),
        "--max_workers",
        str(config.max_concurrency or 1),
        "--api-key-env",
        config.api_key_env,
    ]
    for scenario_id in config.scenario_ids or []:
        command.extend(["--task", scenario_id])
    if config.judge is not None:
        command.extend(["--judge-settings", config.judge.model_dump_json()])
    directory = subprocess.check_output(
        command, text=True, env=os.environ | {"AGWS_STUDIO_PYTHON": sys.executable}
    ).strip()
    return json.loads((Path(directory) / "results.json").read_bytes())


def _prepare(request: dict) -> tuple[RunRecorder, dict]:
    config = EvaluationConfig.model_validate(request["config"])
    if os.environ.get(config.api_key_env):
        require_secure_model_endpoint(AnyHttpUrl(config.base_url))
    company = request.get("company")
    revision = None
    root = Path(request["root"])
    if (root / "catalog.json").is_file():
        entry = Catalog.load(root).select(company or config.bundle.parent.name)
        if config.bundle.resolve() != entry.bundle(root).resolve():
            raise ValueError("Halo's dataset must match the selected catalog entry")
        if config.output_dir.resolve().is_relative_to((root / "companies").resolve()):
            raise ValueError("Choose a results directory outside the company data")
        company, revision = entry.id, entry.bundle_revision
    bundle = load_bundle(config.bundle, expected_revision=revision)
    config.judge = config.native_judge(bundle)
    recorder = RunRecorder.create(config, bundle, company=company)
    return recorder, {
        "tasks": task_specs(bundle, recorder.config.scenario_ids),
        "directory": str(recorder.directory),
        "revision": bundle.manifest.bundle_revision,
        "judge": config.judge.model_dump_json() if config.judge else None,
    }


def task_specs(bundle: EvaluationBundle, scenario_ids: list[str]) -> list[dict]:
    catalog = {tool.id: tool for tool in bundle.world.catalog.tools}
    tasks = []
    for key in scenario_ids:
        task = bundle.scenario(key).task
        tasks.append(
            {
                "id": key,
                "instruction": task.instruction,
                "tools": [
                    catalog[name].model_dump(
                        include={"id", "description", "parameters"}
                    )
                    for name in task.allowed_tool_ids
                ],
            }
        )
    return tasks


def record_event(recorder: RunRecorder, event: dict) -> None:
    match event["method"]:
        case "start":
            recorder.start(event["scenario_id"])
        case "complete":
            recorder.complete(event["episode"])
        case "fail":
            recorder.fail(event["error"], event["scenario_id"])
        case _:
            raise ValueError(f"Unknown Halo run event {event['method']!r}")


def _control() -> None:
    recorder, plan = _prepare(json.loads(sys.stdin.readline()))
    print(json.dumps(plan), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        if request["method"] == "finish":
            recorder.finish()
        else:
            record_event(recorder, request)
        print("{}", flush=True)


if __name__ == "__main__":
    _control()
