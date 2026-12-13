"""Register validated Studio scenarios for Halo's standalone eval-env runner."""

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from functools import partial
from pathlib import Path
from threading import Lock

from halo.environments.registry import register_environment
from halo.environments.rollout_config import RolloutConfig
from halo.log import configure_cli_logging

from . import StudioEnvironment, StudioWorker
from .generic_env_eval import run_generic_env_eval
from .metadata import runner_metadata


def _environment(config: dict) -> StudioEnvironment:
    return StudioEnvironment(**config, portable_names=True)


def _run_task(
    task: dict, *, args: argparse.Namespace, plan: dict, python: str, event
) -> None:
    key = task["id"]
    event(method="start", scenario_id=key)
    try:
        folder = Path(plan["directory"]) / "halo" / key
        folder.mkdir(parents=True)
        dataset = folder / "dataset.jsonl"
        dataset.write_text(
            json.dumps({"id": key, "prompt": task["instruction"]}) + "\n"
        )
        worker_command = [
            python,
            "-m",
            "agent_world_studio.evaluation.worker",
            str(args.dataset),
            plan["revision"],
            key,
            "--record-directory",
            plan["directory"],
        ]
        options = {
            "task": task,
            "worker_command": worker_command,
            "timeout": args.timeout_seconds,
            "record_tool_names": True,
        }
        trace = folder / "trajectory.jsonl"
        # One generic evaluator per task keeps its tool schema and episode local.
        native_args = argparse.Namespace(
            env_type="studio",
            env_kwargs=json.dumps(options),
            training_config=None,
            dataset=str(dataset),
            config=None,
            split="test",
            prompt_field="prompt",
            answer_field="answer",
            id_field="id",
            context_fields=[],
            group_by=None,
            num_examples=1,
            num_samples=1,
            success_threshold=1.0,
            max_workers=1,
            max_turns=args.max_turns,
            episode_timeout=args.timeout_seconds,
            request_timeout=args.timeout_seconds,
            model=args.model,
            base_url=args.base_url,
            api_key=os.environ.get(args.api_key_env) or "EMPTY",
            temperature=None,
            top_p=None,
            max_tokens=None,
            seed=None,
            output_path=None,
            save_trajectories=str(trace),
            trajectory_dir=None,
            save_reasoning=False,
        )
        usage = run_generic_env_eval(native_args)
        _, raw_episode = trace.read_text().splitlines()
        episode = json.loads(raw_episode)
        if episode["id"] != key:
            raise ValueError(f"Halo returned the wrong scenario for {key}")
        if episode.get("generation_error") or episode.get("info", {}).get("error"):
            raise RuntimeError(f"Halo episode failed. See {trace}")
        event(
            method="complete",
            usage=usage,
            episode=episode["info"]["studio"] | {"score": episode["reward"]},
        )
    except BaseException as error:
        event(method="fail", scenario_id=key, error=type(error).__name__)
        raise


def main(project: Path) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset", required=True, type=Path, help="Validated Studio bundle directory"
    )
    parser.add_argument("--model", required=True)
    parser.add_argument("--base_url", required=True, help="OpenAI-compatible endpoint")
    parser.add_argument(
        "--task", action="append", help="Scenario ID (repeatable, defaults to all)"
    )
    parser.add_argument("--max_turns", type=int, default=12)
    parser.add_argument("--timeout-seconds", type=int, default=300)
    parser.add_argument("--max_workers", type=int, default=1)
    parser.add_argument("--api-key-env", default="EVAL_API_KEY")
    parser.add_argument(
        "--judge-settings", help="Trusted Studio rubric model settings as JSON"
    )
    parser.add_argument("--output-dir", type=Path, default=project.parent / "results")
    parser.add_argument("--company", help="Company ID saved alongside this run")
    args = parser.parse_args()
    args.dataset = args.dataset.resolve()
    python = os.environ.get(
        "AGWS_STUDIO_PYTHON", str(project.parent / ".venv/bin/python")
    )
    config = dict(
        backend="halo",
        bundle=str(args.dataset),
        output_dir=str(args.output_dir),
        model=args.model,
        base_url=args.base_url,
        scenario_ids=args.task,
        max_turns=args.max_turns,
        timeout_seconds=args.timeout_seconds,
        max_concurrency=args.max_workers,
        api_key_env=args.api_key_env,
        judge=json.loads(args.judge_settings) if args.judge_settings else None,
    )
    configure_cli_logging()
    register_environment("studio", _environment)
    with (
        redirect_stdout(sys.stderr),
        closing(
            StudioWorker(
                [python, "-m", "agent_world_studio.evaluation.halo_native"],
                timeout=max(60, args.timeout_seconds),
                shared_controller=True,
            )
        ) as controller,
    ):
        plan = controller.request(
            config=config, company=args.company, root=str(project.parent)
        )
        print(f"Evaluation artifacts: {plan['directory']}", file=sys.stderr)
        lock = Lock()

        def event(**request):
            with lock:
                controller.request(**request)

        event(method="runner", metadata=runner_metadata(RolloutConfig()))
        run = partial(_run_task, args=args, plan=plan, python=python, event=event)
        with ThreadPoolExecutor(max_workers=args.max_workers) as pool:
            list(pool.map(run, plan["tasks"]))
        event(method="finish")
    print(plan["directory"])
