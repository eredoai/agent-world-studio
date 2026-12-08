# Stage 03 — Task-Conditioned State and Verification

**Project:** Agent World Studio | **Prerequisites:** Stages 01 and 02 | **Output:** Validated executable scenarios and deterministic scores, without Prime

## 1. Objective

Convert task plans into runnable evaluation scenarios. Generate the initial business rows and provider-native payloads against the saved world schema, bind references, and compile task-specific verifiers. Replay a valid solution and failing cases before publication.

Keep the world bundle immutable during materialization. Record infeasible tasks and their blockers in the scenario generation `validation_report.json`.

A scenario is one task instruction + immutable world revision + concrete initial state + private verifier. A task family can yield many scenarios. A rollout is one execution of a scenario; its live state is never shared or written back into the bundle.

## 2. Architecture and ownership

```text
World bundle + Task-plan bundle
    → Select task plan and scenario parameters
    → Generate canonical business rows and events
    → Bind identities and build compatible provider-native payloads
    → Seed fresh SQLite and provider state and inspect both stores
    → Render task instruction + compile verifier using actual facts
    → Execute reference and negative cases in fresh sessions
    → Validate and publish scenario bundle
```

Reuse Stage 01's `domain_model.json`, company policies, provider configuration, and approved `tools.json` without editing the world. The shared runtime manages Agent World Studio records in SQLite. Provider adapters initialize and inspect their own application state. Stage 03 stores scenario facts such as approval evidence in the state owned by the corresponding tool.

The verifier is our infrastructure; Prime will later consume its score. State preparation and final scoring remain provider-neutral at the common contract level, with small provider-specific inspection adapters where necessary.

## 3. State generation

### 3.1 Materialization strategy

Generate and validate concrete rows against the pinned domain model. This is where the actual relationships are assigned. For example, an order row sets `customer_id` to the ID of a generated customer. Store rows in JSONL per entity. Use fixed Python code to build and populate the SQLite database, with foreign-key checks enabled. Stage 01 owns the table definitions and indexes.

Build complete provider-native payloads using the seed contracts in `services.json`. Include any accounts, channels, or other records the adapter needs to load the scenario. The adapter validates the payload and handles app startup. A provider-supported snapshot or typed delta is optional when its behavior has been verified. SQLite is used for Agent World Studio's business records. Each simulator keeps its own storage.

Bind canonical records to provider IDs by service and resource type. If the provider assigns IDs during setup, create prerequisites first, capture their actual IDs, and resolve dependent records and verifier references in that session. Persist only stable mappings in the bundle. Reject unresolved references.

### 3.2 Scenario parameter and semantic plan

The background roster and history derive from the saved world revision. Positive `scale.employees`, `scale.customers`, and `scale.events` set the number of background entries. Task-specific people, evidence and distractors are additional. Generated bundles save the canonical people, event times, participants and shared business rows in `background.json`. Required foreign keys have stable targets, including cycles. Historical messages precede the earliest possible scenario clock. Revalidation retains the original background.

Use `population_role` to bind a custom table such as `clients` to the customer roster. Generated people supply their ID, name and email wherever the schema declares those fields. Use the entity's `population_defaults` for attributes that need a domain-specific value, such as `currency: USD`. Remaining required fields receive synthetic values of their declared types.

Example private plan (illustrative; actual types are validated against available capabilities):

```json
{
  "scenario_id": "billing_dispute_001-v002",
  "task_plan_id": "billing_dispute_001",
  "parameters": {"approval_status": "pending", "distractor_events": 5},
  "roles": {"customer": "C17", "order": "O81"},
  "events_to_materialize": [
    {"type": "billing_dispute", "customer": "C17", "order": "O81", "amount_minor": 50000, "currency": "USD"},
    {"type": "approval_pending", "order": "O81"}
  ],
  "seed": 42
}
```

The associated seed includes rows like these, saved in separate entity files.

```jsonl
{"id":"C17","name":"Sam Lee","email":"sam@example.test"}
```

```jsonl
{"id":"O81","customer_id":"C17","status":"paid"}
```

Generate the facts once and use them to create the complaint email and approval discussion in the apps where the agent will look. Sample IDs, references, dates, amounts, and distractors in Python. Use the LLM for event proposals and selected text. Use the company's scale settings as scenario sizing guidance. An optional `models.state` override selects the model for this work. Check references, chronology, and consistency across the business rows and app records before replay.

