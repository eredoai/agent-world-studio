"""Behavior catalog and capabilities available for each kind of task."""

import re
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Self

from ...config import BehaviorSettings
from ...models import DomainToolSpec
from .capabilities import PlanningContracts, ToolCapabilities, readable_fields


@dataclass(frozen=True)
class Behavior:
    id: str
    kind: str
    guidance: str

    @property
    def description(self) -> str:
        return self.guidance.partition("\n")[0]


def catalog_entries(source: str) -> dict[str, str]:
    sections = re.split(r"^##[ \t]+(.+?)[ \t]*$", source, flags=re.MULTILINE)
    catalog = {}
    for name, body in zip(sections[1::2], sections[2::2], strict=True):
        if (
            not re.fullmatch(r"[a-z][a-z0-9_]*", name)
            or not body.strip()
            or name in catalog
        ):
            raise ValueError(
                f"Each behavior needs a unique identifier heading and guidance: {name!r}"
            )
        catalog[name] = body.strip()
    if not catalog:
        raise ValueError("A behavior catalog needs at least one level-two heading")
    return catalog


def enabled_behaviors(
    settings: dict[str, BehaviorSettings], extra_catalog: Path | None = None
) -> list[Behavior]:
    catalog = catalog_entries(
        files("agent_world_studio").joinpath("behaviors.md").read_text(encoding="utf-8")
    )
    if extra_catalog is not None:
        extra = catalog_entries(extra_catalog.read_text(encoding="utf-8"))
        catalog.update(extra)
    selected = []
    for name, spec in settings.items():
        if name not in catalog and not spec.guidance:
            raise ValueError(
                f"Unknown behavior {name!r}. Supply guidance or add its heading to the behavior catalog"
            )
        default_kind = (
            name if name in {"direct_lookup", "calculate", "search"} else "general"
        )
        if name in catalog and spec.kind and spec.kind not in {default_kind, "general"}:
            raise ValueError(f"Built-in behavior {name!r} cannot change its kind")
        kind = spec.kind or default_kind
        guidance = "\n\n".join(
            part
            for part in (spec.guidance, catalog.get(name) or catalog.get(kind))
            if part
        )
        selected.append(Behavior(name, kind, guidance))
    return selected


@dataclass
class Operations:
    readers: dict[str, list[str]]
    recipients: list[str]
    text: list[str]
    numbers: list[str]
    subjects: list[str]
    sends: dict[str, str]
    search_services: dict[str, list[str]]

    @classmethod
    def from_world(cls, world: PlanningContracts) -> Self:
        tools = ToolCapabilities(world.catalog.tools)
        readers = {}
        recipients, text, numbers, subjects = [], [], [], []
        for entity, spec in world.domain.entities.items():
            if (email := spec.fields.get("email")) and email.type == "string":
                subjects.append(entity)
            for name, field in spec.fields.items():
                key = f"{entity}.{name}"
                if not (reads := tools.read_field(entity, name)):
                    continue
                readers[key] = reads
                if field.type == "string" and "email" in name.split("_"):
                    recipients.append(key)
                if field.type in {"string", "enum"}:
                    text.append(key)
                elif field.type in {"integer", "number"}:
                    numbers.append(key)
        sends, search_services = {}, {}
        shared_seed = (world.services.provider_seed_schema or {}).get("properties", {})
        for service in world.services.services:
            if service.app != "gmail" or not (
                service.seed_schema
                or isinstance(shared_seed, dict)
                and "gmail" in shared_seed
            ):
                continue
            if send := tools.send_email(service.id):
                sends[service.id] = send[0]
            search = tools.search_email(service.id)
            read = tools.read_evidence(service.id)
            reply = tools.reply_email(service.id)
            if search and read and reply:
                search_services[service.id] = [search[0], read[0], reply[0]]
        return cls(readers, recipients, text, numbers, subjects, sends, search_services)

    def unsupported(self, kind: str) -> str | None:
        if kind == "search":
            if not self.subjects or not self.search_services:
                return "Needs a subject with an email field and seedable Gmail with search, read and reply tools"
        elif kind in {"calculate", "direct_lookup"}:
            if not self.sends or not self.recipients:
                return "Needs a readable email address field and a seedable Gmail send tool"
            if kind == "direct_lookup" and not any(
                fact != recipient
                for fact in self.text + self.numbers
                for recipient in self.recipients
            ):
                return "Needs a readable text, enum or numeric fact distinct from its recipient address"
            if kind == "calculate" and len(self.numbers) < 2:
                return "Needs two distinct readable numeric fields"
        return None

    def menu(self, kind: str) -> dict:
        if kind == "search":
            return {
                "service_id": list(self.search_services),
                "subject_entity": self.subjects,
            }
        return {
            "service_id": list(self.sends),
            "value_field": self.numbers
            if kind == "calculate"
            else self.text + self.numbers,
            "recipient_field": self.recipients,
            **({"operand_field": self.numbers} if kind == "calculate" else {}),
        }


def general_menu(world: PlanningContracts) -> dict:
    return {
        "domain": world.domain.model_dump(mode="json"),
        "apps": {service.id: service.app for service in world.services.services},
        "tools": {
            tool.id: {
                "description": tool.description.splitlines()[0],
                "inputs": list(tool.parameters.get("properties", {})),
                "required_inputs": tool.parameters.get("required", []),
                **(
                    {
                        "entity": tool.entity,
                        "read_fields": readable_fields(tool),
                    }
                    if isinstance(tool, DomainToolSpec)
                    else {"service": tool.service_id}
                ),
            }
            for tool in world.catalog.tools
        },
    }


def select_behaviors(
    world: PlanningContracts, operations: Operations, behaviors: list[Behavior]
) -> tuple[list[Behavior], dict[str, str]]:
    """Filter the enabled behaviors using the world's actual tools and history."""
    feasible = []
    unsupported = {}
    for behavior in behaviors:
        reason = operations.unsupported(behavior.kind)
        if behavior.kind == "general" and not world.catalog.tools:
            reason = "Needs a public tool for discovering task evidence"
        if (
            behavior.kind == "search"
            and world.company.scale
            and world.company.scale.historical_days == 0
        ):
            reason = "Needs a nonzero history window for earlier and later emails"
        if reason:
            unsupported[behavior.id] = reason
        else:
            feasible.append(behavior)
    return feasible, unsupported
