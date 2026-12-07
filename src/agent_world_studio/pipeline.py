"""Orchestrate world generation through runtime catalog verification."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

import httpx

from .artifacts import write_text
from .config import WorldConfig, parse_world_config
from .generation.world.company import company_id, generate_company
from .generation.world.domain_model import generate_domain_model
from .generation.world.domain_tools import generate_domain_tools
from .generation.world.services import discover_services, generate_services
from .llm.client import GenerationError, OpenAICompatibleGenerator, StructuredGenerator
from .models import (
    WORLD_FORMAT_VERSION,
    CompanySpec,
    ContractModel,
    DomainModel,
    GenerationStage,
    ModelSettings,
    RunState,
    RunStatus,
    ToolCatalog,
    ValidationReport,
    ValidationStatus,
    WorldManifest,
)
from .runtime.domain_store import create_domain_store
from .runtime.domain_tools import DomainToolRegistry, load_domain_tool_definitions
from .runtime.session import WorldRuntime
from .runtime.world import world_revision


async def generate_world(
    *,
    config: str | Path,
    output_dir: str | Path | None = None,
    generator: StructuredGenerator | None = None,
) -> Path:
    """Generate a world through the checkpoint specified in its YAML file."""
    source = Path(config).read_bytes()
    world = parse_world_config(source)
    input_hashes = {"world.yaml": sha256(source).hexdigest()}
    destination = output_dir if output_dir is not None else world.run.output
    output = (
        Path(destination)
        if destination is not None
        else Path("outputs/worlds") / company_id(world.business.name)
    )
    output.mkdir(parents=True, exist_ok=False)
    run = _RunRecorder(
        output,
        "company_and_discovery"
        if world.run.until == "services"
        else "company_discovery_and_domain",
    )
    try:
        if generator is not None:
            await _generate(world, generator, output, input_hashes, run)
        else:
            async with httpx.AsyncClient() as http:
                await _generate(
                    world, OpenAICompatibleGenerator(http), output, input_hashes, run
                )
    except (Exception, asyncio.CancelledError) as error:
        messages = _failure_messages(error)
        run.fail(messages)
        _write_json(
            output / "validation_report.json",
            ValidationReport(status="failed", errors=messages),
        )
        if isinstance(error, ExceptionGroup):
            raise GenerationError(
                "World generation failed. " + " | ".join(messages)
            ) from error
        raise
    run.succeed()
    return output


async def _generate(
    world: WorldConfig,
    generator: StructuredGenerator,
    output: Path,
    input_hashes: dict[str, str],
    run: "_RunRecorder",
) -> None:
    business = world.business
    generation = world.generation
    until = world.run.until
    company_settings = generation.model_for("company")
    service_settings = generation.model_for("services")
    domain_settings = (
        generation.model_for("domain_model") if until != "services" else None
    )
    tool_settings = (
        generation.model_for("domain_tools")
        if until in ("domain-tools", "runtime")
        else None
    )

    async def build_company() -> tuple[CompanySpec, str]:
        company, prompt_revision = await generate_company(
            business=business, settings=company_settings, generator=generator
        )
        _write_json(output / "company.json", company)
        return company, prompt_revision

    async def build_domain(settings: ModelSettings) -> tuple[DomainModel, str]:
        with run.operation("domain_model"):
            domain, prompt_revision = await generate_domain_model(
                business=business, settings=settings, generator=generator
            )
            create_domain_store(domain).close()
            _write_json(output / "domain_model.json", domain)
            return domain, prompt_revision

    async def build_tools(
        domain_task: asyncio.Task[tuple[DomainModel, str]], settings: ModelSettings
    ) -> str:
        domain, _ = await domain_task
        with run.operation("domain_tools"):
            definitions, prompt_revision = await generate_domain_tools(
                domain=domain, settings=settings, generator=generator
            )
            DomainToolRegistry(domain, definitions)
            write_text(
                output / "domain_tools.jsonl",
                "".join(
                    definition.model_dump_json(exclude_defaults=True) + "\n"
                    for definition in definitions
                ),
            )
            return prompt_revision

    async with asyncio.TaskGroup() as tasks:
        company_task = tasks.create_task(build_company())
        discovery_task = tasks.create_task(
            asyncio.to_thread(discover_services, business, world)
        )
        domain_task = None
        tool_task = None
        if domain_settings is not None:
            domain_task = tasks.create_task(build_domain(domain_settings))
            if tool_settings is not None:
                tool_task = tasks.create_task(build_tools(domain_task, tool_settings))

        company, company_prompt = await company_task
        discovery = await discovery_task
        run.enter("services")
        planned = await generate_services(
            business=business,
            company=company,
            discovery=discovery,
            settings=service_settings,
            generator=generator,
        )
        _write_json(output / "services.json", planned.services)
        _write_json(output / "provider_config.json", planned.provider_config)
        if domain_task is not None and not domain_task.done():
            run.enter("domain_model")
            await domain_task
        if tool_task is not None and not tool_task.done():
            run.enter("domain_tools")

    artifact_names = [
        "company.json",
        "services.json",
        "provider_config.json",
        "validation_report.json",
    ]
    model_versions = {
        operation: settings.model
        for operation, settings in (
            ("company", company_settings),
            ("services", service_settings),
            ("domain_model", domain_settings),
            ("domain_tools", tool_settings),
        )
        if settings is not None
    }
    prompt_versions = {"company": company_prompt, "services": planned.prompt_revision}
    evidence = [
        "Validated the generated company and resolved services.",
        "Attached the selected apps' native seed schema.",
    ]
    if domain_task is not None:
        _, prompt_versions["domain_model"] = domain_task.result()
        artifact_names.append("domain_model.json")
        evidence.append("Created empty SQLite tables with foreign-key enforcement.")
    if tool_task is not None:
        prompt_versions["domain_tools"] = tool_task.result()
        artifact_names.append("domain_tools.jsonl")
        evidence.append(
            "Registered business tools and derived their argument and result schemas."
        )
    status: ValidationStatus = "unverified"
    if until == "runtime":
        run.enter("runtime")
        runtime = WorldRuntime(
            DomainModel.model_validate_json(
                (output / "domain_model.json").read_bytes()
            ),
            load_domain_tool_definitions(output / "domain_tools.jsonl"),
            planned.services,
            planned.provider_config,
        )
        catalog_path = output / "tools.json"
        _write_json(catalog_path, runtime.discover_catalog())
        saved_catalog = ToolCatalog.model_validate_json(catalog_path.read_bytes())
        with runtime.open_session(saved_catalog):
            evidence.append(
                "Verified the saved tool catalog against an initialized runtime."
            )
        artifact_names.append(catalog_path.name)
        status = "passed"

    run.enter("writing_artifacts")
    _write_json(
        output / "validation_report.json",
        ValidationReport(
            status=status,
            evidence=evidence,
            warnings=planned.warnings,
        ),
    )

    artifact_hashes = {
        name: sha256((output / name).read_bytes()).hexdigest()
        for name in artifact_names
    }
    installed_version = version("agent-world-studio")
    _write_json(
        output / "manifest.json",
        WorldManifest(
            kind="world",
            format_version=WORLD_FORMAT_VERSION,
            world_id=company.company_id,
            world_revision=world_revision(artifact_hashes),
            input_hashes=input_hashes,
            artifact_hashes=artifact_hashes,
            runtime_version=installed_version,
            provider_versions={
                planned.provider_config.provider: planned.provider_config.version
            },
            generator_version=installed_version,
            model_versions=model_versions,
            prompt_versions=prompt_versions,
            generation=generation,
            status=status,
        ),
    )


class _RunRecorder:
    """Writes run_status.json so the dashboard can follow a generation in progress."""

    def __init__(self, output: Path, stage: GenerationStage) -> None:
        self._output = output
        self._started_at = datetime.now(UTC)
        self._stage = stage
        self._failed_stage: GenerationStage | None = None
        self._write("running")

    @contextmanager
    def operation(self, stage: GenerationStage) -> Iterator[None]:
        try:
            yield
        except Exception:
            # Concurrent branches can fail while the main coroutine is planning services.
            if self._failed_stage is None:
                self._failed_stage = stage
            raise

    def enter(self, stage: GenerationStage) -> None:
        self._stage = stage
        self._write("running")

    def succeed(self) -> None:
        self._write("succeeded")

    def fail(self, errors: list[str]) -> None:
        if self._failed_stage is not None:
            self._stage = self._failed_stage
        self._write("failed", errors)

    def _write(self, state: RunState, errors: list[str] | None = None) -> None:
        _write_json(
            self._output / "run_status.json",
            RunStatus(
                state=state,
                stage=self._stage,
                started_at=self._started_at,
                updated_at=datetime.now(UTC),
                errors=errors or [],
            ),
        )


def _write_json(path: Path, model: ContractModel) -> None:
    write_text(path, model.model_dump_json(indent=2, exclude_none=True) + "\n")


def _failure_messages(error: BaseException) -> list[str]:
    if isinstance(error, asyncio.CancelledError):
        return ["World generation was cancelled"]
    if isinstance(error, ExceptionGroup):
        return [
            message
            for cause in error.exceptions
            for message in _failure_messages(cause)
        ]
    return [str(error) or type(error).__name__]
