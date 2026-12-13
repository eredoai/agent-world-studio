import json
import shutil
import sys
from contextlib import AsyncExitStack, redirect_stdout
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from inspect_ai import Task, eval as inspect_eval
from inspect_ai.dataset import Sample
from inspect_ai.hooks import (
    Hooks,
    SampleAttemptStart,
    SampleEnd,
    TaskEnd,
    TaskStart,
    hooks,
)
from inspect_ai.model import get_model
from inspect_ai.scorer import Score, Target, mean, scorer
from inspect_ai.solver import Generate, Solver, TaskState, generate, solver
from inspect_ai.tool import Tool, ToolDef, ToolError, ToolParams
from pydantic import AnyHttpUrl, model_serializer

from ..app_providers.contracts import ToolFailure
from ..llm.usage import Usage
from ..models import JsonObject, ModelSettings, ToolSpec, require_secure_model_endpoint
from ..runtime.bundle import EvaluationBundle, load_bundle
from ..runtime.episode import StudioEpisode, open_episode
from .config import EvaluationConfig
from .environment import Sampling
from .recording import RunRecorder


_attempt_run: ContextVar[RunRecorder | None] = ContextVar(
    "studio_inspect_run", default=None
)


class PublishedParameters(ToolParams):
    published: JsonObject

    @model_serializer
    def wire_schema(self) -> JsonObject:
        # Inspect requires parameter descriptions internally. Send the approved schema verbatim.
        return self.published


def _tool(episode: StudioEpisode, spec: ToolSpec) -> Tool:
    # Inspect uses this exact **kwargs: Any signature for dynamic tool schemas.
    async def call(**kwargs: Any) -> str:
        result = episode.session.execute(spec.id, kwargs)
        if isinstance(result, ToolFailure):
            raise ToolError(result.error.model_dump_json())
        return json.dumps(result.payload, ensure_ascii=False)

    parameters = PublishedParameters(published=spec.parameters, **spec.parameters)
    for name, parameter in parameters.properties.items():
        parameter.description = parameter.description or name
    return ToolDef(
        call, name=spec.id, description=spec.description, parameters=parameters
    ).as_tool()


def studio_task(
    bundle: EvaluationBundle,
    path: Path,
    scenario_ids: list[str],
    *,
    output_dir: Path,
    company: str | None,
    max_turns: int,
    timeout_seconds: int,
    judge_settings: ModelSettings | None = None,
    record_directory: Path | None = None,
) -> Task:
    attempts: dict[str, tuple[AsyncExitStack, StudioEpisode]] = {}

    @solver
    def open_scenario() -> Solver:
        async def solve(state: TaskState, generate: Generate) -> TaskState:
            recorder = _attempt_run.get()
            if recorder is None:
                raise ValueError(
                    "The Inspect task could not initialize its Studio result directory"
                )
            # One session per Inspect sample attempt, including concurrent epochs.
            key = str(state.sample_id)
            async with AsyncExitStack() as stack:
                await stack.enter_async_context(recorder.heartbeat(key))
                episode = stack.enter_context(open_episode(bundle, key))
                state.tools = [_tool(episode, spec) for spec in episode.session.tools()]
                attempts[state.uuid] = stack.pop_all(), episode
            return state

        return solve

    @scorer(metrics=[mean()], name="studio")
    def studio_scorer():
        async def score(state: TaskState, target: Target) -> Score:
            _, episode = attempts[state.uuid]
            output = state.output
            final_answer = (
                output.completion
                if not output.empty and not output.message.tool_calls
                else ""
            )
            recorder = _attempt_run.get()
            assert recorder is not None
            result = await recorder.grade(episode, final_answer)
            return Score(
                value=result.score,
                metadata=result.model_dump(mode="json", exclude={"score"}),
            )

        return score

    async def close_scenario(state: TaskState) -> None:
        attempt = attempts.pop(state.uuid, None)
        if attempt is not None:
            await attempt[0].aclose()

    return Task(
        dataset=[
            Sample(id=key, input=bundle.scenario(key).task.instruction)
            for key in scenario_ids
        ],
        setup=open_scenario(),
        solver=generate(),
        cleanup=close_scenario,
        scorer=studio_scorer(),
        turn_limit=max_turns,
        time_limit=timeout_seconds,
        metadata={
            "studio_evaluation": {
                "bundle": str(path.resolve()),
                "revision": bundle.manifest.bundle_revision,
                "company": company,
                "output_dir": str(output_dir.resolve()),
                "judge": judge_settings.model_dump(mode="json")
                if judge_settings
                else None,
                "record_directory": str(record_directory) if record_directory else None,
            }
        },
    )


