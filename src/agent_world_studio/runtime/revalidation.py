"""Replay an existing bundle with additional author-specified chronology rules."""

from pathlib import Path
from shutil import copyfile

from ..artifacts import write_json
from ..chronology import ChronologyViolation, native_clock, validate_rules
from ..config import parse_world_config
from ..scenarios import InfeasibleScenario
from ..verification.replay import validate_replays
from .bundle import begin_bundle, load_bundle, publish_bundle, write_scenario
from .seeds import scenario_time


def revalidate_scenarios(
    *, bundle_path: str | Path, config: str | Path, output_dir: str | Path
) -> Path:
    source = Path(bundle_path).resolve()
    output = Path(output_dir).resolve()
    if output.is_relative_to(source):
        raise ValueError("Output must be outside its input artifacts")
    bundle = load_bundle(source)
    settings = parse_world_config(Path(config).read_bytes())
    validate_rules(settings.scenarios.chronology, bundle.world.domain)
    report = bundle.report
    rules = {rule.id: rule for rule in report.chronology}
    for rule in settings.scenarios.chronology:
        existing = rules.get(rule.id)
        if (
            existing is not None
            and existing.model_dump_json() != rule.model_dump_json()
        ):
            raise ValueError(f"Existing chronology rule {rule.id!r} cannot be replaced")
        rules[rule.id] = rule
    report.chronology = list(rules.values())
    report.source_bundle_revision = bundle.manifest.bundle_revision
    report.status = "unverified"
    report.accepted = 0
    report.families = []
    root = begin_bundle(
        world_path=source / "world", plans_path=source / "task_plans", output_dir=output
    )
    historical_days = (
        (bundle.world.company.scale.historical_days or 1)
        if bundle.world.company.scale
        else 1
    )
    try:
        if "background.json" in bundle.manifest.artifact_hashes:
            copyfile(source / "background.json", root / "background.json")
        write_json(root / "validation_report.json", report)
        for key in bundle.manifest.scenario_ids:
            item = bundle.scenario(key)
            item.scenario.chronology = report.chronology
            try:
                if rules and item.scenario.clock is None:
                    item.scenario.clock = native_clock(
                        item.verifier.provider, item.provider_seed
                    ) or scenario_time(
                        f"{report.seed}:{item.scenario.world_revision}:{key}",
                        historical_days,
                    )
                item.validation_report = validate_replays(bundle.world, item)
            except (ChronologyViolation, InfeasibleScenario) as error:
                report.rejections[key] = str(error)
                report.rejected += 1
            else:
                write_scenario(root, item)
                report.accepted += 1
                if item.scenario.family_id not in report.families:
                    report.families.append(item.scenario.family_id)
            write_json(root / "validation_report.json", report)
        if not report.accepted:
            raise InfeasibleScenario("No scenarios passed offline revalidation")
        if report.accepted < 10 or len(report.families) < 3:
            warning = "Stage 03 release evidence requires at least ten accepted scenarios across three families."
            if warning not in report.warnings:
                report.warnings.append(warning)
        report.status = "passed"
        return publish_bundle(root, report)
    except (Exception, KeyboardInterrupt) as error:
        report.status = "failed"
        report.errors.append(str(error) or type(error).__name__)
        write_json(root / "validation_report.json", report)
        raise
