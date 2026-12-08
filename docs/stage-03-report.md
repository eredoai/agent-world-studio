# Scenario generation and offline scoring

The Atlas Logistics run uses the permission-reviewed world at revision `de28882f23bb139e572f8e567a2aea38556640cf0d6e9bf5c5880abec8b8bc17` and the ten accepted plans at revision `28b97bfbf98643c076a760bdcfd527170095d90c03618096a1de51464315ff22`. Both the state generator and the verifier’s negative-example generator use `gpt-5.6-luna` at `http://127.0.0.1:18001/v1`, temperature 0.2, seed 42 and two requested variants per plan. The local server supplies no token counts. [Task planning report](stage-02-report.md)

## Published release

**17 of 20 attempted scenarios passed** across all 10 plans and all 5 families. The original live generation accepted 18. Two proposals exhausted their repairs, one for defining an order date twice and one for supplying an invalid customer name. Offline review excluded one additional case for an overdue invoice with a future due date. Each rejection names the candidate and the failed check. [Validation report](../outputs/stage-03-review/bundles/atlas_logistics/validation_report.json)

| Family | Published scenarios |
|---|---:|
| Gmail evidence to order delivery notes | 3 |
| Existing-thread customer status reply | 4 |
| Invoice-status email | 3 |
| Slack evidence to customer email | 4 |
| Slack evidence to shipment notes | 3 |

Every reference solution scored **1**. All 51 negative replays scored **0**, covering no action, an incorrect outcome, and an unrelated mutation for each case. The 68 replays produced 560 individual assertion results. The 14 conditional scenarios exercised seven matching and seven alternative branches. Six plans have both branches represented. The final bundle revision is `acc1dd83af6b97f38421e8ae848f58a6b66aca698ec7158ca260eef9143232db`. It records the original live bundle revision `1c5f8d04a7420694fe60b6f607f9278cfe144b1d75afd03c55287abd8f0644a2` as its source. [Final manifest](../outputs/stage-03-review/bundles/atlas_logistics/manifest.json)

## What runs

| Checkpoint | Implementation and evidence |
|---|---|
| S0–S1. Seed the business database and applications | The materializer resolves required business relationships, samples declared dates and amounts in Python and binds evidence to the native Gmail or Slack record. The reference driver reads evidence through the task’s allowed tools. [Materialization](../src/agent_world_studio/generation/state) |
| S2. Score an agent action | Each required assertion reports its expectation, observation and pass status. Replays open fresh SQLite and simulator sessions and compare both stores. The unrelated-mutation case must achieve the intended outcome and fail the preservation check. [Scoring and replay](../src/agent_world_studio/verification) |
| S3. Generate executable cases | The compiler binds verifier arguments to actual seeded rows and threads, renders a public instruction, and keeps the verifier and reference solution private. The real MCP client test covers discovery, dispatch, private data and thread-scoped reply. [Replay integration tests](../tests/integration/test_scenario_replay.py) |
| S4. Evaluate Data Designer | Both backends produced two valid rows on one family. The default remains the Python materializer. Data Designer requires its own dependency environment. [Comparison and reproducer](data-designer-evaluation.md) |
| S5. Load portable bundles | The loader checks file membership, hashes, runtime and provider revisions, plan bindings, policy evidence and replay reports. The runtime recreates each session from saved assets. [Bundle loader](../src/agent_world_studio/runtime/bundle.py) |

## Replay a saved run

```sh
bundle=outputs/stage-03-review/bundles/atlas_logistics
env -u GENERATION_API_KEY uv run --locked --extra automationbench agws validate --bundle "$bundle"
uv run --locked --extra dashboard agws dashboard --root outputs/stage-03-review
```

The dashboard’s **Environment data** view shows the seeded records and their bindings. The **Verifiers** view shows the private assertion parameters, replay evidence and reference actions. A solver receives the rendered instruction and works through the scenario-scoped MCP server.

To repeat the offline review, add the `overdue_due_before_today` chronology rule from the README to the Atlas workflow TOML and choose a fresh destination. [Atlas chronology example](../README.md#generate-task-plans-and-runnable-scenarios)

```sh
env -u GENERATION_API_KEY uv run --locked --extra automationbench agws revalidate-scenarios \
  --bundle outputs/stage-03-review/diagnostics/atlas_live_generation \
  --config configs/examples/atlas.toml \
  --output outputs/bundles/atlas-reviewed-repeat
```

### Release checks

A clean installation of the built wheel with the runtime and AutomationBench extras reloaded the relocated bundle outside the checkout. With the generation credential removed, model-generation imports blocked, and outbound connections blocked in the validation process, the CLI validated all ten plans and replayed all seventeen scenarios. A separate stdio MCP client completed the tightly scoped Gmail reply and received an unknown-tool error for a direct call to Gmail new-message composition. The source world and task-plan manifests retained their original hashes.

The complete development suite passed all **115 tests** with both providers installed. Ruff lint, format checks and lockfile verification passed. The dashboard AppTest opened all seventeen instructions, displayed the three seed views per case, and inspected all sixty-eight replay groups. The 171 hashed assets and the manifest were identical before and after dashboard inspection.

## Semantic validation

An earlier live attempt was stopped during its twelfth candidate. Eleven candidates had passed mechanical replay when manual review found that an invoice’s Gmail evidence said “issued” while its business record said “draft.” The partial attempt and its cancellation report are preserved under `outputs/stage-03-review/diagnostics/atlas_before_branch_binding/`.

Conditional scenarios now establish the branch before generating correspondence. A generated row must honor the specified value. Status references in messages use a binding to the materialized row. The saved scenario records the condition, actual value and selected source for author inspection. A Gmail message tied to a record with a populated `email` field uses that address as the sender. An original-thread reply checks the recipient and thread against that seeded message.

The Atlas review config declares `overdue_due_before_today` for the reviewed schema. When an invoice has status `overdue`, its `due_date` must precede the simulator’s UTC date. In `invoice_status_email_value_001-v001`, the invoice was due on April 3, 2025 while the clock read March 14. In `invoice_status_email_value_002-v002`, the invoice was due on December 26, 2024 and the clock read February 3, 2025. The first violates the rule and the second satisfies it. The offline publication pass keeps the source bundle’s provenance and reports each rejected candidate.

### Scoring limits

The current compiler can score an approved text-field update, a new Gmail message, or an AutomationBench reply in an existing thread. An authored `reply_in_original_thread` policy is rendered verbatim and scored against the original message. A request for free-text policy judgment, a read-only answer without an evaluator, or an unsupported simulator action produces a capability gap. Arithmetic and chronology are checked only for the typed relationships declared for a scenario.
