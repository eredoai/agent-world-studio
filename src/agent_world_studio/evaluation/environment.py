"""Trusted run identity for Studio and the selected native runner."""

import platform
import sqlite3
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path

from ..artifacts import artifact_revision, hash_file
from ..bundle_manifest import BundleManifest
from ..models import ContractModel, NonBlankText, Sha256Digest
from .config import Backend


class Sampling(ContractModel):
    """Only explicit numeric options. Runner-specific payloads can contain secrets."""

    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    seed: int | None = None


class RunnerMetadata(ContractModel):
    python_version: NonBlankText
    package_versions: dict[str, NonBlankText | None]
    adapter_revision: Sha256Digest | None
    lockfile_sha256: Sha256Digest | None
    sampling: Sampling


def _studio_lock() -> str | None:
    # Only associate a lock from the running source tree or published workspace.
    package = Path(__file__).resolve().parents[1]
    if package.parent.name != "src":
        return None
    root = package.parent.parent
    if root.name == "runtime" and (root.parent / "catalog.json").is_file():
        root = root.parent
    lock = root / "uv.lock"
    return hash_file(lock) if lock.is_file() else None


def _runner(
    backend: Backend, lock: str | None, sampling: Sampling
) -> RunnerMetadata | None:
    if backend == "halo":
        # Halo runs separately on Python 3.12 and reports its own installation.
        return None
    if backend == "inspect-ai":
        packages = ["inspect-ai"]
        revision = hash_file(Path(__file__).with_name("inspect_backend.py"))
    else:
        packages = ["agent-world-studio-taskset", "verifiers"]
        spec = find_spec("agent_world_studio_taskset")
        revision = None
        if spec and spec.origin:
            root = Path(spec.origin).parent
            revision = artifact_revision(
                {
                    p.relative_to(root).as_posix(): hash_file(p)
                    for p in root.rglob("*.py")
                }
            )
    versions = {}
    for name in packages:
        try:
            versions[name] = version(name)
        except PackageNotFoundError:
            # A failed launch can still produce a run with progress diagnostics.
            versions[name] = None
    return RunnerMetadata(
        python_version=platform.python_version(),
        package_versions=versions,
        adapter_revision=revision,
        lockfile_sha256=lock,
        sampling=sampling,
    )


class RunEnvironment(ContractModel):
    runtime_version: NonBlankText
    provider_versions: dict[str, str]
    python_version: NonBlankText
    sqlite_version: NonBlankText
    lockfile_sha256: Sha256Digest | None
    runner: RunnerMetadata | None

    @classmethod
    def capture(
        cls, manifest: BundleManifest, backend: Backend, sampling: Sampling
    ) -> "RunEnvironment":
        lock = _studio_lock()
        return cls(
            runtime_version=manifest.runtime_version,
            provider_versions=manifest.provider_versions,
            python_version=platform.python_version(),
            sqlite_version=sqlite3.sqlite_version,
            lockfile_sha256=lock,
            runner=_runner(backend, lock, sampling),
        )