### 3.3 Data Designer prototype (optional backend)

Keep the deterministic materializer as the baseline. A Data Designer row represents one scenario plan with parameters, role bindings, and semantic content. The Agent World Studio materializer converts it into validated business rows and provider-native payloads. The shared runtime owns execution and storage.

Test one family using the same world and comparable scenario count with the baseline and Data Designer. Evaluate generation time, model calls/tokens where measurable, accepted scenario rate, reproducible saved artifacts, code/maintenance complexity, distribution control and structural/parametric diversity. Verify SDK features against a pinned release, including structured outputs, dependencies and validation; do not assume it can natively enforce multi-table or cross-service consistency. Adopt the backend only if it demonstrably reduces implementation or operational cost without lowering correctness. Document the decision and limitations. Arbitrary LLM-generated Python plugins are out of scope.

Reference: [Data Designer](https://github.com/NVIDIA-NeMo/DataDesigner), [documentation](https://docs.nvidia.com/nemo/datadesigner/).

## 4. Concrete task and verifier contracts

`ScenarioSpec` binds a task plan to a specific world hash, state revision, and verifier revision. `TaskSpec` holds the rendered instruction, stable scenario/task ID, required tools, difficulty target, and optional constraints. Take its family ID from the enclosing family in `tasks.json`. Its agent-facing projection contains only allowed instructions and context. Keep the remaining fields private.

Resolve each referenced company policy from the pinned world revision. For each scored policy requirement, either include the saved rule in the task instruction or verify the agent can retrieve it using its exposed tools. A pending refund approval is scenario state. The rule requiring manager approval comes from the world.

Start with a small, tested assertion registry covering record presence, field equality, count, references, changed or unchanged scope, and ordering. Evaluate assertions against trusted inspection of the appropriate store. Use hand-written evaluators and accept declarative assertion parameters. For content checks, require structured fields or well-defined observable predicates. Unsupported intents are marked unverified and block publication.

Illustrative private verifier specification (not a native provider schema):

```json
{
  "format_version": 1,
  "assertions": [
    {"id": "response_sent", "type": "record_exists", "service_id": "company_email", "resource": "sent_message", "where": {"recipient_ref": "customer"}},
    {"id": "unrelated_preserved", "type": "unchanged", "service_id": "company_email", "scope_ref": "unrelated_messages"}
  ],
  "scoring": "all_required"
}
```

For the pending-approval example, verify that the sent response complies with the saved refund policy. If the available inspection data and assertion types cannot verify the response constraint, record it as unverified and reject the scored scenario. Bind symbolic refs through the materialized state and session map. Compare against the actual initial state when checking changes. Define allowed volatility explicitly (provider-generated timestamps or IDs, if necessary); never ignore substantive unexpected mutations. Initial success must not already hold for action-required tasks. Read-only tasks need an explicit, supported answer evaluator; they cannot be scored by unchanged state alone.

MVP score: 1 when every required assertion passes, 0 on genuine task failure. Record individual results and evidence. Distinguish invalid scenario, inspection/transport failure and agent failure. Do not silently convert infrastructure errors into normal zero rewards. Capture initial and final inspection data before cleanup. Evaluate private assertions outside agent access.

## 5. Output: portable evaluation bundle

```text
outputs/bundles/atlas_logistics-v1/
  manifest.json
  world/                         # Stage 01 bundle, immutable copy or content-addressed local asset
  task_plans/                    # Stage 02 artifact copy or provenance reference
  scenarios/
    billing_dispute_001-v002/
      scenario.json
      task.json
      seed_data/
        domain/                  # JSONL rows, one file per entity
          customers.jsonl
          orders.jsonl
        applications/            # Provider-native scenario payloads
        references.json          # Stable mappings, when needed
      verifier.json              # private
      validation_report.json
      reference_solution.json   # private, action sequence/expected observations
  validation_report.json
```

Include all required assets or provide versioned, integrity-checked references. Use bundle-relative paths for relocation. Record bundle kind, format version, world and task-plan revisions, scenario content hashes, and compatible runtime and provider versions. The runtime builds each working SQLite database from the saved model and rows. Keep database files, raw seeds, reference solutions, scoring assets, and credentials out of agent access.

## 6. Runtime and proposed interfaces

```python
scenario_id = "billing_dispute_001-v002"
bundle = load_bundle("outputs/bundles/atlas_logistics-v1", scenario_id=scenario_id)
with bundle.open_session(scenario_id) as session:
    initial = session.state()  # privileged
    # Agent or reference driver calls session.execute(...) using advertised tools.
    result = verify(
        scenario=bundle.scenario(scenario_id), initial=initial, final=session.state()
    )
```

The reference driver uses only the tool calls and observations available to the agent. A hand-written solution is acceptable for the first fixture. Replay every generated or derived action sequence in a fresh session and keep the reference privately. Each `open_session` creates a fresh SQLite database and isolated provider session and cleans up both on failure. Reset restores both from the same scenario seed.

Record creation requires one newly inserted row with the requested fields. Slack assertions require one new message with the requested text, channel and thread. Scoring removes each permitted change before comparing the remaining state with the baseline. A Slack reply permits the associated increment to the parent reply count. Distinct offsets on comparable dates from the same sampling group produce ordering assertions for the preserved fields.

For a Gmail reply task, the unrelated-mutation replay sends the required reply and then replies in a separate seeded thread. The thread check must still pass and the preservation check must fail.

If a valid solution requires a missing tool, inaccessible field, or unsupported mutation, report the capability gap and exclude the scenario from publication. Report invalid seed data and runtime errors separately. Stage 02 can replan around the approved tools. If we choose to expose an existing handler, publish and validate a new Stage 01 world revision and regenerate the affected plans. If we choose to support new behavior, add a reviewed handler before publishing that revision. Stage 03 uses the fixed catalog throughout replay.

```bash
uv run --locked --extra generation --extra automationbench agws generate-scenarios \
  --world outputs/worlds/atlas_logistics --plans outputs/task-plans/atlas_logistics-v1 \
  --config configs/examples/atlas.toml
uv run --locked --extra automationbench agws validate --bundle outputs/bundles/atlas
```

State generation lives in `generation/state/` and verifier generation in `generation/verifiers/`. Each package keeps a shared `prompts/system.md` and selects an operation-specific Jinja2 user template from its own `prompts/` directory when it calls the LLM. Both use the shared renderer and client. Scoring lives in `verification/`, and scenario loading and lifecycle live in `runtime/`. Reuse the world models and Stage 01 baseline validators.

## 7. Checkpoints and deliverables

| Checkpoint | Deliverable | Check |
|---|---|---|
| S0 | Hand-written business and app seeds, plus concrete verifier fixtures | Two independent sessions start with the same observable business and app state. The world and saved seeds stay unchanged. |
| S1 | Business and native materialization with reference binding | Required rows and app evidence exist in both live stores. Invalid foreign keys, unresolved native references, and unsupported requirements fail clearly. |
| S2 | Verifier interpreter and reference replay | Correct tool sequence scores 1, no-op/wrong action scores 0, unrelated mutation fails; infrastructure error remains distinct. |
| S3 | Automated task-to-state, final prompt and verifier construction | Each published scenario passes initial checks, reference replay, and negative cases with the pinned catalog. A scenario that requires a missing capability is reported and excluded. |
| S4 | Optional Data Designer spike and comparison | Runnable example and decision report, or documented blocker; baseline remains available. |
| S5 | Bundle loader, CLI, and release validation | Moved bundle reloads and scores offline with generation dependencies disabled. |

## 8. Exit gate

Generate at least ten accepted scenarios across at least three distinct families, including two variants of one family. Report attempted, failed, and accepted counts, capability gaps, and generation settings. Obtain approval before reducing the target. For each published scenario, validate business rows, provider seeds, references, and required initial conditions. Replay a successful solution, a no-op, and at least one relevant wrong outcome. Test prohibited side effects where relevant and record scores and observations. Test reset, parallel rollouts across both stores, private asset access, immutable inputs, relocation, and missing or incompatible assets. Reload and score without a generation LLM.

Do not proceed to Prime integration using unvalidated scenarios. Stage 04 receives an evaluation bundle and a Prime-independent runtime plus verifier with a reproducible score contract.
