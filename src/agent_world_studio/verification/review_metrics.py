"""Blind human review of recorded attempts and per-behavior grading errors."""

from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, computed_field

from ..artifacts import digest_json
from ..evaluation.evidence import PrivateGrade, read_private_grade
from ..evaluation.recording import RunRecorder
from ..evaluation.results import AttemptFailure, AttemptGrade, SavedScores
from ..models import ContractModel, JsonObject, NonBlankText, Sha256Digest, Slug
from ..runtime.bundle import load_bundle
from .independent import ReviewInput, _review_input

type AttemptRecord = (
    PrivateGrade | AttemptFailure | Literal["ungraded", "missing_evidence"]
)


class AttemptIdentity(ContractModel):
    run_id: UUID
    attempt_id: UUID
    scenario_id: Slug
    evidence_sha256: Sha256Digest

    @classmethod
    def from_grade(cls, grade: PrivateGrade) -> "AttemptIdentity":
        return cls(
            run_id=grade.run_id,
            attempt_id=grade.attempt_id,
            scenario_id=grade.scenario_id,
            evidence_sha256=digest_json(grade.model_dump(mode="json")),
        )


class ReviewPacket(ContractModel):
    identity: AttemptIdentity
    context: ReviewInput
    receipts: list[JsonObject]
    final_answer: str


class HumanLabel(ContractModel):
    identity: AttemptIdentity
    reviewer: NonBlankText
    verdict: Literal["correct", "incorrect", "uncertain"]
    rationale: NonBlankText


class ReviewCounts(ContractModel):
    selected: int = 0
    operational_errors: dict[str, int] = Field(default_factory=dict)
    ungraded: int = 0
    missing_evidence: int = 0
    unlabeled: int = 0
    uncertain: int = 0
    human_correct: int = 0
    human_incorrect: int = 0
    false_accepts: int = 0
    false_rejects: int = 0

    @computed_field
    @property
    def false_accept_rate(self) -> float | None:
        return (
            self.false_accepts / self.human_incorrect if self.human_incorrect else None
        )

    @computed_field
    @property
    def false_reject_rate(self) -> float | None:
        return self.false_rejects / self.human_correct if self.human_correct else None


class ReviewReport(ContractModel):
    run_id: UUID
    company: Slug
    bundle_revision: Sha256Digest
    runtime_revision: Sha256Digest
    run_failed: bool
    by_behavior: dict[Slug, ReviewCounts] = Field(default_factory=dict)
    by_family: dict[Slug, ReviewCounts] = Field(default_factory=dict)


class AttemptReviews:
    """Read a completed or interrupted run and its original, possibly relocated bundle."""

    def __init__(self, directory: Path, *, bundle_path: Path):
        self.run = RunRecorder.open(directory)
        config = self.run.config
        if not (config.run_id and config.bundle_revision and config.runtime_revision):
            raise ValueError(
                "Review requires recorded run, bundle and runtime identities"
            )
        self.bundle = load_bundle(
            bundle_path,
            expected_revision=config.bundle_revision,
            scenario_ids=config.scenario_ids,
        )
        if config.company != self.bundle.world.company.company_id:
            raise ValueError("Run and bundle companies differ")
        for key in config.scenario_ids:
            if (
                self.bundle.scenario(key).verifier.assertion_ids
                != config.assertion_ids[key]
            ):
                raise ValueError(f"Run and bundle assertions differ for {key}")

    def records(self) -> Iterator[tuple[str, AttemptRecord]]:
        """Yield verified private grades and explicit failure states in run order."""
        directory, config = self.run.directory, self.run.config
        progress = directory / "progress"
        results = directory / "results.json"
        scores = {}
        if results.is_file():
            saved = SavedScores.model_validate_json(results.read_bytes())
            if (saved.backend, saved.model, saved.harness, saved.bundle_revision) != (
                config.backend,
                config.model,
                config.harness,
                config.bundle_revision,
            ) or [e.scenario_id for e in saved.episodes] != config.scenario_ids:
                raise ValueError("Results differ from the saved run")
            scores = {e.scenario_id: e for e in saved.episodes}
        for key in config.scenario_ids:
            failure = progress / f"{key}.failure.json"
            path = progress / f"{key}.grade.json"
            if failure.resolve() != failure or path.resolve() != path:
                raise ValueError("Review requires local progress files")
            if failure.is_file():
                yield key, AttemptFailure.model_validate_json(failure.read_bytes())
                continue
            if not path.is_file():
                yield key, "ungraded"
                continue
            episode = AttemptGrade.model_validate_json(path.read_bytes()).episode
            episode.check_identity(config, key)
            if scores and scores[key] != episode:
                raise ValueError(f"Results disagree with recorded grade for {key}")
            grade = read_private_grade(directory, config, episode)
            yield key, grade if grade is not None else "missing_evidence"

    def packets(self) -> Iterator[ReviewPacket]:
        """Withhold scores, assertions, verifier, reference and judge rationale."""
        for key, grade in self.records():
            if isinstance(grade, PrivateGrade):
                yield ReviewPacket(
                    identity=AttemptIdentity.from_grade(grade),
                    context=_review_input(self.bundle.world, self.bundle.scenario(key)),
                    receipts=grade.receipts,
                    final_answer=grade.final_answer,
                )

    def report(self, labels: Iterable[HumanLabel]) -> ReviewReport:
        config = self.run.config
        report = ReviewReport(
            run_id=config.run_id,
            company=config.company,
            bundle_revision=config.bundle_revision,
            runtime_revision=config.runtime_revision,
            run_failed=(self.run.directory / "failure.json").is_file(),
        )
        indexed = {}
        for label in labels:
            key = label.identity.scenario_id
            if (
                label.identity.run_id != config.run_id
                or key not in config.assertion_ids
            ):
                raise ValueError(f"Label for {key} does not belong to this run")
            if key in indexed:
                raise ValueError(f"Duplicate label for {key}")
            indexed[key] = label

        for key, grade in self.records():
            item = self.bundle.scenario(key)
            if behavior := item.plan.behavior_id:
                counts = report.by_behavior.setdefault(behavior, ReviewCounts())
            else:
                counts = report.by_family.setdefault(
                    item.scenario.family_id, ReviewCounts()
                )
            counts.selected += 1
            label = indexed.get(key)
            if isinstance(grade, AttemptFailure):
                errors = counts.operational_errors
                errors[grade.error] = errors.get(grade.error, 0) + 1
            elif grade == "ungraded":
                counts.ungraded += 1
            elif grade == "missing_evidence":
                counts.missing_evidence += 1
            elif label is None:
                counts.unlabeled += 1
            elif label.identity != AttemptIdentity.from_grade(grade):
                raise ValueError(
                    f"Label does not match the reviewed evidence for {key}"
                )
            elif label.verdict == "uncertain":
                counts.uncertain += 1
            elif label.verdict == "correct":
                counts.human_correct += 1
                counts.false_rejects += 1 - grade.result.score
            else:
                counts.human_incorrect += 1
                counts.false_accepts += grade.result.score
        return report
