"""Replay a staged collection using its own locked Studio installation."""

import platform
import sqlite3
from pathlib import Path

from ..artifacts import hash_file, runtime_revision, write_json
from ..runtime.bundle import load_bundle
from ..scenarios import BundleValidationReport, ScenarioValidationReport
from ..task_plans import TaskPlanReport
from ..verification.profile import workflow_profile
from .catalog import Catalog


def _outcomes(report: ScenarioValidationReport) -> list[dict]:
    # New provider IDs vary between sessions. Compare the decisions they support.
    return [
        {
            "case": replay.case,
            "score": replay.score,
            "assertions": [{"id": a.id, "passed": a.passed} for a in replay.assertions],
        }
        for replay in report.replays
    ]


def release_coverage(plans: TaskPlanReport, scenarios: BundleValidationReport) -> dict:
    """Keep plan slots separate from generated variants and offline rejections."""
    return {
        "plans": {
            "proposed": plans.attempted,
            "accepted": plans.accepted,
            "rejected": plans.rejected,
            "behavior_quotas": plans.coverage.get("behavior_quotas"),
            "accepted_by_behavior": plans.coverage.get("behaviors", {}),
            "unsupported_behaviors": plans.unsupported_behaviors,
            "near_duplicates": plans.near_duplicates,
            "rejections": [item.model_dump(mode="json") for item in plans.rejections],
        },
        "scenarios": {
            "attempted": scenarios.attempted,
            "accepted": scenarios.accepted,
            "rejected": scenarios.rejected,
            "published": scenarios.published_count,
            "published_by_behavior": scenarios.published_by_behavior,
            "rejections": scenarios.rejections,
            "revalidation": scenarios.revalidation.model_dump(mode="json")
            if scenarios.revalidation
            else None,
        },
    }


def replay_collection(root: Path) -> None:
    if not Path(__file__).resolve().is_relative_to(root / "runtime"):
        raise ValueError("Replay requires the collection's own Studio runtime")
    companies = {}
    for company in Catalog.load(root).companies:
        bundle = load_bundle(
            company.bundle(root), expected_revision=company.bundle_revision
        )
        manifest = bundle.manifest
        plans = TaskPlanReport.model_validate_json(
            (company.bundle(root) / "task_plans/validation_report.json").read_bytes()
        )
        scenarios = {}
        for key in manifest.scenario_ids:
            item = bundle.scenario(key)
            replay = bundle.replay(key)
            controls = _outcomes(replay)
            if controls != _outcomes(item.validation_report):
                raise ValueError(
                    f"Replay outcomes changed for {company.id}/{key}. "
                    "Revalidate the bundle with the current runtime before publication."
                )
            scenarios[key] = {
                "controls": controls,
                "evidence": replay.evidence,
                "workflow": workflow_profile(item, bundle.world),
            }
        companies[company.id] = {
            "bundle_revision": manifest.bundle_revision,
            "runtime_version": manifest.runtime_version,
            "provider_versions": manifest.provider_versions,
            "coverage": release_coverage(plans, bundle.report),
            "scenarios": scenarios,
        }
    write_json(
        root / "replay_report.json",
        {
            "format_version": 1,
            "runtime_revision": runtime_revision(),
            "lockfile_sha256": hash_file(root / "uv.lock"),
            "python_version": platform.python_version(),
            "sqlite_version": sqlite3.sqlite_version,
            "companies": companies,
        },
    )


if __name__ == "__main__":
    replay_collection(Path.cwd())
