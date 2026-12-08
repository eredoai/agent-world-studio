# Luna generation and live evaluation

This run uses the staged Atlas Logistics workflow, the AutomationBench simulator, Luna 6 for generation and Luna 5.6 as the evaluated agent. All paths below are relative to the checkout. Generated artifacts and native traces live under the local output directory.

## Generation and validation

| Stage | Evidence |
|---|---|
| World | `gpt-6-luna` generated the company, service bindings, domain and tool definitions. The runtime validated the saved catalog. The reviewed revision is `717baeefa9e8d1b6db58874952e0dd657d3309df5e5c63e57a3e406fe7348932`. The only writable business field is `orders.delivery_notes`. [World manifest](../outputs/luna-live/worlds/atlas/manifest.json) · [Permission review](../outputs/luna-live/permissions.json) |
| Task plans | Three plans passed across three distinct workflows. The validator rejected two duplicate workflow proposals before accepting the third family’s plan. [Plan validation](../outputs/luna-live/task-plans/atlas/validation_report.json) |
| Scenarios | All six requested variants passed. Each reference scored 1. The no-op, wrong-outcome and unrelated-mutation controls each scored 0 for every scenario. A fresh offline validation replayed all six scenarios. [Bundle manifest](../outputs/luna-live/bundles/atlas/manifest.json) · [Offline validation](../outputs/luna-live/validate-bundle.json) |

The six scenarios form a live integration sample. The Stage 03 release gate calls for at least ten accepted scenarios. The previous Stage 03 publication contains seventeen. [Stage 03 report](stage-03-report.md)

## Reproduce the generation

