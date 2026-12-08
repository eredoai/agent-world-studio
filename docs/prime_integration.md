# Prime Verifiers integration check

Prime Verifiers 0.5.0 evaluated `threaded_customer_status_reply_002-v001` from the published Atlas Logistics bundle on Python 3.13.18. Both native `vf-run` episodes finished with zero infrastructure errors. The four-turn scripted reply scored **1**. The single-turn no-op scored **0**, failing only the `sent_email` assertion. Both traces record the same task key and bundle revision, all seven assertion outcomes and the three approved tools. [Correct reply trace](../outputs/evaluations/atlas/atlas-reference/traces.jsonl) · [No-op trace](../outputs/evaluations/atlas/atlas-no-op/traces.jsonl)

The installable taskset opens a Studio session for each episode. The local `null` harness calls the existing Studio MCP server over a loopback HTTP endpoint. Prime invokes the task’s `@vf.reward` method while the evaluator still owns the session. The method calls `episode.grade()` and returns its binary score as the native `studio` reward. The reference actions are inputs to a separate scripted model fixture. [Taskset and scoring](../environments/agent_world_studio_taskset/agent_world_studio_taskset/taskset.py) · [Tool transport](../environments/agent_world_studio_taskset/agent_world_studio_taskset/tools.py)

## Run a Studio evaluation

Studio reads the `[evaluation]` section of the Atlas workflow TOML. The native quickstart runs the published threaded-reply scenario with a six-turn limit and a five-minute deadline. The scripted endpoint listens on port 18731. A separate live run evaluated Luna on six freshly generated scenarios. [Live evaluation report](stage-05-report.md) · [Atlas workflow](../configs/examples/atlas.toml) · [Taskset quickstart](../environments/agent_world_studio_taskset/README.md)

The provider integration test generates and relocates a small bundle from authored fixtures. It compares Prime’s assertion outcomes with the saved reference and no-op replays, checks the solver’s prompt and tool schemas and runs two concurrent reference rollouts. Both concurrent sessions scored 1. [Regression test](../tests/integration/prime/test_studio_evaluation.py)

An isolated installation of the two wheels ran from outside the repository and scored the relocated Atlas bundle **1** with all three model credential variables unset. To repeat it, leave the loopback fixture running as described in the quickstart. Run the following from the repository. uv requires the pinned AutomationBench URL as an explicit input when resolving the local wheels. [Wheel-install trace](../outputs/evaluations/atlas/relocated-wheels/traces.jsonl)

```sh
scratch=$(mktemp -d)
uv build --package agent-world-studio --wheel --out-dir "$scratch/wheels"
uv build --package agent-world-studio-taskset --wheel --out-dir "$scratch/wheels"
cp -R outputs/stage-03-review/bundles/atlas_logistics "$scratch/relocated"
cd "$scratch"
env -u PRIME_API_KEY -u GENERATION_API_KEY -u EVAL_API_KEY -u PYTHONPATH \
  uv run --no-project --isolated --python 3.13 \
  --with ./wheels/agent_world_studio-0.1.0-py3-none-any.whl \
  --with ./wheels/agent_world_studio_taskset-0.1.0-py3-none-any.whl \
  --with 'automation-bench @ git+https://github.com/zapier/AutomationBench.git@4a8e1061254004d9dac807054eed33fad7d1ff14' \
  vf-run agent-world-studio-taskset --env.taskset.world_path relocated \
    --select.include.ids '["threaded_customer_status_reply_002-v001"]' \
    --env.agent.harness.id null --env.agent.runtime.type subprocess \
    --env.agent.max_turns 6 --env.timeout.episode 300 -r 1 -m scripted \
    --client.type eval --client.base_url http://127.0.0.1:18731/v1 \
    --client.api_key_var EVAL_API_KEY --run.dir relocated-wheels
```

## Revisions and observed results

