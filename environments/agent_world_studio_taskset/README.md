# Agent World Studio taskset

Run these commands from the Studio repository on Python 3.13. The Atlas example selects `threaded_customer_status_reply_002-v001` from the published Stage 03 bundle. Set `env.taskset.world_path` to the path of your bundle and `select.include.ids` to its scenario IDs when using different data. Relative paths resolve from the evaluator's working directory. [Atlas configuration](../../configs/evaluation/atlas.toml)

## Local scoring check

For a local Python 3.12 Prime-RL worker, install the same taskset wheel and set
`env.taskset.studio_python` to the Python 3.13+ executable that owns the installed
Studio runtime and provider. The orchestrator and worker must both be able to
resolve this executable and the bundle directory. The integration report gives
the commands for a scored training-source rollout. [Local trainer setup](../../docs/prime_integration.md#prime-rl-compatibility-decision)

In one terminal, start the deterministic Chat Completions fixture. It reads the selected scenario's reference actions to script the successful control. The adapter gives the solver the public instruction and the approved MCP tools. The fixture runs on loopback and requires no credentials.

```sh
uv run --locked --package agent-world-studio-taskset python \
  tests/integration/prime/scripted_model.py configs/evaluation/atlas.toml
```

Once the fixture prints its listening address, run the two controls in a second terminal. Use fresh run directory names when repeating an evaluation. Stop the fixture with Ctrl+C afterwards.

```sh
uv run --locked --package agent-world-studio-taskset vf-run @ configs/evaluation/atlas.toml \
  --run.dir atlas-reference
uv run --locked --package agent-world-studio-taskset vf-run @ configs/evaluation/atlas.toml \
  -m no-op --run.dir atlas-no-op
```

Each run writes `traces.jsonl` and `configs/resolved/run.json` under `outputs/evaluations/atlas/<run-dir>/`. The reference control should finish with `studio=1` and the no-op with `studio=0`. Check the episode's `ok` and `errors` fields to distinguish a completed no-op from a failed model request.

## Live model

| Setting | Value to supply |
|---|---|
| `model` or `-m` | Model ID as served by your evaluation endpoint. |
| `client.base_url` | OpenAI-compatible API base URL, including its version prefix, such as `http://127.0.0.1:8080/v1`. The null harness uses streamed Chat Completions and tool calling. The endpoint must accept the bundle's exact tool names, including dots in Atlas. |
| `client.api_key_var` | Name of the environment variable holding your endpoint credential. The example reads `EVAL_API_KEY`. Set it locally for an authenticated endpoint. |

With your model ID in `EVAL_MODEL`, base URL in `EVAL_BASE_URL`, and any required credential in `EVAL_API_KEY`, run the following. The first two variables are expanded by the shell. Prime reads the key variable directly.

```sh
uv run --locked --package agent-world-studio-taskset vf-run @ configs/evaluation/atlas.toml \
  -m "$EVAL_MODEL" --client.base_url "$EVAL_BASE_URL" --run.dir atlas-live
```

The tested pairing is the local `null` harness and `subprocess` runtime with AutomationBench. The evaluator owns the Studio session and its initial and final snapshots. The solver receives a scenario-scoped MCP endpoint. The integration report covers the runtime and trainer support separately. [Integration report](../../docs/prime_integration.md)
