# Architecture decisions

Studio generates a business world once so that different agents can attempt the same task from the same starting state. The handoff between generation and evaluation is a published bundle. With the matching Studio runtime and simulator installed, a worker can move the bundle to another directory, open a scenario, and score actions without a generation model.

## What each stage owns

| Artifact | What the next stage can rely on |
| --- | --- |
| World | A company and its policies, a business schema, selected apps with native seed contracts, and a named tool catalog checked in a running session. |
| Task plans | Families describe workflows. Each accepted plan binds symbolic roles, readable inputs, allowed tools and expected writes to that exact world revision. Static validation checks feasibility. Concrete records and replay evidence come from scenario generation. |
| Evaluation bundle | Copies of the world and plans, plus each accepted scenario’s instruction, initial business rows, native app seed, private verifier, reference actions and replay results. The manifest records file hashes and runtime, provider and input revisions. |

The CLI and SDK use the same stages. The workflow TOML’s top-level `output_dir` resolves relative to that file. It contains the reusable `world/`, `task_plans/`, portable `bundles/<name>/` and individual `eval/<run-id>/` results. Full generation keeps its config snapshot and status in `generation/`. Each generation stage creates fresh artifacts. A failed run can leave a directory behind. The published manifest identifies a completed bundle, and `validation_report.json` shows how many requested cases passed or were rejected. [Generation pipeline](../src/agent_world_studio/generation/run.py) · [Bundle publisher and loader](../src/agent_world_studio/runtime/bundle.py)

## World permissions and providers

The generation model proposes declarations. Studio builds SQLite tables with foreign keys and registers named tools against hand-written handlers. Business records are read-only by default. Creating a record and editing a field require separate permissions. `agws generate-world` verifies the catalog in a runtime session and saves the world for immediate use. Task planning checks that runtime validation passed. Plans and scenarios are bound to the world revision, which includes its permissions and tool contracts. [Domain tool registry](../src/agent_world_studio/runtime/domain_tools.py) · [World loading and revision checks](../src/agent_world_studio/runtime/world.py)

Each world uses the simulator named in `business.applications.provider`. The same table lists application categories. Each category can pin an app ID and is required unless marked `required = false`. For unpinned categories, the service planner chooses from the provider’s usable apps and their descriptions. With only a provider, the planner also chooses the categories. Teams using the same app share a service. Each rollout owns a fresh SQLite database for business records and an isolated provider session for app state. A reset restores both from their seeds. If either store fails to reset, the session closes. [Service selection](../src/agent_world_studio/generation/world/services.py) · [Session lifecycle](../src/agent_world_studio/runtime/session.py)

| Provider | Execution and planning limits |
| --- | --- |
| AutomationBench | Runs in process and commits app state after a successful action. Supports Gmail replies in the original thread. HubSpot and Google Sheets can appear in the world catalog even though the planner has no task operations for them. |
| env0 | Starts Gmail and Slack in separate processes on private Unix sockets per session. Its Gmail adapter can list, read and send messages. A task requiring a reply in the original Gmail thread needs AutomationBench. |

Provider tool discovery can omit return schemas. The planner uses operations whose arguments and returned fields it understands. When adding one, exercise the read or write against a real seeded provider. Runtime compatibility depends on the pinned Git revision or a matching wheel fingerprint. [Planner capabilities](../src/agent_world_studio/generation/tasks/capabilities.py) · [Provider tests](../tests/integration/test_task_plan_capabilities.py) · [Revision checks](../src/agent_world_studio/app_providers/revisions.py)

## Scenario generation and scoring

