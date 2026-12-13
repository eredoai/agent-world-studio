"""Identify the standalone runner from inside its Python environment."""

import json
import platform
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

from halo.environments.rollout_config import RolloutConfig


def runner_metadata(rollout: RolloutConfig) -> dict:
    package = Path(__file__).resolve().parent
    lock = package.parent / "uv.lock"
    files = {
        path.relative_to(package).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in package.rglob("*.py")
    }
    revision = json.dumps(files, sort_keys=True, separators=(",", ":"))
    return {
        "python_version": platform.python_version(),
        "package_versions": {
            name: version(name) for name in ("agent-world-studio-halo", "halo")
        },
        "adapter_revision": sha256(revision.encode()).hexdigest(),
        "lockfile_sha256": sha256(lock.read_bytes()).hexdigest()
        if lock.is_file()
        else None,
        "sampling": {
            "temperature": rollout.temperature,
            "top_p": rollout.top_p,
            "max_tokens": rollout.max_tokens,
        },
    }
