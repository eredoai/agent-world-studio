"""Describe solver success on preselected held-out cases without changing labels."""

import argparse
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import Field

from agent_world_studio.artifacts import digest_json
from agent_world_studio.config import PositiveCount
from agent_world_studio.evaluation.evidence import PrivateGrade
from agent_world_studio.evaluation.results import AttemptFailure, SavedConfig
from agent_world_studio.models import ContractModel, Sha256Digest, Slug
from agent_world_studio.runtime.world import WorldDefinition
from agent_world_studio.scenarios import ScenarioArtifacts
from agent_world_studio.verification.profile import workflow_profile
from agent_world_studio.verification.review_metrics import AttemptReviews


class Holdout(ContractModel):
    company: Slug
    bundle_revision: Sha256Digest
    scenario_ids: list[Slug] = Field(min_length=1)
    minimum_cases: PositiveCount


def _features(item: ScenarioArtifacts, world: WorldDefinition) -> dict:
    profile = workflow_profile(item, world)
    rows = profile["domain_rows"]
    bound = {(row["entity"], row["id"]) for row in item.references["records"].values()}
    conditions = profile["condition_fields"]
    arithmetic = profile["calculations"]
    return {
        "target": profile["difficulty_target"],
        "behavior": item.plan.behavior_id or f"family/{item.scenario.family_id}",
        "operations": len(profile["steps"]),
        "explicit_dependencies": sum(
            bool(step["depends_on"]) for step in profile["steps"]
        ),
        "systems": len(profile["systems"]),
        "domain_rows": sum(rows.values()),
        "unbound_domain_rows": sum(
            (name, row["id"]) not in bound
            for name in rows
            for row in item.domain_rows.get(name, [])
        ),
        "seeded_messages": sum(profile["messages"].values()),
        "conditions": len(conditions) if conditions is not None else None,
        "calculations": len(arithmetic) if arithmetic is not None else None,
    }


def _settings(config: SavedConfig) -> str:
    # Retain the endpoint, judge, sampling, limits, runtime and adapter identity
    # in the comparison key without printing endpoints or local paths.
    settings = config.model_dump(
        mode="json",
        exclude={
            "model",
            "run_id",
            "started_at",
            "resumed_from",
            "output_dir",
            "bundle",
            "scenario_ids",
            "assertion_ids",
            "api_key_env",
        },
    )
    return digest_json(settings)


def _rates(counts: Counter, runs: int, minimum: int, missing_identity: bool) -> dict:
    expected = counts["cases"] * runs
    issues = []
    if missing_identity:
        issues.append("incomplete_runner_identity")
    if counts["graded"] < expected:
        issues.append("incomplete_attempts")
    if counts["graded_cases"] < minimum:
        issues.append("insufficient_cases")
    return {
        "cases": counts["cases"],
        "graded_cases": counts["graded_cases"],
        "expected_attempts": expected,
        "graded": counts["graded"],
        "passed": counts["passed"],
        "self_judged": counts["self_judged"],
        "operational_error": counts["operational_error"],
        "missing_evidence": counts["missing_evidence"],
        "ungraded": counts["ungraded"],
        "issues": issues,
        "success_rate": None if issues else counts["passed"] / counts["graded"],
    }


@dataclass
class Group:
    config: SavedConfig
    runs: dict[str, str] = field(default_factory=dict)
    outcomes: dict[str, Counter] = field(default_factory=dict)

    def summary(self, features: dict[str, dict], minimum: int) -> dict:
        config = self.config
        runner = config.environment.runner
        missing_identity = (
            runner is None
            or not runner.adapter_revision
            or not runner.lockfile_sha256
            or not config.environment.lockfile_sha256
            or not runner.package_versions
            or not all(runner.package_versions.values())
        )
        counts = {}
        for key, values in features.items():
            outcomes = self.outcomes[key]
            for feature, value in values.items():
                bucket = counts.setdefault(feature, {}).setdefault(
                    "unknown" if value is None else str(value), Counter()
                )
                bucket["cases"] += 1
                bucket["graded_cases"] += int(outcomes["graded"] > 0)
                bucket.update(outcomes)

        groups = {
            feature: {
                value: _rates(bucket, len(self.runs), minimum, missing_identity)
                for value, bucket in values.items()
            }
            for feature, values in counts.items()
        }
        return {
            "solver": config.model,
            "backend": config.backend,
            "harness": config.harness,
            "judge": config.judge.model if config.judge else None,
            "runtime_revision": config.runtime_revision,
            "comparison_settings_sha256": _settings(config),
            "runs": self.runs,
            "targets_with_rates": sorted(
                target
                for target, row in groups["target"].items()
                if row["success_rate"] is not None
            ),
            "by_feature": groups,
        }


def calibration_report(bundle: Path, holdout: Holdout, runs: list[Path]) -> dict:
    selected = set(holdout.scenario_ids)
    if not runs or len(selected) != len(holdout.scenario_ids):
        raise ValueError("Supply at least one run and unique held-out scenario IDs")
    groups = {}
    features = {}
    seen_runs, seen_attempts = set(), set()
    for path in runs:
        reviews = AttemptReviews(path, bundle_path=bundle)
        config = reviews.run.config
        manifest = reviews.bundle.manifest
        if (
            config.company != holdout.company
            or config.bundle_revision != holdout.bundle_revision
            or not selected.issubset(config.scenario_ids)
        ):
            raise ValueError("The run does not cover the declared holdout")
        if (
            config.environment is None
            or config.environment.runtime_version != manifest.runtime_version
            or config.environment.provider_versions != manifest.provider_versions
        ):
            raise ValueError("Run environment does not match the held-out bundle")
        if config.run_id in seen_runs:
            raise ValueError("Supply only one directory per logical run")
        seen_runs.add(config.run_id)
        group = groups.setdefault((config.model, _settings(config)), Group(config))
        if (path / "failure.json").is_file():
            status = "failed"
        elif (path / "results.json").is_file():
            status = "completed"
        else:
            status = "unfinished"
        group.runs[str(config.run_id)] = status
        for key, record in reviews.records():
            if key not in selected:
                continue
            if key not in features:
                features[key] = _features(
                    reviews.bundle.scenario(key), reviews.bundle.world
                )
            counts = group.outcomes.setdefault(key, Counter())
            if isinstance(record, PrivateGrade):
                if record.attempt_id in seen_attempts:
                    raise ValueError("Duplicate attempt in the held-out results")
                seen_attempts.add(record.attempt_id)
                counts["graded"] += 1
                counts["passed"] += record.result.score
                counts["self_judged"] += int(
                    record.judge is not None and record.judge.self_judged
                )
            elif isinstance(record, AttemptFailure):
                counts["operational_error"] += 1
            else:
                counts[record] += 1
    return {
        "company": holdout.company,
        "bundle_revision": holdout.bundle_revision,
        "holdout_sha256": digest_json(holdout.model_dump(mode="json")),
        "cases": len(selected),
        "minimum_cases": holdout.minimum_cases,
        "groups": [
            group.summary(features, holdout.minimum_cases) for group in groups.values()
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--holdout", type=Path, required=True)
    parser.add_argument("runs", nargs="+", type=Path)
    args = parser.parse_args()
    held_out = Holdout.model_validate_json(args.holdout.read_bytes())
    print(
        json.dumps(
            calibration_report(args.bundle, held_out, args.runs),
            indent=2,
            sort_keys=True,
        )
    )
