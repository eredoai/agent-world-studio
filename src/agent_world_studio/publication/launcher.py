"""Inspect a published company, run its controls and evaluate a model."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from tempfile import mkdtemp

from ..app_providers import ProviderUnavailable
from ..artifacts import write_json
from ..bundle_manifest import BundleManifest
from ..evaluation.config import EvaluationConfig
from ..models import ModelSettings
from ..runtime.bundle import EvaluationBundle, load_bundle
from .catalog import Catalog, Company


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def _parser(catalog: Catalog, company: str | None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    if company is None:
        parser.add_argument("--company", choices=[c.id for c in catalog.companies])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="Finish installing the selected native runners")
    commands.add_parser("companies", help="List published companies and revisions")
    commands.add_parser("tasks", help="List tasks and revisions")
    task = commands.add_parser(
        "task", help="Read one instruction and its tool permissions"
    )
    task.add_argument("id")
    commands.add_parser("apps", help="List configured services")
    tools = commands.add_parser("tools", help="List tools or show one tool schema")
    tools.add_argument("id", nargs="?")
    tools.add_argument("--task")
    tables = commands.add_parser(
        "tables", help="Inspect table schemas and write permissions"
    )
    tables.add_argument("--task", help="Include initial row counts")
    rows = commands.add_parser("rows", help="Read a task's initial table rows")
    rows.add_argument("table")
    app = commands.add_parser(
        "app-data", help="Read a task's initial application state"
    )
    app.add_argument("app")
    app.add_argument("--collection")
    for command in (app, rows):
        command.add_argument("--limit", type=_positive)
        command.add_argument("--task", required=True)
    serve = commands.add_parser(
        "serve", help="Serve one isolated scenario over stdio MCP"
    )
    serve.add_argument("--task", required=True)
    controls = commands.add_parser(
        "controls", help="Replay the published scoring controls"
    )
    evaluate = commands.add_parser(
        "evaluate", help="Evaluate a model on the selected companies"
    )
    for command in (controls, evaluate):
        command.add_argument(
            "--task", dest="scenario_ids", action="append", metavar="ID"
        )
        command.add_argument(
            "--output", type=Path, help="Override the shared results directory"
        )
    evaluate.add_argument("--model", required=True)
    evaluate.add_argument("--endpoint", required=True)
    evaluate.add_argument(
        "--api-key", help="Endpoint credential (default: EVAL_API_KEY)"
    )
    evaluate.add_argument(
        "--backend", choices=catalog.backends, default=catalog.backends[0]
    )
    evaluate.add_argument("--max-turns", type=_positive, default=12)
    evaluate.add_argument("--timeout-seconds", type=_positive, default=180)
    evaluate.add_argument(
        "--judge-model",
        help="Model for tasks with a semantic rubric (defaults to --model)",
    )
    evaluate.add_argument(
        "--judge-endpoint", help="Judge base URL (defaults to --endpoint)"
    )
    dashboard = commands.add_parser("dashboard", help="Open the repository dashboard")
    dashboard.add_argument("--port", type=_positive, default=8501)
    dashboard.add_argument(
        "--no-browser", action="store_true", help="Serve without opening a browser"
    )
    return parser


def _inspect(bundle: EvaluationBundle, args: argparse.Namespace) -> object:
    match args.command:
        case "tasks":
            manifest = bundle.manifest
            tasks = []
            for key in manifest.scenario_ids:
                item = bundle.scenario(key)
                tasks.append(
                    {
                        "id": key,
                        "family": item.task.family_id,
                        "difficulty": item.task.difficulty,
                        "state_revision": item.scenario.state_revision,
                        "verifier_revision": item.scenario.verifier_revision,
                    }
                )
            return {
                "bundle_revision": manifest.bundle_revision,
                "world_revision": manifest.world_revision,
                "task_plans_revision": manifest.task_plans_revision,
                "tasks": tasks,
            }
        case "task":
            return bundle.scenario(args.id).task.model_dump(mode="json")
        case "apps":
            return [
                app.model_dump(mode="json") for app in bundle.world.services.services
            ]
        case "tools":
            available = bundle.world.catalog.tools
            if args.task:
                allowed = set(bundle.scenario(args.task).task.allowed_tool_ids)
                available = [tool for tool in available if tool.id in allowed]
            if args.id:
                for tool in available:
                    if tool.id == args.id:
                        return tool.model_dump(mode="json", exclude_none=True)
                raise ValueError(f"Unknown tool in this catalog: {args.id}")
            return [{"id": tool.id, "source": tool.source} for tool in available]
        case "tables":
            schema = bundle.world.domain.model_dump(mode="json", exclude_none=True)
            if args.task:
                with bundle.open_session(args.task) as session:
                    schema["row_counts"] = {
                        name: len(records)
                        for name, records in session.state()["domain"].items()
                    }
            return schema
    with bundle.open_session(args.task) as session:
        state = session.state()
    if args.command == "rows":
        if args.table not in state["domain"]:
            raise ValueError(f"Unknown table: {args.table}")
        return state["domain"][args.table][: args.limit]
    if args.app not in state["provider"]:
        raise ValueError(f"Unknown application: {args.app}")
    data = state["provider"][args.app]
    if args.collection is None:
        if args.limit is not None:
            raise ValueError("--limit requires --collection")
        return data
    if args.collection not in data:
        raise ValueError(f"Unknown collection in {args.app}: {args.collection}")
    records = data[args.collection]
    if args.limit is None:
        return records
    if not isinstance(records, list):
        raise ValueError("--limit requires a collection of records")
    return records[: args.limit]


def _run_company(
    root: Path,
    company: Company,
    args: argparse.Namespace,
    *,
    task_ids: list[str] | None = None,
) -> object:
    path = company.bundle(root)
    if args.command == "serve":
        from ..runtime.server import serve_scenario

        asyncio.run(
            serve_scenario(path, args.task, expected_revision=company.bundle_revision)
        )
        return None
    task_id = args.id if args.command == "task" else getattr(args, "task", None)
    bundle = load_bundle(
        path, scenario_id=task_id, expected_revision=company.bundle_revision
    )
    if args.command not in {"controls", "evaluate"}:
        return _inspect(bundle, args)
    output = (args.output or root / "results").resolve()
    if output.is_relative_to((root / "companies").resolve()):
        raise ValueError("Choose a results directory outside the company data")
    if not task_ids:
        raise ValueError(f"No tasks selected for {company.id}")
    if args.command == "controls":
        controls = {}
        for key in task_ids:
            report = bundle.replay(key)
            controls[key] = [r.model_dump(mode="json") for r in report.replays]
        output.mkdir(parents=True, exist_ok=True)
        directory = Path(mkdtemp(prefix="controls-", dir=output))
        result = {
            "company": company.id,
            "bundle_revision": company.bundle_revision,
            "directory": str(directory),
            "controls": controls,
        }
        write_json(directory / "controls.json", result)
        return result

    if args.api_key:
        os.environ["EVAL_API_KEY"] = args.api_key
    config = EvaluationConfig(
        bundle=path,
        backend=args.backend,
        scenario_ids=task_ids,
        model=args.model,
        base_url=args.endpoint,
        output_dir=output,
        max_turns=args.max_turns,
        timeout_seconds=args.timeout_seconds,
    )
    if judge := config.native_judge(bundle):
        config.judge = ModelSettings(
            model=args.judge_model or judge.model,
            base_url=args.judge_endpoint or judge.base_url,
            api_key_env="JUDGE_API_KEY"
            if args.judge_endpoint or "JUDGE_API_KEY" in os.environ
            else judge.api_key_env,
            temperature=judge.temperature,
        )
    if args.backend == "halo":
        from ..evaluation.halo_native import evaluate

        return evaluate(config, root / "halo", company=company.id)
    from ..evaluation.run import evaluate

    return evaluate(config, company=company.id, progress=sys.stderr)


def _resolve_tasks(
    root: Path, companies: list[Company], requested: list[str] | None
) -> dict[str, list[str]]:
    if requested and len(set(requested)) != len(requested):
        raise ValueError("Select each task only once")
    selections = {}
    owners: dict[str, list[str]] = {}
    for company in companies:
        manifest = BundleManifest.model_validate_json(
            (company.bundle(root) / "manifest.json").read_bytes()
        )
        if manifest.bundle_revision != company.bundle_revision:
            raise ValueError(f"Unexpected bundle revision for {company.id}")
        ids = manifest.scenario_ids
        if requested:
            available = set(ids)
            ids = [key for key in requested if key in available]
            for key in ids:
                owners.setdefault(key, []).append(company.id)
        if ids:
            selections[company.id] = ids
    if missing := set(requested or []) - owners.keys():
        raise ValueError(f"Unknown tasks in this collection: {sorted(missing)}")
    for key, matches in owners.items():
        if len(matches) > 1:
            raise ValueError(
                f"Ambiguous task {key!r} in {', '.join(matches)}. "
                "Select --company ID before the command."
            )
    return selections


def _collection(
    root: Path, companies: list[Company], args: argparse.Namespace
) -> object:
    selections = _resolve_tasks(root, companies, args.scenario_ids)
    for company, ids in selections.items():
        print(
            f"{company} (tasks={len(ids)}): {', '.join(ids)}",
            file=sys.stderr,
            flush=True,
        )
    runs = {
        c.id: _run_company(root, c, args, task_ids=selections[c.id])
        for c in companies
        if c.id in selections
    }
    return runs[companies[0].id] if len(companies) == 1 else runs


def main(root: Path, company_id: str | None = None) -> None:
    root = root.resolve()
    catalog = Catalog.load(root)
    parser = _parser(catalog, company_id)
    args = parser.parse_args()
    selected = company_id or getattr(args, "company", None)
    try:
        if args.command == "setup":
            if "halo" in catalog.backends:
                subprocess.run(
                    [
                        "uv",
                        "sync",
                        "--project",
                        str(root / "halo"),
                        "--locked",
                        "--python",
                        "3.12",
                        "--no-python-downloads",
                    ],
                    check=True,
                )
            print("Ready: " + ", ".join(catalog.backends))
            return
        if args.command == "dashboard":
            import uvicorn
            from ..dashboard.app import create_app

            class DashboardServer(uvicorn.Server):
                async def startup(self, sockets=None):
                    await super().startup(sockets)
                    if self.started and not args.no_browser:
                        await asyncio.to_thread(
                            webbrowser.open, f"http://127.0.0.1:{args.port}/evaluations"
                        )

            server = DashboardServer(
                uvicorn.Config(
                    create_app(root, published=True, reviewer=True),
                    host="127.0.0.1",
                    port=args.port,
                )
            )
            server.run()
            return
        companies = [catalog.select(selected)] if selected else catalog.companies
        if args.command == "companies":
            result = [c.model_dump(mode="json") for c in companies]
        elif args.command in {"evaluate", "controls"}:
            result = _collection(root, companies, args)
        elif len(companies) == 1:
            result = _run_company(root, companies[0], args)
        elif args.command == "tasks":
            result = {c.id: _run_company(root, c, args) for c in companies}
        else:
            raise ValueError(
                "Select a company with --company ID before the command, or run its eval.py"
            )
        if result is not None:
            print(json.dumps(result, indent=2, ensure_ascii=False))
    except (ValueError, ProviderUnavailable, OSError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f"{parser.prog}: runner exited with status {exc.returncode}\n")
    except KeyboardInterrupt:
        sys.exit(130)
