"""Company and runtime selection in a published evaluation repository."""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator

from ..config import Backend
from ..models import ContractModel, NonBlankText, Sha256Digest, Slug


class Company(ContractModel):
    id: Slug
    name: NonBlankText
    bundle_revision: Sha256Digest

    def bundle(self, root: Path) -> Path:
        return root / "companies" / self.id / "bundle"


class Catalog(ContractModel):
    format_version: Literal[1] = 1
    backends: list[Backend] = Field(min_length=1)
    companies: list[Company] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_entries(self) -> Self:
        if len(set(self.backends)) != len(self.backends):
            raise ValueError("Publish each backend once")
        if len({c.id for c in self.companies}) != len(self.companies):
            raise ValueError("Each published bundle needs a distinct company ID")
        return self

    @classmethod
    def load(cls, root: Path) -> Self:
        return cls.model_validate_json((root / "catalog.json").read_bytes())

    def select(self, company_id: str) -> Company:
        for company in self.companies:
            if company.id == company_id:
                return company
        raise ValueError(f"Unknown published company {company_id!r}")
