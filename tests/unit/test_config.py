from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_world_studio.config import (
    BusinessSpec,
    parse_workflow_config,
    parse_world_config,
)
from agent_world_studio.evaluation.config import EvaluationConfig
from agent_world_studio.models import GenerationConfig

CONFIGS = Path(__file__).resolve().parents[2] / "configs"
BRIEF = {"name": "Atlas", "description": "Freight forwarding."}


def test_logistics_brief_round_trips_across_provider_configs() -> None:
    workflow = parse_workflow_config((CONFIGS / "examples/example.toml").read_bytes())
    world = workflow.world_config()
    workflow.world_settings["providers"] = {"env0": {}}
    workflow.world_settings["application_mapping"] = {
        "email": {"provider": "env0", "app": "gmail"},
        "team_messaging": {"provider": "env0", "app": "slack"},
    }
    env0 = workflow.world_config()
    restored = BusinessSpec.model_validate_json(world.business.model_dump_json())
    assert restored == world.business == env0.business
    assert set(world.providers) == {"automationbench"}
    assert set(env0.providers) == {"env0"}


def test_business_requires_only_name_and_description() -> None:
    business = BusinessSpec.model_validate(
        {"name": "Harbor Retail", "description": "Specialty retailer."}
    )
    assert business.name == "Harbor Retail"
    assert business.entities is None
    assert business.policies == []
    assert business.scale is None


def test_rejects_malformed_entity_entry() -> None:
    with pytest.raises(ValidationError, match=r"entities\.0"):
        BusinessSpec.model_validate(
            {**BRIEF, "entities": [{"orders": "Orders", "products": "Products"}]}
        )


def test_rejects_duplicate_entity_names() -> None:
    with pytest.raises(ValidationError, match="entity names must be unique"):
        BusinessSpec.model_validate(
            {**BRIEF, "entities": ["orders", {"orders": "All customer orders."}]}
        )


def test_policies_keep_exact_text_and_require_unique_ids() -> None:
    rule = {
        "id": "refund_approval",
        "text": "  Obtain manager approval.\nThen contact the customer.\n",
    }
    business = BusinessSpec.model_validate({**BRIEF, "policies": [rule]})
    assert business.policies[0].model_dump() == rule

    with pytest.raises(ValidationError, match="policy IDs must be unique"):
        BusinessSpec.model_validate({**BRIEF, "policies": [rule, rule]})


def test_rejects_mapping_to_undeclared_provider() -> None:
    with pytest.raises(ValidationError, match="unknown provider 'typo'"):
        parse_world_config(
            b'business = {name = "Atlas", description = "Freight forwarder."}\n'
            b"providers = {sandbox = {}}\n"
            b'application_mapping.email = {provider = "typo", app = "gmail"}\n'
            b'generation = {}\nrun.until = "services"\n'
        )


def test_workflow_rejects_unknown_top_level_settings() -> None:
    with pytest.raises(ValueError, match="Unknown workflow config fields: evalution"):
        parse_workflow_config(b"[evalution]\n")


def test_evaluation_rejects_secret_urls_without_echoing_credentials() -> None:
    for url in (
        "https://user:secret@example.test/v1",
        "https://example.test/?key=secret",
    ):
        with pytest.raises(ValidationError, match="base_url") as error:
            EvaluationConfig(
                backend="inspect-ai",
                bundle=Path("bundle"),
                model="model",
                base_url=url,
                output_dir=Path("runs"),
            )
        assert "secret" not in str(error.value)


def test_generation_defaults_and_complete_overrides() -> None:
    defaults = GenerationConfig()
    with pytest.raises(
        ValueError,
        match=r"Configure generation\.models\.services or generation\.models\.default",
    ):
        defaults.model_for("services")

    source = (CONFIGS / "examples/example.toml").read_bytes()
    company = b'\n[generation.models.company]\nmodel = "other-company-model"\n'
    config = parse_world_config(
        source + company + b'base_url = "https://models.example.test/v1"\n'
        b'api_key_env = "COMPANY_MODEL_API_KEY"\ntemperature = 0.4\n'
    ).generation
    assert config.model_for("company").api_key_env == "COMPANY_MODEL_API_KEY"
    assert config.model_for("services").api_key_env == "GENERATION_API_KEY"

    with pytest.raises(ValidationError, match=r"models\.company"):
        parse_world_config(source + company)
