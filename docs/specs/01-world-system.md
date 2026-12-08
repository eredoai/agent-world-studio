# Stage 01 — Business World System

Build a reusable business world with a business schema, one existing application simulator, and an approved tool catalog. The bundle can open isolated sessions without an LLM. Stage 03 creates the scenario records. See the [spec index](README.md) for the full pipeline.

## Inputs and output

Supply one workflow TOML file with a business brief, provider mappings, model settings, and a generation checkpoint. Choose an output directory or use `outputs/worlds/<world_id>/`. Use one external simulator provider per world, with email, messaging, and CRM where supported. Agent World Studio owns its business-record store. Start implementation at [W0](#w0-provider-feasibility).

```text
Business description + provider catalog → company, domain model, and services
  → initialize provider session → verify approved business and provider tools
  → validate and save the world
```

The Atlas Logistics example produces this bundle.

```text
outputs/worlds/atlas_logistics/
  manifest.json
  company.json
  domain_model.json
  domain_tools.jsonl
  services.json
  provider_config.json
  tools.json
  validation_report.json
```

The adapter handles app startup when a session opens. W0 uses a small hand-written fixture to test reads, writes, and reset. Stage 03 saves concrete business records and provider-native payloads in each scenario's `seed_data/`.

## Orchestration

After validating the TOML, the pipeline discovers a provider that can supply the required apps. It then starts company generation and any requested domain schema generation concurrently. Service planning uses the company and the discovered catalog. The runtime verifies both branches before publishing the world.

```mermaid
flowchart LR
    A[Validate TOML] --> B[Discover apps and tool schemas]
    B --> C[Generate company profile]
    B --> D[Generate domain schema]
    B --> E[Plan services and select apps]
    C --> E
    E --> F[Build seed schema and verify provider session]
    D --> G[Build SQLite schema]
    D --> H[Generate and validate business tools]
    F --> I[Verify combined tool catalog and publish world]
    G --> I
    H --> I
```

Discovery provides tool argument schemas. The adapter builds the native seed schema for the resolved app set. The `services` checkpoint saves this contract with the company and service plan. The `domain-model` checkpoint also generates the business schema and checks that SQLite can create its tables. The `domain-tools` checkpoint saves registered business tool definitions. The `runtime` checkpoint saves the combined catalog and checks it in a fresh session.

## Configuration

Use Python with uv, Pydantic, the standard TOML parser, the standard `sqlite3` module, and pytest. The `agent-world-studio` distribution provides the `agws` command.

### `business`

Only `name` and `description` are required. Validate the input as a `BusinessSpec` and reject invalid counts. Optional policies have unique IDs and full rule text. Save optional `scale` values with the company as scenario sizing guidance for Stage 03.

List application categories in `business.applications.required` and `business.applications.preferred`. Set concrete provider and app choices under `application_mapping`.

Use the optional `entities` list to name the business entities the world must include. Each item is a name or an inline table such as `{ orders = "Each order belongs to a customer." }`. Reject duplicate names and malformed entries. Inline descriptions guide generation. Use `#` for notes that only humans need to read.

Entities are read-only by default. Describe any permitted direct text edits in the entity description. The model translates those rules into `writable_fields` in `domain_model.json`. Review the saved permissions to confirm that the model interpreted the brief correctly.

[Atlas Logistics example](../../configs/examples/atlas.toml)

### `providers` and `application_mapping`

List providers by ID under `providers`. Each entry defaults to `enabled = true` and an empty `config`. The adapter validates its own `config`. Under `application_mapping`, map a category to a `provider` and `app`.

Register implemented adapters explicitly and discover their available apps before service planning. After resolving explicit mappings, each required category must have its own app on a single provider. Among eligible providers, select the one that can supply the most distinct requested apps. Multiple categories mapped to Gmail count once. Fail on unresolved ambiguity and warn about unavailable preferred capabilities.

### `generation`

Each entry under `generation.models` specifies `model`, `base_url`, `api_key_env`, and `temperature`. World generation supports overrides for `company`, `services`, `domain_model`, and `domain_tools`. Each operation uses its own entry if provided and uses `default` otherwise.

Set `api_key_env` to the name of the environment variable that holds the credential.

### `run`

Set `run.until` to `services` to save the company and service plan, `domain-model` to add the verified schema, `domain-tools` to add the validated tool definitions, or `runtime` to add the verified tool catalog.

For `generate-world`, set `run.output` to a fresh directory or use the default `outputs/worlds/<world_id>/`. Relative world output paths resolve from the working directory. The CLI's `--output` takes precedence. The world manifest records the digest of the validated generation settings under `input_hashes["world_config"]`. For `generate` or `generate-scenarios`, set the top-level `bundle` path relative to the workflow TOML. Evaluation opens that same bundle.

## World bundle contracts

Use JSON or JSONL, with provider-native binary files where required. Validate and version each artifact through its own envelope or the manifest. The examples describe the proposed bundle format.

### `company.json`

Structured generation defines the company, departments, roles, and business processes. Check unique IDs and department references. Preserve explicit business requirements. Copy supplied policy IDs and text unchanged. A hand-written synthetic world fixture can define its policies here directly.

```json
{
  "company_id": "atlas_logistics",
  "name": "Atlas Logistics",
  "departments": [
    {"id": "finance", "name": "Finance", "roles": ["accountant"],
     "responsibilities": ["invoice processing"]}
  ],
  "business_processes": [
    {"id": "invoice_processing", "departments": ["finance"],
     "description": "Generate and reconcile customer invoices."}
  ],
  "policies": [
    {"id": "refund_approval",
     "text": "Obtain manager approval before promising a refund to a customer."}
  ],
  "scale": {"employees": 10, "customers": 20, "historical_days": 90, "events": 20}
}
```

### `domain_model.json`

The generation LLM uses the business brief and any entity descriptions to propose fields and relationships. The result must include every entity named in `business.entities`. When the list is omitted, infer entities from the brief. Stage 03 supplies the actual records, such as the customer ID on an order. `domain_model.json` defines Agent World Studio-owned entities. Provider-native initialization formats stay in `services.json`.

```json
{
  "entities": {
    "customers": {
      "fields": {
        "name": {"type": "string", "required": true},
        "email": {"type": "string", "required": true}
      }
    },
    "products": {
      "fields": {
        "name": {"type": "string", "required": true}
      }
    },
    "orders": {
      "fields": {
        "customer_id": {"type": "reference", "target": "customers", "required": true},
        "status": {"type": "enum", "values": ["paid", "shipped", "cancelled"], "required": true},
        "note": {"type": "string", "required": false}
      }
    },
    "order_lines": {
      "fields": {
        "order_id": {"type": "reference", "target": "orders", "required": true},
        "product_id": {"type": "reference", "target": "products", "required": true}
      }
    }
  },
  "writable_fields": {"orders": ["note"]}
}
```

The domain model validates names, field types, and reference targets. The Python schema builder opens a fresh in-memory SQLite database and creates one strict table per entity with a reserved string `id` primary key. It enables foreign-key enforcement and indexes each reference field. A many-to-many relationship can use its own entity with two references. Trusted code builds SQL from validated declarations and binds record values as parameters.

### `domain_tools.jsonl`

The generation LLM proposes named tools by selecting an existing operation, entity, and field subset. Use one definition per line. These examples reuse the same hand-written handlers as other worlds.

```jsonl
{"id":"orders.get","operation":"get","entity":"orders","read_fields":["id","customer_id","status"]}
{"id":"orders.search","operation":"search","entity":"orders","filter_fields":["customer_id"],"read_fields":["id","customer_id","status"]}
{"id":"orders.update_note","operation":"update","entity":"orders","write_fields":["note"],"read_fields":["id","note"]}
```

The registry allows `get` and `search` on declared domain fields and reads the `id` primary key. It allows `update` on text fields listed in the saved domain model's `writable_fields`. The generated update tools together cover every approved field. Each tool definition can narrow that access. A status transition or refund requires a hand-written handler that enforces the business rules.

The registry derives argument and result schemas from the operation and selected fields. A get takes `id` and returns a record. A search takes a `filters` object and returns matching `records` ordered by ID. Each supplied filter is an equality condition. An empty `filters` object matches every row. Format 2 searches return 25 records by default and accept `limit` from 1 to 100. Pass the returned `next_after_id` as `after_id` with the same filters to fetch the next page. A null `next_after_id` marks the end. Format 1 worlds use their saved search contracts. An update takes `id` and a `changes` object and returns the updated record. Reads return the selected projection, and the runtime binds call arguments as SQL parameters.

A create operation takes a typed `values` object, assigns a new record ID and returns the selected fields. The operator's entity description must authorize creation. The saved model's `creatable_fields` allowlist must cover every required input field. SQLite checks field types and references before accepting the row. Creating a row and editing an existing row have separate permissions.

### `services.json`

The LLM proposes business capabilities and relationships using the available catalog. The resolver selects actual apps, attaches native seed contracts from the adapter, and validates the service graph.

```json
{
  "services": [
    {
      "id": "company_email",
      "category": "email",
      "provider": "automationbench",
      "app": "gmail",
      "purpose": "Customer communication",
      "seed_schema": {
        "type": "object",
        "properties": {"messages": {"type": "array", "items": {"type": "object"}}},
        "required": ["messages"]
      }
    },
    {
      "id": "company_chat",
      "category": "team_messaging",
      "provider": "automationbench",
      "app": "slack",
      "purpose": "Internal coordination",
      "seed_schema": {
        "type": "object",
        "properties": {"channels": {"type": "array", "items": {"type": "object"}}},
        "required": ["channels"]
      }
    }
  ],
  "relationships": [
    {"source": "company_email", "target": "company_chat",
     "description": "Internal discussions reference customer emails."}
  ]
}
```

The inline schemas illustrate the shape of the artifact. W0 establishes the actual initialization format. Use top-level `provider_seed_schema` for the shared contract when one native payload covers multiple apps. If no machine-readable schema is available, the adapter documents the native seed format and provides a tested validator. The adapter validates the payload in every case. Seed schemas describe initialization inputs. Tool argument schemas live in `tools.json`.

### `tools.json`

Save the approved catalog after initializing a provider session. Include tools discovered through provider adapters and named business tools registered from `domain_tools.jsonl`. Check that the runtime exposes the approved IDs and schemas. Stage 02 binds plans to this catalog, and later sessions reject incompatible drift.

```json
{
  "tools": [
    {"id": "company_email.search", "source": "provider", "service_id": "company_email",
     "native_name": "search_messages", "description": "Search emails",
     "parameters": {"type": "object", "properties": {
       "query": {"type": "string"}}, "required": ["query"]}},
    {"id": "orders.get", "source": "domain", "entity": "orders",
     "description": "Find an order by ID",
     "parameters": {"type": "object", "properties": {
       "id": {"type": "string"}}, "required": ["id"]},
     "returns": {"type": "object", "properties": {
       "id": {"type": "string"}, "customer_id": {"type": "string"},
       "status": {"type": "string", "enum": ["paid", "shipped", "cancelled"]}},
       "required": ["id", "customer_id", "status"]}}
  ]
}
```

Generated provider tool IDs use the service ID followed by the native tool name. A hand-authored catalog can choose a subset and set provider tool aliases. The runtime checks approved tool schemas against the tools available in the session. A tool's return schema describes its successful result. Provider return schemas may be omitted when unavailable.

### Manifest and validation

`manifest.json` records kind `world`, format version, world ID and content revision, input and artifact hashes, pinned runtime and provider versions, generator, model and prompt versions, sanitized generation settings, and runtime validation status. Use bundle-relative paths and store resolved provider settings in `provider_config.json`. The content revision hashes the generated artifacts, excluding `validation_report.json`, so validating a world does not change its revision. The generator also writes `run_status.json` beside the bundle with the run state, stage, timestamps, and errors. It is not part of the artifact hashes or the revision. The loader checks that the runtime status in the manifest agrees with `validation_report.json`.

Permission review is separate from runtime validation. Review the domain write permissions and available operations in `domain_model.json` and `tools.json`. Run `agws approve-permissions --world <path> --revision <world_revision>` to record that review for a world with runtime status `passed`. The manifest records `reviewed_permissions_revision` for the exact content reviewed. Later stages require runtime validation and permission review for the revision they reference.

Validate the domain model, provider configuration, and tool definitions. Check that the runtime can create the SQLite schema and open a provider session. Use fixtures to check record integrity, cross-app references, and isolation before generating scenarios. Write status (`passed`, `failed`, `skipped`, or `unverified`), evidence, errors, and warnings to `validation_report.json`. Publish only when all required checks pass. Stage 03 checks the actual scenario data and verifies policy outcomes when a task requires them.

## Provider and runtime contracts

Adapters discover apps and own simulator configuration, state, seeding, tool execution, and cleanup. Only adapters import simulator internals. One session can contain several apps on the same external provider. Choose in-process, HTTP, MCP, or an isolated process or container based on the verified provider.

The illustrative interfaces below use shared types supplied by the core.

```python
from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel


class ProviderCapabilities(BaseModel):
    custom_seeding: bool = False
    tool_execution: bool = False
    state_inspection: bool = False
    reset: bool = False
    session_isolation: bool = False


class AppSpec(BaseModel):
    app_id: str
    provider: str
    name: str
    description: str
    categories: list[str]
    capabilities: ProviderCapabilities
    seed_schema: dict | None = None
    tools: list[ToolSpec]


class AppProvider(Protocol):
    def list_apps(self) -> list[AppSpec]: ...

    def create(
        self, config: ProviderConfig, services: list[ServiceSpec], seed: dict[str, Any]
    ) -> ProviderSession: ...


class ProviderSession(Protocol):
    def tools(self) -> list[ToolSpec]: ...
    def execute(self, tool: str, args: dict) -> ToolResult: ...
    def state(self) -> dict: ...
    def reset(self) -> None: ...
    def close(self) -> None: ...
```

- `ProviderConfig` contains common settings and adapter-specific options. `create()` validates the seed and starts an isolated session. If setup fails, release resources it created.
- `execute()` returns a successful payload or a structured error. `state()` returns data for inspection. Its format can differ from the seed payload.
- `reset()` restores the initial observable state. Compare results with allowance for provider-assigned IDs and volatile metadata. Invalidate and close the session if reset fails. `close()` is safe after failures and releases only resources the session owns.

A selected provider must support custom seeding, tool execution, inspection, reset, and isolation for the apps used in the world. Verify capabilities at the app or session level. Add optional interfaces such as snapshots when a concrete integration needs them.

`WorldDefinition` holds the immutable bundle. `WorldSession` owns one working SQLite database for Agent World Studio business records and one isolated `ProviderSession` for live application state. Opening a world directly creates empty business tables and lets the adapter start the apps from the saved provider configuration. Opening a scenario also loads its saved rows and app payloads. Reset recreates both stores from the same initial inputs. If either reset fails, close the session and discard its working state. Each store is authoritative for the records its tools manage. Cross-system changes require explicit tool calls or a reviewed handler.

Use one hand-written `runtime/server.py` across worlds. MCP `tools/list` exposes the approved names, descriptions, `inputSchema`, and any available `outputSchema`. `tools/call` delegates to `WorldSession.execute`, which checks the catalog and dispatches to the provider adapter or the business handler. Use the same session API for Python callers. Keep seeding, reset, inspection, raw SQL, and grading on the trusted side. Share the server code across rollouts and allocate state separately for each one.

### CLI and Python SDK

`load_world()` checks the manifest format, artifact hashes, and provider revision. Opening a session checks the approved tool schemas and requires only the runtime and installed provider.

```bash
uv run agws providers list
uv run agws apps list
uv run agws apps inspect gmail --provider automationbench
uv run --locked --extra generation --extra automationbench agws generate-world \
  --config configs/examples/atlas.toml
```

To generate the logistics world with env0, install the `env0` extra and pass its example. [env0 example](../../configs/examples/logistics.env0.toml)

```bash
uv run --locked --extra generation --extra env0 agws generate-world \
  --config configs/examples/logistics.env0.toml --output outputs/worlds/atlas_logistics_env0
```

```bash
uv run --extra automationbench --extra runtime \
  python -m agent_world_studio.runtime.server --world outputs/worlds/atlas_logistics
```

```python
from agent_world_studio import load_world

world = load_world("outputs/worlds/atlas_logistics")
with world.open_session() as session:
    print([tool.id for tool in session.tools()])
    observed_state = session.state()  # Privileged inspection
    session.reset()
```

## LLM generation

Each operation selects its package's shared `system.md` and its own Jinja2 user template in code. `llm/rendering.py` reads installed resources and renders the user prompt with validated context and an output schema. Pass both prompts to `llm/client.py` through a provider-neutral structured-output interface such as `generate(system_prompt, user_prompt, response_model)`.

Give tool generation the saved domain model and the supported operations. Validate definitions before registering tools. Pass only relevant company context and provider capabilities to service planning.

Validate output structure, references, and applicable semantic constraints. Allow bounded repair, such as two attempts, then report remaining errors. Write artifacts atomically, keep intermediate artifacts and diagnostics for inspection, and record prompt revisions without persisting credentials. Reproducible initialization comes from reusing saved seed data.

## Repository layout

Create folders and resources as their checkpoints are implemented. Stage 01 builds `generation/world/`. The other generation packages are shown to make prompt ownership explicit.

```text
agent-world-studio/
  pyproject.toml
  uv.lock
  configs/
    examples/{atlas,logistics.env0,retail}.toml
  src/agent_world_studio/
    config.py
    models.py
    cli.py
    pipeline.py
    app_providers/
    generation/
      world/
        __init__.py
        company.py
        services.py
        domain_model.py
        domain_tools.py
        prompts/
          system.md
          company.jinja2
          services.jinja2
          domain_model.jinja2
          domain_tools.jinja2
      tasks/                     # Stage 02
        prompts/
          system.md
          families.jinja2
          plans.jinja2
      state/                     # Stage 03
        prompts/
          system.md
          ...                    # User templates for state generation
      verifiers/                 # Stage 03
        prompts/
          system.md
          ...                    # User templates for verifier generation
    llm/
      client.py
      rendering.py
    population/
    validation/
    runtime/
      server.py
      session.py
      domain_store.py
      domain_tools.py
  tests/{unit,providers,integration,fixtures}/
  docs/
  outputs/worlds/                # Ignored
```

## Implementation and acceptance

### W0. Provider feasibility

Start here. Test [AutomationBench](https://github.com/zapier/AutomationBench) first. Inspect its source, pin the revision, and review its license and dependencies. Verify app discovery and the actual seeding and tool interfaces. Prefer public interfaces. Isolate any necessary upstream patch and document why.

Write a standalone proof of concept using a hand-written native fixture. Use email and messaging where supported, plus CRM if available. Seed custom records without relying on original benchmark tasks. Read and write through real tools, inspect the mutation, reset to baseline, and verify that writes in one of two sessions stay in that session.

Save the runnable proof, fixture, exact revision, and license findings. Record commands, verified capabilities, and failure evidence in `docs/provider_integration.md` and `docs/provider_capabilities.md`. Add a provider-specific startup artifact to the world bundle only if W0 demonstrates that the adapter needs saved state to open the apps. If required behavior fails, record the mismatch and test the next viable candidate before proceeding.

### W1–W8. Build and verify

| Gate | Deliverable and observable pass condition |
|---|---|
| W1 · Config and contracts | Add the uv project, models, TOML loaders, and sample configs. Round-trip valid artifacts and reject invalid configs and unsupported versions without importing a simulator. |
| W2 · First provider adapter | Add the adapter and regression tests for W0 behaviors. A provider-neutral caller can discover, seed, and use it. Reject invalid native seeds and clean up owned resources on failure. |
| W3 · Company and services | Add the client, renderer, prompt resources, `company.json`, and `services.json`. Run mocked and live smoke tests. Two business seeds yield distinct valid plans using real app capabilities. Missing required capabilities fail clearly. |
| W4 · Domain schema | Generate `domain_model.json` and create SQLite tables through the hand-written builder. Verify that named entities are preserved and that generation works with the list omitted. A manual fixture proves valid references work and invalid references and duplicate IDs fail. |
| W5 · Business tools | Validate `domain_tools.jsonl`, register named tools, and derive typed input and output schemas. From a hand-written fixture, read an order and update an allowed field. Reject unknown operations and unauthorized fields. |
| W6 · Runtime and catalog | Save and verify `tools.json` from an initialized session. Serve business and provider tools through the shared MCP server. Use fixtures to exercise reads, writes, inspection, reset, isolation of both stores, and cleanup on failure. Check that agents see only approved tools. |
| W7 · First-provider milestone | Produce validated world bundles for two domains on one provider. Smoke-test the CLI and SDK with configured models and a custom output path. In a fresh process without the generation client, load a bundle and use its tools. Stage 02 can start from a validated world at this gate. |
| W8 · Portability gate | Verify [env0](https://github.com/benchflow-ai/env0) or another viable candidate with the W0 checks. Use the same behavioral tests and common runtime contracts on both providers. Generate a world from an equivalent business seed where required capabilities overlap. Record any blocker and mark portability incomplete if the second provider fails. |

Use fixed LLM responses for deterministic generation tests and real simulators for provider integration tests. Mark tests that need external processes or containers. Keep a small manually authored world under `tests/fixtures/worlds/` and the generated examples under the ignored output directory. Report commands, versions, artifact revisions, test results, and limits for W7 and W8 separately. Full Stage 01 acceptance includes portability evidence.

[W7 first-provider validation report](../w7-world-validation.md)

[W8 provider portability report](../provider_integration.md)
