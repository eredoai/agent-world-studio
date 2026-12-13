"""Resume a logical evaluation in a fresh directory without mutating its prior evidence."""

from pathlib import Path

from ..artifacts import write_json
from .evidence import read_private_grade
from .recording import RunRecorder
from .results import AttemptGrade, AttemptStart


def resume_attempts(target: RunRecorder, source: Path) -> list[str]:
    previous = RunRecorder.open(source)
    old, current = previous.config, target.config
    if (previous.directory / "results.json").exists():
        raise ValueError("Cannot resume a completed evaluation")
    if old.run_id is None or old.environment is None or current.environment is None:
        raise ValueError("Resuming requires recorded runtime and runner identities")
    # Halo reports its environment at startup. Pin the previous one so the
    # controller can reject a changed runner before dispatching any work.
    if current.backend == old.backend == "halo":
        current.environment.runner = old.environment.runner
    paths = {"output_dir", "bundle", "started_at", "run_id", "resumed_from"}
    if old.model_dump(exclude=paths) != current.model_dump(exclude=paths):
        raise ValueError("Cannot resume with different evaluation inputs or settings")

    current.run_id = old.run_id
    current.resumed_from = previous.directory
    write_json(
        target.directory / "config.json", current.model_dump(mode="json", by_alias=True)
    )
    pending = []
    for key in current.scenario_ids:
        progress = previous.directory / "progress"
        path = progress / f"{key}.grade.json"
        if not path.is_file() or (progress / f"{key}.failure.json").exists():
            pending.append(key)
            continue
        if path.resolve() != path:
            raise ValueError("Checkpoints must be local files")
        grade = AttemptGrade.model_validate_json(path.read_bytes())
        grade.episode.check_identity(current, key)
        record = read_private_grade(previous.directory, old, grade.episode)
        if record is None or current.environment.runner is None:
            raise ValueError(f"Incomplete private evidence for {key}")
        start = AttemptStart.model_validate_json(
            (progress / f"{key}.start.json").read_bytes()
        )
        record.check_identity(current, start, grade.episode)
        write_json(target.directory / "progress" / f"{key}.start.json", start)
        write_json(target.directory / "private" / f"{key}.json", record)
        if current.backend == "halo":
            from .halo_native import HaloToolNames

            mapping = previous.directory / "private" / "halo_tools" / f"{key}.json"
            if mapping.resolve() != mapping or not mapping.is_file():
                raise ValueError(f"Missing Halo tool mapping for {key}")
            names = HaloToolNames.model_validate_json(mapping.read_bytes())
            if (
                names.run_id,
                names.attempt_id,
                names.company,
                names.scenario_id,
                names.bundle_revision,
                names.runtime_revision,
            ) != (
                record.run_id,
                record.attempt_id,
                record.company,
                key,
                record.bundle_revision,
                record.runtime_revision,
            ):
                raise ValueError(f"Incorrect Halo tool mapping identity for {key}")
            folder = target.directory / "private" / "halo_tools"
            folder.mkdir(exist_ok=True)
            write_json(folder / mapping.name, names)
        write_json(target.directory / "progress" / path.name, grade)
    return pending
