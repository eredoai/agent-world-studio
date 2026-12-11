"""Verify root and company launchers on a multi-company, deterministic publication."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration/prime"))
from scripted_model import scripted_model

from agent_world_studio.publication.catalog import Catalog
from agent_world_studio.runtime.bundle import load_bundle


async def check(root: Path) -> None:
    companies = Catalog.load(root).companies
    assert len(companies) >= 2
    expected = {}
    actions = {}
    answers = {}
    for company in companies:
        bundle = load_bundle(
            company.bundle(root), expected_revision=company.bundle_revision
        )
        expected[company.id] = {}
        for key in bundle.manifest.scenario_ids:
            case = bundle.scenario(key)
            prompt = case.task.instruction
            assert prompt not in actions, (
                "Scripted endpoint requires distinguishable public prompts"
            )
            actions[prompt] = case.reference_solution.actions
            answers[prompt] = case.reference_solution.final_answer or "Done"
            reference = next(
                replay
                for replay in case.validation_report.replays
                if replay.case == "reference"
            )
            expected[company.id][key] = {a.id: a.passed for a in reference.assertions}

    runner = web.AppRunner(scripted_model(actions, answers))
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}/v1"

        async def launch(script: Path) -> dict:
            process = await asyncio.create_subprocess_exec(
                "uv",
                "run",
                "--locked",
                "--offline",
                "python",
                str(script),
                "evaluate",
                "--backend",
                "inspect-ai",
                "--model",
                "scripted",
                "--endpoint",
                endpoint,
                stdout=asyncio.subprocess.PIPE,
                cwd=root,
            )
            stdout, _ = await process.communicate()
            assert process.returncode == 0
            return json.loads(stdout)

        scoped = companies[-1]
        one = await launch(Path("companies") / scoped.id / "eval.py")
        all_companies = await launch(Path("eval.py"))
        assert set(all_companies) == set(expected)
        for company, run in [
            (scoped, one),
            *((c, all_companies[c.id]) for c in companies),
        ]:
            directory = Path(run["directory"])
            assert directory.parent == root / "results"
            assert (
                json.loads((directory / "config.json").read_bytes())["company"]
                == company.id
            )
            assert json.loads((directory / "results.json").read_bytes()) == run
            assert run["bundle_revision"] == company.bundle_revision
            assert {
                e["scenario_id"]: e["assertions"] for e in run["episodes"]
            } == expected[company.id]
            assert all(e["score"] == 1 for e in run["episodes"])
        print(
            f"Company launcher scored {len(one['episodes'])} reference attempts for {scoped.id}."
        )
        print(
            f"Collection launcher scored {sum(len(r['episodes']) for r in all_companies.values())} reference attempts across {len(companies)} companies."
        )
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repo", type=Path)
    asyncio.run(check(cli.parse_args().repo.resolve()))
