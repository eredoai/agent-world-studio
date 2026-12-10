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
BRIEF = {
    "name": "Atlas",
    "description": "Freight forwarding.",
    "applications": {"provider": "env0"},
}
APPLICATIONS_TOML = b"""\
generation = {}
[business]
name = "Atlas"
description = "Freight forwarding."
[business.applications]
"""


def test_logistics_brief_round_trips_with_its_app_requirements() -> None:
    workflow = parse_workflow_config((CONFIGS / "examples/example.toml").read_bytes())
    world = workflow.world_config()
    restored = BusinessSpec.model_validate_json(world.business.model_dump_json())
    assert restored == world.business
    assert restored.applications.provider == "automationbench"
    assert restored.applications.categories["email"].app == "gmail"
    assert restored.applications.categories["email"].required
    assert not restored.applications.categories["crm"].required


def test_business_requires_only_name_description_and_provider() -> None:
    business = BusinessSpec.model_validate(BRIEF)
    assert business.name == "Atlas"
    assert business.applications.provider == "env0"
    assert business.applications.categories == {}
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


@pytest.mark.parametrize("provider", [b"", b'provider = ["env0", "automationbench"]'])
def test_workflow_requires_one_provider(provider: bytes) -> None:
    with pytest.raises(ValidationError, match=r"business\.applications\.provider"):
        parse_world_config(APPLICATIONS_TOML + provider)


def test_workflow_rejects_unknown_top_level_settings() -> None:
    with pytest.raises(ValueError, match="Unknown workflow config fields: evalution"):
        parse_workflow_config(b"[evalution]\n")


@pytest.mark.parametrize(
    ("entry", "field"),
    [
        ("max_concurency = 3", "max_concurency"),
        ("timeout_seconds = 0", "timeout_seconds"),
        ("max_turns = true", "max_turns"),
        ('backend = "unknown"', "backend"),
        ('base_url = "wrong"', "base_url"),
        ('scenario_ids = ["one", "one"]', "scenario_ids"),
    ],
)
def test_generation_rejects_invalid_evaluation_settings(entry, field):
    source = APPLICATIONS_TOML + b'provider = "env0"\n[evaluation]\n' + entry.encode()
    with pytest.raises(ValidationError, match=rf"evaluation\.{field}"):
        parse_world_config(source)


def test_partial_evaluation_table_accepts_overrides_and_requires_resolved_fields(
    tmp_path,
):
    path = tmp_path / "workflow.toml"
    path.write_text(
        '[evaluation]\nbase_url = "https://models.example.test/v1"\nmax_turns = 9\n'
    )
    overrides = {"bundle": tmp_path / "published", "backend": "halo", "model": "pilot"}
    config = EvaluationConfig.load(path, overrides)
    assert (config.backend, config.model, config.max_turns) == ("halo", "pilot", 9)
    with pytest.raises(ValidationError, match="model"):
        EvaluationConfig.load(path, {"bundle": overrides["bundle"], "backend": "halo"})


def test_workflow_rejects_separate_provider_table() -> None:
    with pytest.raises(ValueError, match="Unknown workflow config fields: providers"):
        parse_world_config(
            b'business = {name = "Atlas", description = "Freight forwarder."}\n'
            b"generation = {}\n[providers.automationbench]\nconfig = {}\n"
        )


@pytest.mark.parametrize(
    "entry",
    [b'"gmail"', b'{app = " "}', b'{required = "false"}', b'{apps = "gmail"}'],
)
def test_workflow_rejects_invalid_category_entry(entry: bytes) -> None:
    with pytest.raises(ValidationError, match=r"business\.applications\.email"):
        parse_world_config(APPLICATIONS_TOML + b'provider = "env0"\nemail = ' + entry)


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
