"""Launch the pinned Halo CLI and record its native attempts with Studio's runtime."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from uuid import UUID

from pydantic import AnyHttpUrl, StrictBool

from ..artifacts import write_json
from ..llm.usage import Usage
from ..models import (
    ContractModel,
    NonBlankText,
    Sha256Digest,
    Slug,
    require_secure_model_endpoint,
)
from ..publication.catalog import Catalog
from ..runtime.bundle import EvaluationBundle, load_bundle
from ..runtime.episode import StudioEpisode
from .config import EvaluationConfig
from .environment import RunnerMetadata
from .progress import evaluation_progress
from .recording import RunRecorder
from .results import AttemptStart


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
    bundle = load_bundle(
        config.bundle, expected_revision=revision, scenario_ids=config.scenario_ids
    )
    recorder = RunRecorder.create(config, bundle, company=company)
    return recorder, {
        "tasks": task_specs(bundle, recorder.config.scenario_ids),
        "directory": str(recorder.directory),
        "revision": bundle.manifest.bundle_revision,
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


class HaloToolNames(ContractModel):
    run_id: UUID
    attempt_id: UUID
    company: Slug
    scenario_id: Slug
    bundle_revision: Sha256Digest
    runtime_revision: Sha256Digest
    portable_names: StrictBool
    solver_to_canonical: dict[NonBlankText, NonBlankText]


def record_tool_names(
    recorder: RunRecorder, episode: StudioEpisode, request: dict
) -> None:
    """Save the runner's registered names on the private worker channel."""
    config = recorder.config
    key = episode.scenario.scenario.id
    if (
        config.backend != "halo"
        or key not in config.scenario_ids
        or config.bundle_revision != episode.manifest.bundle_revision
    ):
        raise ValueError("Tool registration differs from the Halo evaluation")
    start = AttemptStart.model_validate_json(
        (recorder.directory / "progress" / f"{key}.start.json").read_bytes()
    )
    record = HaloToolNames(
        run_id=config.run_id,
        attempt_id=start.attempt_id,
        company=config.company,
        scenario_id=key,
        bundle_revision=config.bundle_revision,
        runtime_revision=config.runtime_revision,
        portable_names=request["portable_names"],
        solver_to_canonical=request["solver_to_canonical"],
    )
    names = record.solver_to_canonical
    expected = {tool.id for tool in episode.session.tools()}
    if len(names) != len(expected) or set(names.values()) != expected:
        raise ValueError("Halo must register each task tool exactly once")
    if record.portable_names:
        if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", n) for n in names):
            raise ValueError("Invalid portable Halo tool name")
    elif any(name != canonical for name, canonical in names.items()):
        raise ValueError("Canonical Halo tools must preserve Studio IDs")
    directory = recorder.directory / "private" / "halo_tools"
    if directory.resolve() != directory:
        raise ValueError("Halo tool names must stay inside the run")
    directory.mkdir(mode=0o700, exist_ok=True)
    write_json(directory / f"{key}.json", record)


def record_event(recorder: RunRecorder, event: dict) -> None:
    match event["method"]:
        case "runner":
            config = recorder.config
            if config.environment is None:
                raise ValueError("Unexpected runner metadata")
            runner = RunnerMetadata.model_validate(event["metadata"])
            if config.environment.runner is not None:
                if config.environment.runner != runner:
                    raise ValueError(
                        "Halo runner metadata differs from the recorded run"
                    )
                return
            config.environment.runner = runner
            write_json(
                recorder.directory / "config.json",
                config.model_dump(mode="json", by_alias=True),
            )
        case "start":
            recorder.start(event["scenario_id"])
        case "complete":
            solver = Usage()
            for usage in event.get("usage", []):
                solver.record(usage)
            recorder.complete(
                event["episode"], solver_usage=solver if solver.calls else None
            )
        case "fail":
            recorder.fail(event["error"], event["scenario_id"])
        case _:
            raise ValueError(f"Unknown Halo run event {event['method']!r}")


def _control() -> None:
    recorder, plan = _prepare(json.loads(sys.stdin.readline()))
    with evaluation_progress(recorder, sys.stderr):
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