For the recorded settings, set `generation.models.default.model` to `gpt-6-luna`, `tasks.families` to 3, `tasks.plans_per_family` to 1, and `scenarios.variants_per_plan` to 2 in the Atlas workflow TOML. Start the local generation endpoint and export `GENERATION_API_KEY`. Review the generated permissions before task planning. [Original generation settings](../outputs/luna-live/world.yaml) · [Atlas workflow](../configs/examples/atlas.toml) · [Endpoint setup](../README.md#generate-a-world)

```sh
workspace=$(mktemp -d)
config=configs/examples/atlas.toml
agws_run() { uv run --locked --all-packages --all-extras agws "$@"; }

agws_run generate-world --config "$config" --output "$workspace/worlds/atlas"
# Review the generated domain and tool catalog before approving this revision.
agws_run approve-permissions --world "$workspace/worlds/atlas" --revision "<reviewed-world-revision>"
agws_run generate-tasks --world "$workspace/worlds/atlas" --config "$config" --output "$workspace/task-plans/atlas"
agws_run validate-tasks --world "$workspace/worlds/atlas" --plans "$workspace/task-plans/atlas"
agws_run generate-scenarios --world "$workspace/worlds/atlas" --plans "$workspace/task-plans/atlas" \
  --config "$config" --output "$workspace/bundles/atlas"
agws_run validate --bundle "$workspace/bundles/atlas"
```

Generation can produce different scenario IDs on another run. Pass the new bundle to `agws evaluate --bundle` and omit scenario selection to run every published case. Each native runner uses the same Studio grader and a separate seeded session for each attempt. [Evaluation configuration and local Luna transport](evaluation-pilot.md)

## Live scores

All three native runners evaluated `gpt-5.6-luna` on all six published scenarios at revision `15bc2aa17763189e3c53c49c725ed9c19b2233b086c223306bba0d19a8f7d15f`. For every completed episode, the native trace’s tool calls were replayed in a fresh Studio session. All 18 binary scores and every per-assertion verdict matched the saved run. [Trace replay audit](../outputs/luna-live/trace-replay.json)

| Backend | Harness | Passed | Assistant turns | Tool calls |
|---|---|---:|---:|---:|
| [Prime Verifiers V1](../outputs/luna-live/evaluations/verifiers-v1-dt2c3s6n/results.json) | `null` | 6/6 | 18 | 18 |
| [Inspect AI](../outputs/luna-live/evaluations/inspect-ai-44ypytts/results.json) | `generate` | 6/6 | 18 | 18 |
| [White Circle Halo](../outputs/luna-live/evaluations/halo-f3d1gd8c/results.json) | `native-tool-use` | 4/6 | 36 | 22 |

On `invoice_billing_reply_001-v002`, Luna sent four matching replies in Halo. On `shipment_customer_reply_001-v001`, it sent two and reached the turn limit. Both tasks require exactly one reply. Each failed the sent-email count and unrelated-state assertions. The Halo traces contain empty assistant turns followed by the harness’s recovery instruction. [Native Halo trajectories](../outputs/luna-live/evaluations/halo-f3d1gd8c/halo.jsonl)

Every run allowed 12 assistant turns. Inspect finished under the original five-minute deadline. The first Prime attempt suffered HTTP 504s from the loopback adapter’s 120-second inference timeout. The first Halo attempt exceeded the five-minute episode deadline. Both saved failure artifacts. Prime and Halo completed after removing the adapter timeout, limiting model concurrency to two, and allowing 20 minutes per scenario with one episode per runner at a time. The table reports completed evaluation runs. This six-scenario sample uses a CLI-to-Chat-Completions model transport and different wall-clock limits. [First settings](../outputs/luna-live/eval-first-attempt.toml) · [Final settings](../outputs/luna-live/eval.toml)

To score the saved bundle again, sync the separate Halo environment and start the Luna endpoint in another terminal. In the Atlas workflow’s `[evaluation]` table, set `model` to `gpt-5.6-luna`, `base_url` to `http://127.0.0.1:18733/v1`, `max_turns` to 12, `timeout_seconds` to 1200, and `max_concurrency` to 1.

```sh
uv sync --locked --python 3.12 --project environments/agent_world_studio_halo
uv run --locked --all-packages --extra inspect python examples/luna_eval_endpoint.py \
  --codex ./codex_server/codex-alt --port 18733 --max-concurrency 2
```

```sh
for backend in verifiers-v1 inspect-ai halo; do
  uv run --locked --all-packages --extra inspect agws evaluate \
    --config configs/examples/atlas.toml --bundle outputs/luna-live/bundles/atlas --backend "$backend"
done
```

The dashboard’s **Evaluations** page lists the backend, harness, model, revision and number of scenarios passed. Select a run for individual assertion results and native artifacts. The scenario page links back to runs on its exact revision. Runs with infrastructure errors retain their failed status separately from completed episodes scored zero. [Open this revision in the local dashboard](http://127.0.0.1:8501/evaluations?revision=15bc2aa17763189e3c53c49c725ed9c19b2233b086c223306bba0d19a8f7d15f)

## Checks

The full workspace suite passed 123 tests. Ruff formatting and lint passed, and all three wheels built. The served dashboard matched all 18 saved scores and linked each scenario to the evaluated revision. The P4 cleanup test verified that an induced Gmail lookup failure followed by a deadline released the provider session, SQLite connection and MCP listener. [Suite output](../outputs/luna-live/suite-final.log) · [Cleanup test](../tests/integration/prime/test_studio_evaluation.py)

## Scope

The live run exercised the independent commands. In an offline retail case, the unified SDK reproduced the staged bundle manifest, including the reference and three negative replays. The installed `agws generate` command also published the retail case against a loopback fixture. Ending input at the review prompt preserved the world for separate approval. Ctrl+C during world generation, permission review, task planning and scenario generation returned exit code 130 in each case and preserved the stage diagnostics. In a separate local run the Python 3.12 Prime-RL training worker returned six expected rewards through the Python 3.13 Studio bridge. [Integration test](../tests/integration/test_world_services.py) · [Stage 05 specification](specs/05-end-to-end.md) · [Trainer compatibility](prime_integration.md#prime-rl-compatibility-decision)