| Component | Version and revision | Evidence |
|---|---|---|
| Verifiers V1 | 0.5.0, `5c808147cee124ef1b87dfe4b1b1985f1cff63fb`, MIT | Installed from the Verifiers submodule selected by Prime-RL, using its frozen lock on CPython 3.13.18. The standalone entry point is `vf-run`. [Packaging](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/pyproject.toml) · [License](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/LICENSE) |
| Prime-RL | Development commit `1d67a81c959d197d376b9567b54de4ddc6288ac6` declares 0.12.0, Apache-2.0 | The Python 3.12.1 training source and worker returned six scored episodes through the local Studio bridge. The launcher also validated the full configuration with its dry run. [Packaging](https://github.com/PrimeIntellect-ai/prime-rl/blob/1d67a81c959d197d376b9567b54de4ddc6288ac6/pyproject.toml) · [License](https://github.com/PrimeIntellect-ai/prime-rl/blob/1d67a81c959d197d376b9567b54de4ddc6288ac6/LICENSE) |
| Atlas Logistics | Studio 0.1.0, AutomationBench 1.0.6 at `4a8e1061254004d9dac807054eed33fad7d1ff14` | All 17 published scenarios replayed with the generation credential removed. Bundle revision `acc1dd83af6b97f38421e8ae848f58a6b66aca698ec7158ca260eef9143232db`. [Manifest](../outputs/stage-03-review/bundles/atlas_logistics/manifest.json) |

The workspace lock resolves the Verifiers 0.5.0 release wheel. Its installed `verifiers/v1` source tree matched the inspected upstream revision. A separate clean Python 3.13 installation combined Studio 0.1.0 with its runtime and AutomationBench extras, the pinned Verifiers source and MCP 2.2.0. Running `agws validate` outside the checkout with model credentials removed replayed all 17 Atlas cases. [Studio lock](../uv.lock)

The upstream CLI runs used `null`, `subprocess` and loopback Chat Completions fixtures. Each completed without an infrastructure error. The raw episodes include task identities, tool calls, results and rewards. Resolved configs are in the adjacent `configs/resolved/run.json` files.

| Task | Observed result |
|---|---|
| [echo](../outputs/evaluations/prime-p0/echo/traces.jsonl) | One turn, reward 1 for returning the requested phrase. |
| [counter-tool](../outputs/evaluations/prime-p0/counter/traces.jsonl) | Two concurrent rollouts of the same task. Each returned `count=1`, `count=2`, `count=3` and scored 1. |
| [counter-tool, no action](../outputs/evaluations/prime-p0/counter-noop/traces.jsonl) | The same task completed with one text response and scored 0. |
| [reverse-text](../outputs/evaluations/prime-p0/reverse-text/traces.jsonl) | Both tasks in the upstream getting-started eval completed and scored 0. The fixture always answered `OK`. [Upstream example](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/docs/getting_started.md) |

## Interfaces the adapter can use

- **Discovery and selection.** The loader maps a hyphenated taskset ID to an importable module and looks in `__all__` for one `Taskset` subclass. Its generic parameters supply the task and config types. Prime can select by ID, index or key. The default task key hashes the serialized task data excluding the positional index. Include the scenario ID, bundle revision and public instruction in typed task data so a content change produces a different identity. [Loader](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/verifiers/v1/utils/loaders.py) · [Task identity](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/verifiers/v1/task.py) · [Selection](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/docs/tasksets.md)
- **Execution and scoring.** For a fresh rollout, Prime acquires the runtime, runs task and harness setup, connects tools, and runs the agent. Task finalization and scoring occur before runtime teardown. The rollout records phase errors and owns cleanup of its resources. The external MCP server in the Atlas probe belonged to the caller. A trusted owner must open one Studio session per attempt, capture its initial and final states, invoke `verify`, and close it on cancellation and setup failures as well as success. A second call to `open_session` starts a new seeded world. [Prime lifecycle](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/verifiers/v1/rollout.py) · [Studio session creation](../src/agent_world_studio/runtime/bundle.py) · [Standalone scoring](../src/agent_world_studio/verification/replay.py)
- **Tool exposure.** `Agent.run(tools=...)` accepts a live MCP endpoint. An empty server name preserves the raw tool IDs in the null harness. A named server qualifies them. The harness forwards the input schemas to the model. The Atlas probe used a disposable loopback transport proxy because Studio serves stdio and the harness connects via streamable HTTP. The proxy was outside both environments and has no privileged state inspection interface. Other model endpoints still need testing with the dotted names. [Agent API](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/verifiers/v1/agent.py) · [MCP dispatch](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/verifiers/v1/harnesses/utils/mcp.py) · [Studio server](../src/agent_world_studio/runtime/server.py)
- **Agent-visible data.** The Atlas run gave the harness the public instruction and approved tools. Only the trusted test driver used the reference actions to configure the scripted model. Keep verifier data, reference solutions and provider administration out of task data and solver mounts. The null harness has no shell. A subprocess runs on the host, so this result establishes no filesystem isolation for a shell-enabled harness. Remote bundle delivery and remote workers remain untested. [Null harness](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/verifiers/v1/harnesses/null/harness.py) · [Runtime permissions](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/docs/runtimes.md)

## Prime-RL compatibility decision

The orchestrator waits for its worker pool, **imports the taskset locally**, selects tasks, and dispatches each task’s JSON data. The worker independently resolves the environment, validates that data as the taskset’s declared type, rebuilds the task and runs an episode. The training request path handles the resulting trace and training samples. `serve.address` selects an external pool and still requires an importable taskset on the orchestrator. There is no implicit transfer of a local bundle directory in this request. [Orchestrator](https://github.com/PrimeIntellect-ai/prime-rl/blob/1d67a81c959d197d376b9567b54de4ddc6288ac6/src/prime_rl/orchestrator/envs.py) · [Dispatch](https://github.com/PrimeIntellect-ai/prime-rl/blob/1d67a81c959d197d376b9567b54de4ddc6288ac6/src/prime_rl/orchestrator/dispatcher.py) · [Worker](https://github.com/PrimeIntellect-ai/prime-rl/blob/1d67a81c959d197d376b9567b54de4ddc6288ac6/src/prime_rl/env/worker.py)

The taskset wheel installs on Python 3.12 with Verifiers 0.5.0. Set `env.taskset.studio_python` to the interpreter of a Python 3.13+ environment with Studio and the bundle's provider installed. Each participating host must be able to open both that interpreter and the published bundle. On Python 3.13 the adapter defaults to its own interpreter. The simulator lists only public task data and checks the requested revision, scenario and prompt on every rollout. The solver can call the approved MCP tools. The trusted worker issues reset and grade requests over a private pipe.

The pinned Prime-RL launcher accepted the full smoke configuration. Its Python 3.12.1 `TrainEnv` selected three Atlas tasks, dispatched them to the native `EnvWorker` and received six episode records from Studio running on Python 3.13.18. The Gmail delivery note, Slack shipment note and threaded customer reply each scored 1 for the scripted reference and 0 for the concurrent no-op. Each returned trace included the revision and assertion results. The exercise covered local rollout dispatch and rewards with a scripted Chat Completions endpoint. GPU optimization, token-level learning and remote worker placement are outside this test. [Smoke configuration](../configs/evaluation/prime-rl-smoke.toml) · [Trainer check](../tests/integration/prime/trainer_smoke.py)

The final wheel check installed Studio in a fresh Python 3.13 environment and the taskset in the Python 3.12 trainer environment. Standalone `vf-run` also scored the threaded customer reply 1 in four turns and the no-op 0 in one turn. Generation and evaluation credential variables were unset in all eight episodes. [Six trainer rewards](../outputs/evaluations/prime-rl-bridge/packaged/results.json) · [Standalone reference](../outputs/evaluations/prime-rl-bridge/packaged/vf-reference.jsonl) · [Standalone no-op](../outputs/evaluations/prime-rl-bridge/packaged/vf-noop.jsonl)

From the Studio root, set `PRIME_RL` to a temporary checkout of the pinned Prime-RL commit. Initialize its `deps/verifiers`, `deps/renderers`, `deps/pydantic-config` and `deps/prime-kernels` submodules at their pinned commits. Run the fixture in one terminal.

```sh
uv run --locked --package agent-world-studio-taskset python tests/integration/prime/scripted_model.py configs/evaluation/prime-rl-smoke.toml
```

In the second terminal, use a fresh directory for each check. The commands run from the Studio root so the configuration's relative paths resolve to its bundle and simulator interpreter.

```sh
scratch=$(mktemp -d)
uv sync --project "$PRIME_RL" --frozen --no-default-groups --python 3.12
uv build --package agent-world-studio-taskset --wheel --out-dir "$scratch"
wheel="$scratch/agent_world_studio_taskset-0.1.0-py3-none-any.whl"
uv run --project "$PRIME_RL" --no-sync --with "$wheel" rl @ configs/evaluation/prime-rl-smoke.toml --dry-run --output-dir "$scratch/config" --run.name studio
uv run --project "$PRIME_RL" --no-sync --with "$wheel" python tests/integration/prime/trainer_smoke.py configs/evaluation/prime-rl-smoke.toml "$scratch/rollouts"
```

## Reproduce the upstream runs

From the Studio repository, choose a fresh output directory and check out the matching upstream pair. The example dataset comes from Hugging Face. The tested machine used macOS arm64 and uv 0.13.4.

```sh
export STUDIO_ROOT="$PWD"
scratch=$(mktemp -d)
export P0_TRACES="$scratch/traces"
git init -q "$scratch/prime-rl"
git -C "$scratch/prime-rl" fetch --depth 1 https://github.com/PrimeIntellect-ai/prime-rl.git 1d67a81c959d197d376b9567b54de4ddc6288ac6
git -C "$scratch/prime-rl" checkout --detach FETCH_HEAD
git -C "$scratch/prime-rl" -c submodule.verifiers.url=https://github.com/PrimeIntellect-ai/verifiers.git submodule update --init --depth 1 -- deps/verifiers
cd "$scratch/prime-rl/deps/verifiers"
git rev-parse HEAD
uv sync --frozen --no-default-groups --group dev --python 3.13
export PYTHONPATH="$PWD/tests/integration:$PWD/tests/integration/fixtures"
```

To repeat the combined runtime installation check from outside the Studio checkout, run this from the Verifiers directory.

```sh
env -u PRIME_API_KEY -u GENERATION_API_KEY -u PYTHONPATH uv run --no-project --isolated --python 3.13 \
  --with "${STUDIO_ROOT}[automationbench,runtime]" --with "$PWD" agws validate \
  --bundle "$STUDIO_ROOT/outputs/stage-03-review/bundles/atlas_logistics"
```

This invokes the upstream CLI and fixtures. The local model returns a fixed reply for echo, the no-action control and reverse-text. The second fixture emits three counter tool calls. Verifiers owns the agent loop, MCP server and scoring. [Fixed response](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/tests/integration/conftest.py) · [Scripted tool calls](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/tests/integration/test_rollout_checkpoint.py)

```sh
env -u PRIME_API_KEY -u GENERATION_API_KEY uv run --no-sync python - <<'PY'
import asyncio
import os
from contextlib import asynccontextmanager
from types import SimpleNamespace

from conftest import scripted_model
from test_rollout_checkpoint import command_model

async def main():
    async with (
        asynccontextmanager(scripted_model.__wrapped__)() as plain,
        asynccontextmanager(command_model.__wrapped__)(SimpleNamespace(param=[("counter_bump", {})] * 3)) as counter,
    ):
        for name, task, client, options in [
            ("echo", "echo", plain, ["--env.taskset.phrases", '["OK"]', "-n", "1"]),
            ("counter", "counter-tool", counter, ["-n", "1", "-r", "2", "-c", "2"]),
            ("counter-noop", "counter-tool", plain, ["-n", "1"]),
            ("reverse-text", "reverse-text", plain, ["-n", "2"]),
        ]:
            command = ["uv", "run", "--no-sync"]
            if task == "reverse-text":
                command += ["--with-editable", "./environments/reverse_text"]
            process = await asyncio.create_subprocess_exec(
                *command, "vf-run", task, *options, "-m", "scripted",
                "--env.agent.harness.id", "null", "--env.agent.runtime.type", "subprocess",
                "--client.base_url", client["base_url"], "-o", os.environ["P0_TRACES"], "--run.dir", name,
            )
            if await process.wait():
                raise SystemExit(f"{name} failed")

asyncio.run(main())
PY
```

<details>
<summary>Reproduce the Atlas harness trace</summary>

Use the pinned Verifiers checkout and variables above. The simulation runs in Studio’s existing environment with the runtime and AutomationBench extras installed. A separate proxy process translates MCP transports for this one local episode. It uses MCP 1.30.0. The Studio and Verifiers evaluator processes each use MCP 2.2.0, and the bundled null-harness program specifies MCP 2.3.0. [Proxy release](https://pypi.org/project/mcp-proxy/0.12.0/) · [Bundled harness dependencies](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/verifiers/v1/harnesses/utils/launch.py)

```sh
export BUNDLE="$STUDIO_ROOT/outputs/stage-03-review/bundles/atlas_logistics"
env -u GENERATION_API_KEY uv run --project "$STUDIO_ROOT" --no-sync agws validate --bundle "$BUNDLE"
env -u GENERATION_API_KEY -u PRIME_API_KEY uv run --no-project --python 3.13 \
  --with mcp-proxy==0.12.0 --with mcp==1.30.0 mcp-proxy --host 127.0.0.1 --port 0 -- \
  uv run --project "$STUDIO_ROOT" --no-sync python -m agent_world_studio.runtime.server \
  --bundle "$BUNDLE" --scenario threaded_customer_status_reply_002-v001
```

In a second terminal, use the same checkout, `PYTHONPATH`, `BUNDLE` and `P0_TRACES`. Set `ATLAS_MCP_URL` to `http://127.0.0.1:<bound-port>/mcp` using Uvicorn’s listening address. The trusted driver reads the reference to program the deterministic model. The model-facing initial message contains the public instruction. Stop the proxy after the run.

```sh
env -u PRIME_API_KEY -u GENERATION_API_KEY uv run --no-sync python - <<'PY'
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import verifiers.v1 as vf
from test_rollout_checkpoint import command_model
from verifiers.v1.mcp import SharedToolServer

bundle = Path(os.environ["BUNDLE"])
case = bundle / "scenarios/threaded_customer_status_reply_002-v001"
public = json.loads((case / "task.json").read_bytes())
reference = json.loads((case / "reference_solution.json").read_bytes())["actions"]
calls = [(a["tool_id"], a["arguments"]) for a in reference]
catalog = {t["id"]: t["parameters"] for t in json.loads((bundle / "world/tools.json").read_bytes())["tools"]}

async def run():
    async with asynccontextmanager(command_model.__wrapped__)(SimpleNamespace(param=calls)) as endpoint:
        config = vf.AgentConfig.model_validate({
            "model": "scripted", "client": {"type": "eval", **endpoint}, "harness": {"id": "null"},
            "runtime": {"type": "subprocess"}, "max_turns": 5,
        })
        async with vf.make_agent(config) as agent:
            trace = await agent.run(
                vf.Task(vf.TaskData(prompt=public["instruction"])),
                tools={"": SharedToolServer(url=os.environ["ATLAS_MCP_URL"], local=True, external=True)},
            )
    with (Path(os.environ["P0_TRACES"]) / "atlas-harness-trace.json").open("x") as output:
        print(trace.model_dump_json(), file=output)
    assert trace.ok, trace.errors
    assert {t.name: t.parameters for t in trace.tools} == {n: catalog[n] for n in public["allowed_tool_ids"]}
    assert [c.name for msg in trace.assistant_messages for c in (msg.tool_calls or [])] == [n for n, _ in calls]
    order, get, reply = [json.loads(m.content) for m in trace.tool_messages]
    original, sent = get["message"], reply["message"]
    assert order["id"] == calls[0][1]["id"] and original["id"] == calls[1][1]["message_id"]
    assert sent["id"] != original["id"] and sent["thread_id"] == original["thread_id"]
    assert sent["body_plain"] == calls[2][1]["body"]
    print(trace.id, trace.num_turns, trace.stop_condition, trace.rewards)

asyncio.run(run())
PY
```

</details>

## Episode cleanup

The integration test opens a live MCP client, sends a Gmail lookup for a missing message, observes the tool error and lets the episode deadline expire. After teardown, the MCP port refuses new connections, SQLite rejects queries on the closed connection, and the AutomationBench session rejects state inspection. The concurrent-rollout test separately checks isolation for two successful replies to the same task. [Cleanup and concurrency tests](../tests/integration/prime/test_studio_evaluation.py)

## Studio handoff

Prime, Inspect AI and Halo scored both controls on three scenarios from the same Atlas revision. Stage 05 can consume the shared evaluation CLI after bundle publication. Its one-command generation interface still needs a way to record the operator’s permission review for the newly generated world revision before task planning. [Pilot evidence](evaluation-pilot.md) · [Stage 04 checkpoints](specs/04-prime-integration.md) · [Stage 05 plan](specs/05-end-to-end.md) · [Permission review](../src/agent_world_studio/runtime/world.py)
