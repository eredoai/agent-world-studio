import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_world_studio.models import (
    WORLD_FORMAT_VERSION,
    DomainModel,
    ResolvedProviderConfig,
    WorldManifest,
)
from agent_world_studio.runtime.world import load_world


def test_runtime_revision_tracks_installed_source_across_checkouts(tmp_path: Path):
    from agent_world_studio import artifacts

    source = Path(artifacts.__file__).parent
    copied = shutil.copytree(source, tmp_path / source.name)
    command = [
        sys.executable,
        "-c",
        "from agent_world_studio.artifacts import runtime_revision; print(runtime_revision())",
    ]

    def copied_revision() -> str:
        return subprocess.check_output(command, cwd=tmp_path, text=True).strip()

    original = artifacts.runtime_revision()
    assert copied_revision() == original
    with (copied / "verification/scoring.py").open("a") as stream:
        stream.write("\n# Local grader edit\n")
    assert copied_revision() != original


def test_saved_provider_metadata_only_accepts_empty_legacy_settings() -> None:
    metadata = {"provider": "automationbench", "version": "abc123"}
    saved = ResolvedProviderConfig.model_validate({**metadata, "config": {}})
    assert saved.model_dump() == metadata
    with pytest.raises(ValidationError, match="config"):
        ResolvedProviderConfig.model_validate({**metadata, "config": {"port": 8080}})


def test_manifest_rejects_future_version(atlas_world_dir: Path) -> None:
    manifest = json.loads((atlas_world_dir / "manifest.json").read_bytes())
    manifest["format_version"] = WORLD_FORMAT_VERSION + 1
    with pytest.raises(ValidationError, match="unsupported world format version"):
        WorldManifest.model_validate_json(json.dumps(manifest))


def test_loader_rejects_incompatible_runtime_before_opening_stores(
    atlas_world_dir: Path, tmp_path: Path
) -> None:
    manifest = json.loads((atlas_world_dir / "manifest.json").read_bytes())
    manifest["runtime_version"] = "99.0.0"
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="World requires runtime '99.0.0'"):
        load_world(tmp_path)


def test_manifest_rejects_path_outside_bundle(atlas_world_dir: Path) -> None:
    manifest = json.loads((atlas_world_dir / "manifest.json").read_bytes())
    manifest["artifact_hashes"]["../company.json"] = manifest["artifact_hashes"][
        "company.json"
    ]
    with pytest.raises(ValidationError, match="bundle-relative artifact path"):
        WorldManifest.model_validate_json(json.dumps(manifest))


def test_manifest_rejects_credentials_in_endpoint_url(atlas_world_dir: Path) -> None:
    manifest = json.loads((atlas_world_dir / "manifest.json").read_bytes())
    manifest["generation"]["models"]["default"] = {
        "model": "example",
        "base_url": "https://api.example.test/v1?api_key=literal-key",
        "api_key_env": "GENERATION_API_KEY",
        "temperature": 0.2,
    }
    with pytest.raises(ValidationError, match="base_url") as error:
        WorldManifest.model_validate_json(json.dumps(manifest))
    assert "literal-key" not in str(error.value)


def test_domain_rejects_unknown_entity_reference(atlas_world_dir: Path) -> None:
    domain = json.loads((atlas_world_dir / "domain_model.json").read_bytes())
    domain["entities"]["orders"]["fields"]["customer_id"]["target"] = "unknown"
    with pytest.raises(ValidationError, match="references unknown entity"):
        DomainModel.model_validate(domain)
