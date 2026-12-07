import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_world_studio.models import (
    CompanySpec,
    ContractModel,
    DomainModel,
    ResolvedProviderConfig,
    ServicesSpec,
    ToolCatalog,
    ValidationReport,
    WorldManifest,
)
from agent_world_studio.runtime.domain_tools import load_domain_tool_definitions
from agent_world_studio.runtime.world import load_world


def test_world_fixture_matches_artifact_contracts(atlas_world_dir: Path) -> None:
    json_artifacts: dict[str, type[ContractModel]] = {
        "company.json": CompanySpec,
        "domain_model.json": DomainModel,
        "services.json": ServicesSpec,
        "provider_config.json": ResolvedProviderConfig,
        "tools.json": ToolCatalog,
        "validation_report.json": ValidationReport,
    }
    for filename, model in json_artifacts.items():
        model.model_validate_json((atlas_world_dir / filename).read_bytes())

    tools = load_domain_tool_definitions(atlas_world_dir / "domain_tools.jsonl")
    assert [tool.id for tool in tools] == ["orders.get", "orders.update_note"]

    manifest = WorldManifest.model_validate_json(
        (atlas_world_dir / "manifest.json").read_bytes()
    )
    assert manifest.artifact_hashes == {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in atlas_world_dir.iterdir()
        if path.name != "manifest.json"
    }


def test_manifest_rejects_future_version(atlas_world_dir: Path) -> None:
    manifest = json.loads((atlas_world_dir / "manifest.json").read_bytes())
    manifest["format_version"] = 3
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
