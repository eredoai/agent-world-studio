import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TextIO

from pydantic import AnyHttpUrl

from ..models import require_secure_model_endpoint
from ..runtime.bundle import EvaluationBundle, load_bundle
from .config import EvaluationConfig
from .progress import evaluation_progress
from .recording import RunRecorder
from .resume import resume_attempts
from .results import SavedConfig


def _prime(config: SavedConfig, directory: Path, env: dict[str, str]) -> None:
    executable = Path(sys.executable).with_name("vf-run")
    if not executable.is_file():
        raise ValueError(
            "Install the agent-world-studio-taskset workspace package for verifiers-v1"
        )
    args = [
        str(executable),
        "agent-world-studio-taskset",
        "--env.taskset.world_path",
        str(config.bundle),
        "--env.taskset.record_directory",
        str(directory.resolve()),
        "--select.include.ids",
        json.dumps(config.scenario_ids),
        "--env.agent.harness.id",
        config.harness,
        "--env.agent.runtime.type",
        "subprocess",
        "--env.agent.max_turns",
        str(config.max_turns),
        "--env.timeout.episode",
        str(config.timeout_seconds),
        "-m",
        config.model,
        "--client.type",
        "eval",
        "--client.base_url",
        config.base_url,
        "--client.api_key_var",
        config.api_key_env,
        "-r",
        "1",
        "-o",
        str(directory),
        "--run.dir",
        "prime",
    ]
    if config.max_concurrency is not None:
        args.extend(["-c", str(config.max_concurrency)])
    subprocess.run(args, check=True, stdout=sys.stderr, env=env)


def _halo(recorder: RunRecorder, bundle: EvaluationBundle, env: dict[str, str]) -> None:
    from .halo_native import record_event, task_specs

    config = recorder.config
    directory = recorder.directory
    executable = config.halo_executable or shutil.which("agws-halo")
    if not executable or not Path(executable).is_file():
        raise ValueError(
            "Sync the Halo evaluation project and set halo_executable to its agws-halo executable"
        )
    request = {
        "config": config.model_dump(mode="json", by_alias=True, exclude={"judge"}),
        "studio_python": sys.executable,
        "bundle_revision": bundle.manifest.bundle_revision,
        "directory": str(directory),
        "tasks": task_specs(bundle, config.scenario_ids),
        "report_events": True,
    }
    with subprocess.Popen(
        [str(executable)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    ) as process:
        try:
            process.stdin.write(json.dumps(request))
            process.stdin.close()
            for line in process.stdout:
                if line.startswith("AGWS_EVENT "):
                    record_event(recorder, json.loads(line.removeprefix("AGWS_EVENT ")))
                else:
                    sys.stderr.write(line)
        except BaseException:
            process.kill()
            raise
        if return_code := process.wait():
            raise subprocess.CalledProcessError(return_code, process.args)
    # Custom executables can implement the original trace-only contract.
    recorded_ids = []
    for line in (directory / "halo.jsonl").read_text().splitlines():
        record = json.loads(line)
        if record["type"] == "episode":
            recorder.complete(record["info"]["studio"] | {"score": record["reward"]})
            recorded_ids.append(record["info"]["studio"]["scenario_id"])
    if sorted(recorded_ids) != sorted(config.scenario_ids):
        raise ValueError("Halo trace differs from the selected scenarios")


def _run(recorder: RunRecorder, bundle: EvaluationBundle, env: dict[str, str]) -> None:
    config = recorder.config
    directory = recorder.directory
    if config.backend == "verifiers-v1":
        _prime(config, directory, env)
    elif config.backend == "inspect-ai":
        try:
            from .inspect_backend import run_inspect
        except ModuleNotFoundError as error:
            if error.name != "inspect_ai":
                raise
            raise ValueError(
                "Install the Studio inspect extra for inspect-ai"
            ) from error

        run_inspect(recorder, bundle, api_key=env.get(config.api_key_env) or "EMPTY")
    else:
        _halo(recorder, bundle, env)


def evaluate(
    config: EvaluationConfig,
    *,
    company: str | None = None,
    resume_from: Path | None = None,
    progress: TextIO | None = None,
) -> dict:
    env = os.environ.copy()
    endpoint = AnyHttpUrl(config.base_url)
    if env.get(config.api_key_env):
        require_secure_model_endpoint(endpoint)
    elif endpoint.scheme == "http":
        # Pin keyless HTTP runs before any runner can load a fallback credential.
        env[config.api_key_env] = "EMPTY"
    bundle = load_bundle(config.bundle, scenario_ids=config.scenario_ids)
    recorder = RunRecorder.create(config, bundle, company=company)
    print(f"Evaluation artifacts: {recorder.directory}", file=sys.stderr)
    try:
        pending = recorder.config.scenario_ids
        if resume_from is not None:
            pending = resume_attempts(recorder, resume_from)
        with evaluation_progress(recorder, progress):
            if pending:
                # The durable configuration always lists the complete inventory.
                invocation = RunRecorder(
                    recorder.directory,
                    recorder.config.model_copy(update={"scenario_ids": pending}),
                )
                _run(invocation, bundle, env)
            return recorder.finish().model_dump(mode="json")
    except subprocess.CalledProcessError as error:
        recorder.fail(f"exit code {error.returncode}")
        raise ValueError(
            f"{config.backend} exited with code {error.returncode}. See {recorder.directory}"
        ) from error
    except BaseException as error:
        recorder.fail(type(error).__name__)
        raise
