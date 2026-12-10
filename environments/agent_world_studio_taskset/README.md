# Agent World Studio taskset

Run these commands from the Studio repository on Python 3.13 after generating the Atlas example bundle. `agws evaluate` can launch this taskset using the same TOML as generation. The commands below score the bundle directly with Prime’s native CLI. [Atlas workflow](../../configs/examples/example.toml) · [Studio evaluation guide](../../docs/workflows.md#evaluate-a-published-bundle)

## Local scoring check

For a local Python 3.12 Prime-RL worker, install the same taskset wheel and set
`env.taskset.studio_python` to the Python 3.13+ executable that owns the installed
Studio runtime and provider. The orchestrator and worker must both be able to
resolve this executable and the bundle directory. [Local trainer configuration](../../configs/evaluation/prime-rl-smoke.toml) · [Rollout smoke test](../../tests/integration/prime/trainer_smoke.py)

In one terminal, start the deterministic Chat Completions fixture. It reads each scenario’s reference actions to script the successful control. The adapter gives the solver the public instruction and the approved MCP tools. The fixture runs on loopback and requires no credentials.

```sh
uv run --locked --package agent-world-studio-taskset python \
  tests/integration/prime/scripted_model.py configs/examples/example.toml
```

Once the fixture prints its listening address, run the two controls in a second terminal. Use fresh run directory names when repeating an evaluation. Stop the fixture with Ctrl+C afterwards.

```sh
atlas_eval() {
  uv run --locked --package agent-world-studio-taskset vf-run agent-world-studio-taskset \
    --env.taskset.world_path outputs/atlas/bundles/default \
    --env.agent.harness.id null --env.agent.runtime.type subprocess \
    --env.agent.max_turns 6 --env.timeout.episode 300 \
    --client.type eval --client.api_key_var EVAL_API_KEY \
    -r 1 -o outputs/atlas/eval "$@"
}
atlas_eval -m scripted --client.base_url http://127.0.0.1:18731/v1 --run.dir atlas-reference
atlas_eval -m no-op --client.base_url http://127.0.0.1:18731/v1 --run.dir atlas-no-op
```

Each run writes `traces.jsonl` and `configs/resolved/run.json` under `outputs/atlas/eval/<run-dir>/`. Allow enough turns for each reference trajectory and its final response. The reference control should finish with `studio=1` and the no-op with `studio=0`. Check the episode's `ok` and `errors` fields to distinguish a completed no-op from a failed model request.

For written-answer rubrics, `agws evaluate` passes the workflow's judge settings to Prime. When launching `vf-run` directly, pass `--env.taskset.judge_settings` with the same settings as a JSON string. Include the judge model ID, base URL, API key environment variable name and temperature. The Studio worker needs the `generation` extra and access to that environment variable.

## Live model

| Setting | Value to supply |
|---|---|
| `model` or `-m` | Model ID as served by your evaluation endpoint. |
| `client.base_url` | OpenAI-compatible API base URL, including its version prefix, such as `http://127.0.0.1:8080/v1`. The null harness uses streamed Chat Completions and tool calling. The endpoint must accept the bundle's exact tool names, including dots in Atlas. |
| `client.api_key_var` | Name of the environment variable holding your endpoint credential. The example reads `EVAL_API_KEY`. Set it locally for an authenticated endpoint. |

Using `atlas_eval` from the previous step, with your model ID in `EVAL_MODEL`, base URL in `EVAL_BASE_URL`, and any required credential in `EVAL_API_KEY`, run the following. The first two variables are expanded by the shell. Prime reads the key variable directly.

```sh
atlas_eval -m "$EVAL_MODEL" --client.base_url "$EVAL_BASE_URL" --run.dir atlas-live
```

The tested pairing is the local `null` harness and `subprocess` runtime with AutomationBench. The evaluator owns the Studio session and its initial and final snapshots. The solver receives a scenario-scoped MCP endpoint. [Evaluation boundaries](../../docs/architecture.md#evaluation-boundaries)