@hooks("studio_results", "Write portable scores alongside the native Inspect log.")
class StudioResults(Hooks):
    def __init__(self) -> None:
        self.runs: dict[str, list[RunRecorder]] = {}

    async def on_task_start(self, data: TaskStart) -> None:
        spec = data.spec
        settings = (spec.metadata or {}).get("studio_evaluation")
        if settings is None:
            return
        if directory := settings["record_directory"]:
            self.runs[data.eval_id] = [RunRecorder.open(Path(directory))]
            return

        model = get_model()
        endpoint = model.api.base_url
        if not endpoint:
            raise ValueError("Specify --model-base-url for the Studio evaluation")
        # model_args in the Inspect log belong to Inspect. The portable run
        # records only the endpoint and the evaluator's key variable name.
        key_env = (model.api.api_key_vars or ["STUDIO_API_KEY"])[0]
        if model.api.api_key and model.api.api_key != "EMPTY":
            require_secure_model_endpoint(AnyHttpUrl(endpoint))
        config = EvaluationConfig(
            backend="inspect-ai",
            model=spec.model.removeprefix("openai-api/studio/"),
            bundle=settings["bundle"],
            output_dir=settings["output_dir"],
            base_url=endpoint,
            api_key_env=key_env,
            scenario_ids=spec.dataset.sample_ids,
            judge=settings["judge"],
        )
        bundle = load_bundle(
            config.bundle,
            scenario_ids=config.scenario_ids,
            expected_revision=settings["revision"],
        )
        self.runs[data.eval_id] = [
            RunRecorder.create(
                config,
                bundle,
                company=settings["company"],
                harness=spec.solver or "generate",
                sampling=Sampling.model_validate(
                    spec.model_generate_config, from_attributes=True
                ),
                limits={
                    "max_turns": spec.config.turn_limit,
                    "timeout_seconds": spec.config.time_limit,
                    "max_concurrency": spec.config.max_samples,
                },
            )
            for _ in range(spec.config.epochs or 1)
        ]

    async def on_sample_attempt_start(self, data: SampleAttemptStart) -> None:
        # Inspect logs hook errors as warnings. Fail the solver setup when its
        # required output or model configuration could not be established.
        _attempt_run.set(None)
        if runs := self.runs.get(data.eval_id):
            recorder = runs[data.summary.epoch - 1]
            recorder.start(str(data.summary.id))
            _attempt_run.set(recorder)

    async def on_sample_end(self, data: SampleEnd) -> None:
        if not (runs := self.runs.get(data.eval_id)):
            return
        sample = data.sample
        recorder = runs[sample.epoch - 1]
        grade = (sample.scores or {}).get("studio")
        if sample.limit and sample.limit.type in {"time", "working", "operator"}:
            recorder.fail("GradeInterrupted", str(sample.id))
        elif sample.error or grade is None:
            recorder.fail("ValueError", str(sample.id))
        else:
            solver_usage = Usage()
            for event in sample.events:
                if event.event == "model" and event.cache != "read":
                    response = event.call.response if event.call else None
                    solver_usage.record(
                        response.get("usage") if isinstance(response, dict) else None
                    )
            recorder.complete(
                grade.metadata | {"score": grade.value},
                solver_usage=solver_usage if solver_usage.calls else None,
            )

    async def on_task_end(self, data: TaskEnd) -> None:
        for recorder in self.runs.pop(data.eval_id, []):
            log = data.log
            native = Path(log.location)
            if native.parent.resolve() != recorder.directory and native.is_file():
                shutil.copyfile(native, recorder.directory / native.name)
            if log.status != "success":
                recorder.fail("ValueError")
            elif not (recorder.directory / "failure.json").exists():
                recorder.finish()


def run_inspect(
    recorder: RunRecorder, bundle: EvaluationBundle, *, api_key: str
) -> None:
    config = recorder.config
    # get_model announces registered hooks on stdout. Keep CLI JSON machine-readable.
    with redirect_stdout(sys.stderr):
        model = get_model(
            f"openai-api/studio/{config.model}",
            base_url=config.base_url,
            api_key=api_key,
            # Each evaluation owns its event loop. A cached HTTP pool can
            # retry requests already delivered on a previous loop's sockets.
            memoize=False,
            responses_api=False,
            strict_tools=False,
            max_retries=0,
        )
    task = studio_task(
        bundle,
        config.bundle,
        config.scenario_ids,
        output_dir=config.output_dir,
        company=config.company,
        max_turns=config.max_turns,
        timeout_seconds=config.timeout_seconds,
        record_directory=recorder.directory,
    )
    (log,) = inspect_eval(
        task,
        model=model,
        max_samples=config.max_concurrency or 1,
        log_dir=str(recorder.directory),
        display="none",
        retry_on_error=0,
        max_retries=2,
        score_on_error=False,
    )
    if log.status != "success":
        reason = log.error.message if log.error else log.status
        raise ValueError(f"Inspect evaluation failed: {reason}")
