# Future directions

## Separate task generation from evaluation

Studio owns the world, task definitions, isolated episodes, tool execution, verification, rewards and reporting. Harnesses own model inference, sampling, rollout counts, turn limits, evaluation concurrency and metrics such as pass@k. The training framework owns optimization and distributed execution.

### Migration order

1. **Decouple the CLI.** Generation already works without `[evaluation]`. [Local evaluation](src/agent_world_studio/evaluation/config.py) still requires that table, and [publication](src/agent_world_studio/cli.py) reads its backend. Let `agws evaluate` run a local smoke test from a bundle and explicit runner arguments. Use `--backend` to select packaged adapters. Keep published `eval.py` usable independently of the author's TOML.
2. **Move run settings.** Put solver settings and rollout controls in native harness examples. Pass the semantic judge explicitly to the trusted evaluator and record its identity. Keep generation models, authoring checks and generation concurrency in Studio. Document migration for existing configs, then remove `[evaluation]` from generation templates and update the CLI, scripted fixtures and guides together.
3. **Keep adapters small.** Give Prime Verifiers, Inspect and Halo one or two runnable examples each. Use the [episode API](docs/workflows.md#connect-your-own-runner) to open a fresh session per attempt, expose scoped tools and return the same Studio grade. Keep references, grader queries and judge evidence private.
4. **Record multiple attempts.** Extend [run recording](src/agent_world_studio/evaluation/recording.py) so repeated attempts at the same scenario cannot overwrite one another. Bind each attempt to the run, company, bundle and runtime revisions, scenario and attempt ID. Preserve timestamps, status, trace, score and separate solver and judge usage. Keep interrupted attempts unscored and missing costs unknown.
5. **Keep both dashboards useful.** Accept live adapter events and import completed native runs into the same record format. Show individual rollouts, per-task and run totals, and harness-reported metrics. Check for duplicates on resume or import. Keep existing single-attempt runs readable.

Verify the migration by generating and publishing without `[evaluation]`, moving the bundle, and running the same task twice through each adapter. Check that the CLI and dashboards agree on outcomes and usage, including an interrupted attempt. Compare live and imported results for the same run.

## Training data and quality

- **NVIDIA Data Designer.** Assess whether it fills any gaps in Studio’s synthetic data generation workflow.
- **SFT and RL.** Replay vetted demonstrations and export public instructions, tool definitions, resolved calls, actual responses and final answers for supervised fine-tuning. Reuse the executable environments and verifiers for reinforcement learning. Check that demonstrations use discoverable facts and that equivalent solutions earn the same reward.
- **Dataset splits.** Keep `halo-evals` held out for validation. Add configurable train, validation and test manifests. Group related variants by company, plan, workflow and shared records. Record seeds and check for overlap across worlds and batches. Reserve unseen companies and workflows for generalization tests.
- **Independent review.** Add an optional model configuration for [blind assessment](docs/workflows.md#review-a-scenario-independently). Save the assessment before revealing the reference and grader. Separately sample executions using only solver-visible information. Investigate hidden lookup keys, inaccessible evidence and ambiguous policies before rejecting a task as impossible.
- **Grading audits.** Track deterministic, mixed and semantic checks. Use [blind human labels](docs/attempt-review.md) to measure false accepts and rejects by behavior. Include valid alternatives, missing outcomes, duplicate requests and unrelated writes. Report operational failures separately.
- **Difficulty.** Add configurable targets based on information sources, dependent operations, search space, distractors, conditional decisions, arithmetic and cross-app work. [Calibrate against held-out solver attempts](docs/difficulty.md) before using labels to balance a dataset.
- **Departments and custom behaviors.** Expand shared workflows across departments. Test the same custom behavior under different roles, including who can request, approve and settle an adjustment and what each role can see.

## Generation and runtime costs

- Profile population and verifier prompts as business histories and plan counts grow. Measure the contribution of repeated company data, tool schemas, plans and snapshots. Compare smaller inputs against full-state replay, including aggregate queries and distractors.
- Profile provider state copies, trace storage and eager loading of selected scenarios. Preserve isolation, reset behavior and complete publication checks. Compare cost per accepted case, latency and peak memory on [repeatable workloads](tests/fixtures/replay_baseline/README.md).

## Explore mcpfs

Try mounting a generated benchmark’s MCP tools with mcpfs so a shell agent can discover and run them as commands. Compare task completion and tool-call errors with native tool calling on the same scenarios. [mcpfs repository](https://github.com/openai/mcpfs)

## Task diversity experiment

Measure how much behavior-guided planning improves diversity within a world and whether similarity filtering adds further gains. Test three arms with a target of 100 published scenarios per world and seed.

| Arm | Generation and selection |
| --- | --- |
| Baseline | Use the current planner and its existing acceptance rules. |
| Behavior-guided | Set coverage targets for how the agent finds evidence and what it must do with it. For example, evidence can come from a supplied ID or a search, and the task can require acting, asking for clarification, or escalating. Fill each target in generation order using scenarios that pass replay. |
| Behavior-guided with embedding and tool-call comparison | Use the same coverage targets. Skip a candidate if an accepted scenario with the same behavior has both high task-instruction embedding similarity and the same normalized reference tool-call signature. Build the signature from the ordered tool operations and argument roles, with concrete values like message IDs removed. |

Measure coverage, duplicates, difficulty and cost per accepted scenario across batches. In a follow-up experiment, apply embedding filtering alone to the baseline to isolate its effect.
