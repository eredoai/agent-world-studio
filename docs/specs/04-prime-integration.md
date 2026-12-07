# Stage 04 — Prime Verifiers V1 and Prime-RL Integration

**Project:** Agent World Studio | **Prerequisite:** Validated Stage 03 evaluation bundle | **Output:** Independently installable taskset adapter and reproducible evaluation/training-side rollout evidence

## 1. Objective and scope

Make a previously generated evaluation bundle usable by Prime Verifiers V1 and by Prime-RL's environment/rollout consumer, without invoking generation. Reuse Prime's taskset, harness, runtime, evaluation, trace and training orchestration interfaces rather than implementing an alternative runner. The same bundle is usable with different agents and models. This stage proves rollout compatibility, not model optimization or training effectiveness.

Begin with the manually authored scenario fixtures from Stage 03. Do not require the entire generation pipeline to run during adapter development.

## 2. Upstream verification gate

Pin a compatible Verifiers V1 and Prime-RL revision in the development lockfile and record exact versions, installation commands and licenses. Inspect the pinned code, not only tutorials, because lifecycle, configuration and environment server interfaces evolve.

The standalone Verifiers taskset scored reference actions 1 and no-op actions 0 on three published Atlas scenarios. Inspect AI and White Circle Halo reproduced all six scores and the assertion outcomes on the same revision. The three-runner pilot is available through `agws evaluate`. The P4 integration test now verifies resource release after a failed Gmail tool call and a deadline. The live Luna run exercised all three runners. The Python version requirement for the Prime-RL trainer remains open. [Live results](../stage-05-report.md) [Pilot configuration and results](../evaluation-pilot.md) · [Prime compatibility](../prime_integration.md)