- **Tool access follows the plan.** `required_tool_ids` identifies the tools the workflow needs. `allowed_tool_ids` is the complete set the solver can discover or call, including optional lookups. A reply-only task can exclude new-message composition. To judge task diversity, use the planning report’s workflow signatures. Renaming roles or changing example values can leave the required reads, branches and writes identical. [Plan validation](../src/agent_world_studio/generation/tasks/validation.py)
- **Python materializes the starting state.** The model supplies descriptive content. Python binds IDs, relationships, dates and amounts to business rows and provider-native evidence. For behavior-directed plans, the model authors the shared business rows and dated communication threads. The materializer persists the baseline for the world revision, resolves references by identity, and combines it with each scenario’s additions. Each rollout opens its own working copy. Python is the supported backend. The Data Designer 1.1.0 experiment generated usable text, but its MCP 1.x dependency conflicts with Studio’s pinned MCP 2.2.0, and it still needed Studio’s materializer. [Materializer](../src/agent_world_studio/generation/state/__init__.py) · [Data Designer experiment](../examples/data_designer_spike.py)
- **Task plans define starting assumptions.** The planner records the relationships its goal depends on in `initial_state_checks`. A check can compare a named record field with a literal, another record field, or the simulated UTC day. A condition can limit it to one status. The materializer validates the sampled values, replay checks the initial records, and bundle loading verifies those assumptions against the saved seeds. [Planner examples](../src/agent_world_studio/generation/tasks/prompts/plans.jinja2) · [Initial-state checks](../src/agent_world_studio/initial_state.py)
- **The grader checks the requested outcome.** A scenario earns 1 when every assertion passes. For general behaviors, restricted SQL queries compare the attempt's snapshots, public tool results and final answer. An optional model judge assesses the written answer against a criterion and evidence selected from the starting state. The verifier also compares the stores outside declared mutation scopes. This supports tasks such as summarizing correspondence, updating one record, or linking two writes via a newly created ID. [General verifier contract](../src/agent_world_studio/general_tasks.py) · [Scoring](../src/agent_world_studio/verification/general.py)
- **Replays check each published grader.** Each control opens its own seeded session. The reference must score 1, and an empty attempt and a plausible wrong outcome must score 0. The family planner and the specialized Sales behaviors also exercise an unrelated mutation. The specialized search grader tests two more replies, one in an older matching thread and one in a newer unrelated thread. [Replay checks](../src/agent_world_studio/verification/replay.py)

## Evaluation boundaries

The runner owns the agent loop. Studio records successful calls and their public results in the attempt's session and grades that trace, its snapshots and its final answer before teardown. The solver receives the instruction and allowed tools. The bundle directory, dashboard, reference actions, private assertions and provider administration belong on the evaluator side. The scripted model reads reference actions and serves as a positive control. [Episode lifecycle](../src/agent_world_studio/runtime/episode.py)

| Backend | Integration constraint |
| --- | --- |
| Prime Verifiers V1 | The `null` harness on the `subprocess` runtime receives a scenario-scoped MCP endpoint. The model endpoint must support streaming Chat Completions and the exact tool names, including dots. |
| Inspect AI | The `generate` solver calls tools bound to its episode. The native scorer records Studio’s score and assertion outcomes. |
| Halo | The `native-tool-use` harness runs in a separate Python 3.12 environment. A private pipe connects it to the Python 3.13+ Studio worker that executes tools and grades the episode. |

The local Prime-RL rollout was verified with Prime-RL commit `1d67a81c959d197d376b9567b54de4ddc6288ac6` and Verifiers 0.5.0. The Python 3.12 orchestrator and worker both import the taskset. Dispatch sends task data, so each host must be able to open the published bundle and the Studio interpreter named by `env.taskset.studio_python`. The smoke test covers local dispatch and rewards. GPU training and remote worker placement are unverified. [Trainer configuration](../configs/evaluation/prime-rl-smoke.toml) · [Rollout smoke test](../tests/integration/prime/trainer_smoke.py)

To compare runners, reuse the same bundle revision and scenario IDs. Regenerating with the same seed can still produce different model output. Record the harness, turn limit and deadline because runners count turns differently. A completed no-op has a valid score of 0. A model request failure or episode timeout fails the run and leaves diagnostics outside the bundle. [Evaluation dispatcher](../src/agent_world_studio/evaluation/run.py)

## Related work

Agent World Model synthesizes database-backed tool environments and task verifiers for agent training. WorkArena evaluates browser agents on ServiceNow tasks. Studio builds from a configurable business brief and pairs its business records with seeded app simulators. [Agent World Model paper](https://proceedings.mlr.press/v306/wang26jh.html) · [WorkArena paper](https://arxiv.org/abs/2403.07718)
