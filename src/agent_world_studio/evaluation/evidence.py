"""Private per-attempt verification evidence. Never send this record to a runner."""

from pathlib import Path
from uuid import UUID

from pydantic import Field

from ..artifacts import digest_json
from ..general_tasks import RubricInput
from ..llm.usage import Usage
from ..models import ContractModel, JsonObject, NonBlankText, Sha256Digest, Slug
from ..scenarios import VerificationResult
from .results import AttemptStart, SavedConfig, ScoredEpisode


class JudgeMetadata(ContractModel):
    model: NonBlankText
    self_judged: bool
    prompt_revision: Sha256Digest
    temperature: float
    timeout_seconds: float

    @classmethod
    def from_config(cls, config: SavedConfig) -> "JudgeMetadata":
        settings = config.judge
        if settings is None or config.judge_prompt_revision is None:
            raise ValueError("Missing rubric judge configuration")
        return cls(
            model=settings.model,
            self_judged=settings.model == config.model,
            prompt_revision=config.judge_prompt_revision,
            temperature=settings.temperature,
            timeout_seconds=settings.timeout_seconds,
        )


class PrivateGrade(ContractModel):
    run_id: UUID
    attempt_id: UUID
    company: Slug
    scenario_id: Slug
    bundle_revision: Sha256Digest
    runtime_revision: Sha256Digest
    result: VerificationResult
    final_answer: str
    receipts: list[JsonObject]
    queries: dict[Slug, NonBlankText]
    rubric_input: RubricInput | None
    judge: JudgeMetadata | None
    judge_prompt: NonBlankText | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    judge_usage: Usage | None = Field(default=None, exclude_if=lambda v: v is None)

    def check_identity(
        self, config: SavedConfig, start: AttemptStart, episode: ScoredEpisode
    ) -> None:
        episode.check_identity(config, self.scenario_id)
        checks = self.result.assertions
        if (
            self.run_id != config.run_id
            or self.attempt_id != start.attempt_id
            or self.company != config.company
            or self.bundle_revision != episode.bundle_revision
            or self.runtime_revision != episode.runtime_revision
            or self.result.score != episode.score
            or [a.id for a in checks] != config.assertion_ids[self.scenario_id]
            or {a.id: a.passed for a in checks} != episode.assertions
            or not self.queries.keys() <= episode.assertions.keys()
        ):
            raise ValueError("Private diagnostics disagree with the recorded attempt")
        if self.judge is None and (
            self.judge_prompt is not None or self.judge_usage is not None
        ):
            raise ValueError("Unexpected judge diagnostics")
        if (
            self.judge_prompt is not None
            and digest_json(self.judge_prompt) != config.judge_prompt_revision
        ):
            raise ValueError("Judge prompt differs from the recorded revision")
        rubric = next((a for a in checks if a.id == "answer_rubric"), None)
        if rubric is None:
            if self.rubric_input is not None or self.judge is not None:
                raise ValueError("Unexpected rubric diagnostics")
            return
        item = self.rubric_input
        if (
            item is None
            or digest_json(item.model_dump(mode="json")) != rubric.observed
            or item.criterion != rubric.expected
            or (item.target == "final_answer" and item.answer != self.final_answer)
            or bool(item.answer.strip()) != (self.judge is not None)
            or (
                self.judge is not None
                and self.judge != JudgeMetadata.from_config(config)
            )
        ):
            raise ValueError(
                "Private rubric diagnostics disagree with the graded input"
            )


def read_private_grade(
    directory: Path, config: SavedConfig, episode: ScoredEpisode
) -> PrivateGrade | None:
    """Read a single trusted record after validating its run and scenario identity."""
    key = episode.scenario_id
    if key not in config.assertion_ids:
        raise ValueError("Unknown scenario in private diagnostics")
    directory = directory.resolve()
    path = directory / "private" / f"{key}.json"
    start = directory / "progress" / f"{key}.start.json"
    if path.resolve() != path or start.resolve() != start:
        raise ValueError("Diagnostics must be local files")
    if not path.is_file():
        return None
    record = PrivateGrade.model_validate_json(path.read_bytes())
    if not start.is_file() or record.scenario_id != key:
        raise ValueError("Private diagnostics have no matching attempt")
    record.check_identity(
        config, AttemptStart.model_validate_json(start.read_bytes()), episode
    )
    return record
