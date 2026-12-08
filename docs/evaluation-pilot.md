# Evaluate a Studio bundle with Prime, Inspect AI or Halo

Choose the runner with `evaluation.backend` in the workflow TOML or pass `--backend` for one run. The bundle supplies the public task, approved tools, initial state and grading rules. The runner owns the model loop and records the score through its native interface. Each attempt starts in its own seeded Studio session. [Atlas workflow](../configs/examples/atlas.toml) · [Shared episode](../src/agent_world_studio/runtime/episode.py)

| Backend | Pilot harness | How the model acts | How the runner gets the reward |
|---|---|---|---|
| `verifiers-v1` | `null` | Verifiers 0.5.0 runs its subprocess harness against the session’s MCP endpoint. | The task’s `@vf.reward` calls `episode.grade()` before the session closes. [Prime adapter](../environments/agent_world_studio_taskset/agent_world_studio_taskset/taskset.py) |
| `inspect-ai` | `generate` | Inspect 0.3.257 runs its `generate()` solver with native tools bound to the session. | An Inspect `@scorer` calls `episode.grade()` and returns a `Score` with the assertion results in its metadata. [Inspect adapter](../src/agent_world_studio/evaluation/inspect_backend.py) |
| `halo` | `native-tool-use` | White Circle Halo runs a `NativeToolUseEnvironment`. Each attempt has a private pipe to a Studio worker that executes the tools. | The environment’s `_grade_episode` asks that worker to grade the session and returns an `EpisodeGrade` with the Studio score as its objective. Per-tool shaping is zero. [Halo adapter](../environments/agent_world_studio_halo/agent_world_studio_halo/__init__.py) · [Pinned Halo source](https://github.com/whitecircle/halo/tree/f655b42ed2d5d052d27e7cd87b4c679e002b0fc6) |

For example, a threaded reply must reach the expected recipient on the original thread, contain the required content and preserve unrelated state. Saying “Done” leaves the inbox unchanged. All three adapters ask Studio to compare the initial and final state against the published assertions. Studio returns a binary score and the individual outcomes in that one call. [Scoring rules](../src/agent_world_studio/verification/scoring.py)

To add another runner, register its backend ID and supported harness in the config, then add its dispatch in `evaluation/run.py`. Open one `open_episode(bundle, scenario_id)` per attempt. Bind each approved tool to `episode.session.execute(tool_id, args)`, and call `episode.grade()` from the runner’s terminal scoring hook before the session closes. Return `result.score` and record `episode.diagnostics(result)` in the native trace. A new backend can run the same reference, no-op and failed-request integration test. [Config](../src/agent_world_studio/evaluation/config.py) · [Dispatch](../src/agent_world_studio/evaluation/run.py)

## Run the Atlas controls

From the repository root, install the Python 3.13 workspace. For Halo, also sync its Python 3.12 project. Its lock selects the dependencies used by the standalone CPU evaluator. The tested platform is macOS arm64. [Workspace dependencies](../pyproject.toml) · [Halo environment](../environments/agent_world_studio_halo/pyproject.toml)

```sh
uv sync --locked --python 3.13 --all-packages --extra inspect
uv sync --locked --python 3.12 --project environments/agent_world_studio_halo
```

Generate the Atlas bundle first with `agws generate --config configs/examples/atlas.toml`. The root `bundle` path is relative to the workflow file, as are `evaluation.output_dir` and `evaluation.halo_executable`. Omitting `evaluation.scenario_ids` runs every published scenario in manifest order. Set a list to save a subset, or pass `--scenario-id` for a one-off run.

Start the loopback Chat Completions fixture in one terminal. It uses the published reference actions for the `scripted` model and returns a single text answer for `no-op`. Both controls run without credentials. To use another published bundle, pass the same `--bundle PATH` to the fixture and each `agws evaluate` invocation.

```sh
uv run --locked --all-packages --extra inspect python \
  tests/integration/prime/scripted_model.py configs/examples/atlas.toml
```

Run both controls from another terminal. For a single evaluation, run just one of the commands with the desired backend name. Stop the fixture with Ctrl+C when finished.

```sh
for backend in verifiers-v1 inspect-ai halo; do
  uv run --locked --all-packages --extra inspect agws evaluate \
    --config configs/examples/atlas.toml --backend "$backend"
  uv run --locked --all-packages --extra inspect agws evaluate \
    --config configs/examples/atlas.toml --backend "$backend" --model no-op
done
```

Each invocation prints its artifact directory to stderr and a JSON summary to stdout on success. The directory contains the resolved `config.json` and a `results.json` with one row per selected scenario, in configuration order. Rows carry the binary score, assertion outcomes, bundle revision, runtime version and provider revisions. Native logs are in `prime/traces.jsonl`, Inspect’s `*.eval` files or `halo.jsonl`. A failed model request exits nonzero. Keep the native logs to diagnose a failed run.

## Evaluate your model

In `[evaluation]`, set `model` to the served model ID, `base_url` to the OpenAI-compatible API base including its version prefix, and `api_key_env` to the **name** of the environment variable holding the credential. Export its value in the launching process. `--model` overrides the TOML for one run. Use an endpoint that accepts the published tool names and schemas, including dots in Atlas tool names. Prime’s harness also requires streaming Chat Completions. The supplied limits are six agent turns and 300 seconds per scenario. Each runner applies its native turn accounting. An optional positive `max_concurrency` caps simultaneous episodes. Prime passes it to `vf-run -c`. Inspect and Halo default to one episode and use separate sessions for concurrent episodes when the cap is higher. Endpoint URLs must omit credentials, query parameters and fragments.

### Local Luna transport

For Luna through a locally authorized Codex CLI, start the loopback model endpoint in a separate terminal. The launcher must support `exec --json --output-schema`. The default is `codex` on PATH. Supply `--codex ./codex_server/codex-alt` to select the development machine’s launcher.

```sh
uv run --locked --all-packages --extra inspect python examples/luna_eval_endpoint.py
```

Set `model = "gpt-5.6-luna"` and `base_url = "http://127.0.0.1:18732/v1"` under `[evaluation]`. This local adapter sends the public chat history and function schemas to a fresh CLI turn and translates the model’s structured decision into Chat Completions tool calls or a final message. The runner executes the calls. The endpoint also emits buffered SSE for Prime. Set `--max-concurrency` on the endpoint to cap simultaneous Luna processes across runners (default 2). The runner’s episode deadline covers inference. It leaves sampling at the CLI defaults and reports the CLI token counts, including its prompt overhead. It reads no bundle, reference solution or verifier. [Luna transport](../examples/luna_eval_endpoint.py)

## Pilot results

To repeat the three-case pilot, start the scripted endpoint with `--bundle outputs/stage-03-review/bundles/atlas_logistics`. Select its three cases on the evaluation command. Use `--backend inspect-ai` to repeat the same selection with Inspect.

```sh
uv run --locked --all-packages --extra inspect agws evaluate --config configs/examples/atlas.toml \
  --bundle outputs/stage-03-review/bundles/atlas_logistics \
  --scenario-id gmail_evidence_delivery_note_001-v001 \
  --scenario-id invoice_status_email_value_001-v002 \
  --scenario-id threaded_customer_status_reply_002-v001
```

All 18 completed episodes used Atlas revision `acc1dd83af6b97f38421e8ae848f58a6b66aca698ec7158ca260eef9143232db`. Each cell below covers the delivery note, invoice email and threaded reply scenarios in their recorded selection order. Every per-assertion result matched the corresponding published Stage 03 replay.

| Backend | Scripted reference scores | No-op scores |
|---|---|---|
| Prime Verifiers V1 | [1, 1, 1](../outputs/evaluations/pilot/verifiers-v1-3ygw74vx/results.json) | [0, 0, 0](../outputs/evaluations/pilot/verifiers-v1-m18yhd7s/results.json) |
| Inspect AI | [1, 1, 1](../outputs/evaluations/pilot/inspect-ai-3zgk0zzr/results.json) | [0, 0, 0](../outputs/evaluations/pilot/inspect-ai-x4dq0z0k/results.json) |
| White Circle Halo | [1, 1, 1](../outputs/evaluations/pilot/halo-hd0wdzjv/results.json) | [0, 0, 0](../outputs/evaluations/pilot/halo-ivz58v3v/results.json) |

The artifact links above point into the local output directory. From a fresh checkout, the following test builds a small bundle from checked-in fixtures and exercises all three native runners after the installation steps above. It compares the observed model requests and grading results and checks that a rejected model request exits with an error.

```sh
uv run --locked --all-packages --extra inspect --extra generation pytest -q tests/integration/prime
```

The full local suite passed 121 tests. The Studio, Prime taskset and Halo adapter wheels also ran from fresh Python 3.13 and 3.12 environments outside the checkout. Each backend scored all three reference controls 1 on a relocated Atlas bundle with generation and evaluation credentials unset. A subsequent live Luna evaluation covered six freshly generated scenarios. A separate Prime-RL training-source smoke test reproduced the three pairs of rewards across the interpreter boundary. Halo training remains unverified. [Live Luna results](stage-05-report.md) [Regression tests](../tests/integration/prime/test_pilot.py) · [Prime-RL compatibility](prime_integration.md#prime-rl-compatibility-decision)

In a separate failure check, a delayed model exceeded a two-second scenario deadline. Each backend exited nonzero and wrote a failure artifact without publishing a score. A Prime run with one permitted retry also received an HTTP 400 after its first attempt had sent the email. The second attempt started from the seed and scored 1, including the check for unrelated changes.