References:
- [V1 tasksets](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/docs/tasksets.md), [local evaluation](https://github.com/PrimeIntellect-ai/verifiers/blob/5c808147cee124ef1b87dfe4b1b1985f1cff63fb/docs/getting_started.md).
- [Prime-RL configuration](https://github.com/PrimeIntellect-ai/prime-rl/blob/main/docs/configuration.md), [Prime-RL](https://github.com/PrimeIntellect-ai/prime-rl).

Before adapter implementation, run the smallest upstream taskset and reproduce a documented local eval. Determine:

- How taskset configuration and entry points are discovered; how typed task data is serialized and transported to workers.
- How per-episode setup, tool registration/calls, final state capture, reward evaluation and teardown are ordered; what happens on timeouts and failures.
- Whether the V1 Toolset or MCP mechanisms preserve the names and schemas from `tools.json` for both provider tools and registered business tools. Verify the same approved operations are callable through the selected harness.
- Which harness/runtime combinations support the required tools. Do not assume all harnesses support MCP or that Docker is mandatory.
- How Prime-RL's orchestrator consumes a V1 taskset, launches workers and obtains scored episodes under the chosen compatible revisions.
- How a remote or isolated worker receives bundle assets without exposing private evaluator data to the agent. Local worker support is the required target; remote portability is not presumed.

Write `docs/prime_integration.md` with confirmed interfaces, source paths, commands, limitations and decisions. If the necessary V1 lifecycle is unsupported, record the blocker and stop; do not add heuristic fallbacks or switch to legacy V0.

## 3. Package boundary

```text
agent-world-studio/
  src/agent_world_studio/          # reusable runtime, verification and generation
  environments/
    agent_world_studio_taskset/
      pyproject.toml
      README.md
      agent_world_studio_taskset/
        __init__.py                # verified taskset entry point
        taskset.py                 # config, discovery and task construction
        task.py                    # lifecycle and reward hooks if needed
        tools.py                   # Prime-specific tool exposure if needed
  configs/evaluation/
  configs/prime-rl/
  tests/integration/prime/
  outputs/                         # ignored; never package generated worlds into source
```

Create files only when the pinned API requires them. Add `agent-world-studio-taskset` as a separately installable workspace package. Its dependencies are the Agent World Studio runtime/verification package or extra, compatible provider adapter dependencies, and Verifiers V1. Prime-RL is a separate integration/development dependency; consumers running only evaluation must not install the trainer. The root generation package does not depend on Prime. Ensure the runtime import path works with generation extras and model credentials absent.

The adapter contains no application business rules, native seeding implementation, LLM generation prompts, or duplicated verifier logic. It loads the bundle and translates between Prime's interfaces and the existing runtime.

## 4. Data flow and lifecycle

```text
Prime configuration → Agent World Studio taskset loads immutable bundle index
       → select scenario → create unique rollout identity
       → worker opens isolated SQLite and provider state for the scenario
       → expose approved named tools and schemas to the selected harness
       → Prime agent loop calls tools → Agent World Studio routes and executes
       → privileged capture of final inspection state → Agent World Studio verifier
       → map deterministic score and diagnostics to Prime trace
       → close owned resources (also on failures)
```

A taskset may be loaded once and used by concurrent workers. Task data must be serializable and immutable, carrying a stable scenario ID, bundle revision and public prompt plus only the private references necessary for trusted execution. Do not put live sessions or secrets into task data. Task identity must distinguish changed content; use stable IDs and content hashes as supported by the pinned API.

Use the shared runtime and MCP server implementation. Allocate one working SQLite database and one isolated provider session per episode. Prefer a per-episode server instance when the harness supports it. A shared process must bind each call to its rollout. Retries start from clean state and use distinct attempt IDs. Inspect final state before closing both stores. Use bounded timeouts and clean up on setup, agent, verification, and cancellation failures.

Expose only approved business operations. The solver must not receive raw private manifest, verifier, reference solution, privileged inspection endpoint, provider administration credentials or host filesystem access. If the chosen harness exposes shell/filesystem execution, mount only agent-visible assets and use the verified isolation mechanism. Trusted taskset/evaluator process accesses private data separately. Do not claim isolation from a shell-enabled solver until tested.

## 5. User-facing evaluation configuration

The workspace package exposes `agent-world-studio-taskset` with an `env.taskset.world_path` setting for the published bundle. The checked-in example selects one scenario by its native Prime ID and runs a local `null` harness on the `subprocess` runtime. Relative bundle paths resolve from the evaluator's working directory. [Atlas TOML](../../configs/evaluation/atlas.toml) · [Local fixture and live settings](../../environments/agent_world_studio_taskset/README.md)

```bash
uv run --locked --package agent-world-studio-taskset vf-run @ configs/evaluation/atlas.toml --dry-run
uv run --locked --package agent-world-studio-taskset vf-run @ configs/evaluation/atlas.toml
```

Resolve `world_path` against a documented location at load time. Prefer a bundle path or content-addressed asset identifier that can be resolved in each trusted worker. Never rely on the generation working directory or blindly send a client-only local path to remote workers. Select tasks with Prime's native selection support; do not reimplement filtering when the pinned framework provides it. For P3, hold the bundle revision, scenario set, scoring and limits fixed across the two evaluation configs. Store Prime-native traces and config plus recorded Agent World Studio bundle/provider versions. Keep credentials in environment variables and use local results by default.

## 6. Prime-RL rollout compatibility

Reuse the same taskset package. Do not implement a second Prime-RL-specific environment or a custom RL loop. Use the pinned Prime-RL source configuration and environment worker lifecycle. For current documented configuration, a training source conceptually looks like:

```toml
[[orchestrator.train.source]]
name = "agent-world-studio-train-fixture"
env.taskset.id = "agent-world-studio-taskset"
env.taskset.world_path = "outputs/bundles/atlas_logistics-v1"
env.agent.harness.id = "<verified-harness-id>"
env.agent.runtime.type = "<verified-runtime-type>"
```

This is an illustrative fragment, not a complete runnable training configuration. Use actual pinned configuration fields and ensure a compatible environment worker can resolve the bundle. Select a tiny task subset and validate the complete Prime-RL config with its documented dry-run. Then exercise the actual trainer-side rollout/environment path (with a deterministic or real small-model fixture as supported) and obtain at least one completed episode with the expected scalar reward and trace/episode record. A config dry-run alone is not proof of rollout compatibility. Document the exact command and evidence. Keep optimization, checkpointing and GPU-scale training outside the required scope. If hardware or an upstream limitation prevents the smoke run, explicitly mark Prime-RL rollout compatibility unverified even if standalone eval passes.

## 7. Checkpoints and acceptance criteria

| Checkpoint | Deliverable | Evidence |
|---|---|---|
| P0 | Pinned upstream compatibility report and minimal upstream smoke run | Actual commands, source/API links, working taskset and tool lifecycle evidence. |
| P1 | Installable `agent-world-studio-taskset`, bundle loader and typed configuration | Task discovery and selection work; wrong path, incompatible bundle and corrupt assets fail clearly. |
| P2 | Per-rollout setup, tool bridge, reward and teardown | The harness exposes the approved named tools and schemas. Known-good behavior scores 1, wrong or no-op behavior scores 0, and the trace agrees with the standalone verifier. |
| P3 | Local Prime V1 evaluation, two agent/model configs | Same immutable scenario IDs evaluated; saved traces and scores; no generation dependencies. |
| P4 | Concurrency and failure tests | At least two simultaneous episodes on same scenario isolated; cleanup proven for timeout and tool failure; no private data accessible. |
| P5 | Prime-RL configuration and rollout smoke test | Config validates and actual trainer-side path produces a scored episode, or explicit blocking reason recorded. |

Required exit evidence: install taskset into a clean evaluation environment; run on at least three validated scenarios; check both successful and unsuccessful scoring with a controlled fixture; repeat same scenario concurrently; record model/harness and bundle versions; run a fresh session with the generator disabled; verify no shared mutable state or hidden answer leakage. Provide one working eval configuration and one alternate model/harness configuration plus the trainer-side smoke configuration and results. Two real model runs are preferred; deterministic fixture testing is mandatory even when live inference budget is unavailable. Distinguish tested from untested configurations.

## 8. Non-goals and handoff

No agent-loop implementation, generation during rollout, hosted environment publication, custom RL optimizer, large GPU training, or benchmark quality claims. No universal agent compatibility claims. Stage 05 consumes the reusable taskset and proven runtime, then connects generation CLI, packaging and evaluation into a documented end-to-end workflow.
