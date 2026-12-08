# Agent World Studio

Agent World Studio turns business briefs into reusable environments for evaluating agents. A world bundles a business schema, simulated apps, and tools that agents can call over MCP.

## Try the example

Install `uv` and run these commands from the repository root. The project uses Python 3.13 and requires SQLite 3.37 or newer for the world runtime.

```sh
uv run --locked --extra dashboard agws dashboard --root tests/fixtures/worlds
```

Open the URL printed in the terminal and select Atlas Logistics.

## Generate a world

Set `generation.models.default.model` and `generation.models.default.base_url` for an OpenAI-compatible endpoint that supports Chat Completions JSON mode. Export the endpoint's API key as `GENERATION_API_KEY`. [Atlas Logistics config](configs/examples/example.toml)

Each world uses one provider and one service ID per resolved app. Teams that share Gmail use the same mail service. Optional `timeout_seconds` on a generation model controls the HTTP timeout and defaults to 60. The client retries HTTP 429, 502, 503 and 504 up to twice.

```sh
# Any nonempty value works with the local example server.
export GENERATION_API_KEY=local-test
uv run --locked --extra generation --extra automationbench agws generate-world \
  --config configs/examples/example.toml
```

The TOML sets the generation checkpoint in `run.until`. The Atlas Logistics example writes a runtime bundle to `outputs/worlds/atlas_logistics/`. Use `--output` with a fresh path to rerun generation. To inspect generated worlds, start the dashboard with `--root outputs` and open `http://127.0.0.1:8501`. Use `--port` to select a different local port. The dashboard serves its templates, stylesheet, and HTMX locally.

Configure your MCP client to launch this stdio command with the repository root as its working directory.

```sh
uv run --locked --extra automationbench --extra runtime \
  python -m agent_world_studio.runtime.server --world outputs/worlds/atlas_logistics
```

## Generate task plans and runnable scenarios

Generate a complete evaluation bundle from the Atlas workflow TOML.

```sh
uv run --locked --extra generation --extra automationbench agws generate \
  --config configs/examples/example.toml
```

By default, `agws generate` automatically approves the runtime-validated world's permissions and continues through task planning and scenario generation. To pause for review, pass `--review-permissions` or set `review_permissions = true` under `[run]`. The prompt shows the domain permissions, tool catalog, and world revision. Enter the displayed revision to continue, or press Enter to save the world for separate review. Use `--no-review-permissions` to override a configured pause for one run.

The Python SDK's `generate(config=...)` follows the same TOML setting. Pass `review_permissions=True` or `False` to override it, or supply a callback that receives the world path and revision. Return that revision to continue or `None` to stop for separate review.

The root `bundle` setting gives the publication path relative to the TOML. For Atlas this is `outputs/bundles/atlas/`. The sibling `atlas.run/` directory holds the input snapshot (`config.toml`), world, task plans, and `generation_status.json`. Use a fresh destination for each generation run.

To run the stages separately, use a world generated through the `runtime` checkpoint. Inspect its domain write permissions and tool catalog in the dashboard, then approve that revision. The earlier Atlas example writes the world used by these commands.

```sh
world=outputs/worlds/atlas_logistics
plans=outputs/task-plans/atlas
bundle=outputs/bundles/atlas
config=configs/examples/example.toml

uv run --locked --extra automationbench agws approve-permissions \
  --world "$world" --revision "<revision-you-reviewed>"
uv run --locked --extra automationbench --extra generation agws generate-tasks \
  --world "$world" --config "$config" --output "$plans"
uv run --locked --extra automationbench agws validate-tasks \
  --world "$world" --plans "$plans"
uv run --locked --extra automationbench --extra generation agws generate-scenarios \
  --world "$world" --plans "$plans" --config "$config"
uv run --locked --extra automationbench agws validate --bundle "$bundle"
uv run --locked --extra dashboard agws dashboard --root outputs
```

Use a fresh output directory for each generation attempt. The validation report preserves rejected candidates and their reasons. A task plan binds symbolic roles, tools, and outcomes to its reviewed world. Scenario generation creates concrete business rows and native application seeds, then runs the reference solution and negative cases in independent sessions. Validation of a saved bundle replays the cases with the generation endpoint disabled.

Set `tasks.max_concurrency` to propose plans for multiple families at once. Each family sees its earlier accepted plans. If two families propose the same workflow for their first plan, the generator accepts the first in seeded family order and asks the other for a replacement. Set `scenarios.max_concurrency` to generate and replay multiple independent variants at once. Both settings default to one.

The world catalog sets the available operations. Each plan saves `required_tool_ids` for its workflow and `allowed_tool_ids` for the complete set the agent may call. For example, the reviewed Atlas world has 79 tools. Its tightly scoped customer reply task exposes Gmail message lookup, Gmail reply, and order lookup. A direct call to Gmail's new-message operation returns an unknown-tool error in that session.

The example configurations use `gpt-5.6-luna` at `http://127.0.0.1:18001/v1` with temperature 0.2 and seed 42. Run `export GENERATION_API_KEY=local-test` for this local server. On the development machine, restart the local endpoint from the repository root with the following command. Other installations can use their own OpenAI-compatible endpoint.

```sh
uv run python codex_server/server.py --host 127.0.0.1 --port 18001
```

`generation.seed` controls task sampling and scenario identifiers. Model output can vary between runs. The same workflow TOML accepts the following generation targets.

```toml
[tasks]
families = 5
plans_per_family = 2

[scenarios]
variants_per_plan = 2
backend = "python"
```

A reviewed schema can also declare time-based requirements. For an Atlas world with `invoices.status` and `invoices.due_date`, the following rule requires every overdue invoice to have a due date before the simulated UTC day.

```toml
[[scenarios.chronology]]
id = "overdue_due_before_today"
entity = "invoices"
when = { field = "status", equals = "overdue" }
date_field = "due_date"
relation = "before_clock_date"
```

The default field format is `date` (`YYYY-MM-DD`). For a timezone-aware ISO timestamp field, set `format = "datetime"` on the rule. Its UTC calendar day must precede the scenario's UTC day. To apply additional rules to an existing bundle, replay it into a fresh output directory. This operation uses the saved cases and records which ones qualify.

```sh
uv run --locked --extra automationbench agws revalidate-scenarios \
  --bundle "$bundle" --config "$config" --output outputs/bundles/atlas-reviewed
```

Open **Worlds** and select a revision to see its related task plans and scenario bundles. Within **Scenarios**, switch between **Instruction**, **Initial state**, and **Verifier replays**. Copy the URL to reopen the selected scenario or replay. **Evaluations** shows model, backend, harness and scores by bundle revision. Open a run to see each assertion and native trace. **Activity** shows generation progress, and **Artifacts** lets you search, preview, and download saved files. This local dashboard is a trusted author view. Give a solver the MCP stdio interface and rendered instruction. The bundle directory contains private scoring and solution data.

A task can update business text fields, create authorized records, send Gmail messages, post to Slack, and reply in a supported Gmail or Slack thread. A single workflow can require several writes and use a condition or decimal arithmetic on readable fields. Each required outcome has its own assertion. Every accepted scenario passes the reference trajectory and fails the no-op, wrong-outcome and unrelated-mutation trajectories.

The generated task-plan `validation_report.json` identifies configured apps with no supported task operation, including CRM and spreadsheets, and lists available services that no accepted task uses. [World permissions and providers](docs/architecture.md#world-permissions-and-providers)

New fact-sharing email tasks accept the exact answer on its own, optionally surrounded by a greeting and a conventional sign-off on separate lines. For example, `Hi Maya,`, the answer, and `Best regards,` followed by a signature can each occupy their own lines. Additional explanations or conflicting answers fail. Explicit exact-copy tasks and saved plans without a `body_match` setting require the original body verbatim.

`business.scale.employees`, `customers`, and `events` size a background shared by every scenario from the same world revision. The bundle saves the roster and history in `background.json`. Business tables named `employees` or `customers`, and tables with that explicit `population_role`, receive the corresponding rows. Selected Slack workspaces get staff, and selected AutomationBench HubSpot instances get customer contacts. Gmail and Slack receive historical messages in addition to each task's evidence. Worlds without a matching table or app still retain the roster for author inspection. Each rollout opens an isolated copy of its starting state.

To serve one scenario from a relocated bundle, choose an ID from its manifest:

```sh
uv run --locked --extra automationbench --extra runtime \
  python -m agent_world_studio.runtime.server --bundle "$bundle" --scenario "<scenario-id>"
```

The server supplies the rendered task as MCP instructions and advertises the task's allowed tools. Direct calls to an excluded tool fail. Each session starts from the same saved scenario seed.

Single-scenario serving checks the shared world, task plans, collection report and selected scenario against the manifest. Use `agws validate --bundle` to verify the entire inventory and replay every scenario.

The Python SDK also exports the async `generate_world`, `generate_tasks`, and `generate_scenarios` functions. A trusted caller can inspect and score an episode without a model:

```python
from agent_world_studio import load_bundle, verify

bundle = load_bundle("outputs/bundles/atlas")
scenario_id = bundle.manifest.scenario_ids[0]
scenario = bundle.scenario(scenario_id)
with bundle.open_session(scenario_id) as session:
    initial = session.state()
    # Agent calls go through session.execute(tool_id, args).
    outcome = verify(scenario=scenario, initial=initial, final=session.state())
    print(outcome.score)
```

## Evaluate a published bundle

Use the same TOML you passed to `agws generate`. Set the model under test and its endpoint in `[evaluation]`. To run the Atlas example with the default `scripted` model, start its reference endpoint in a separate terminal. [Atlas workflow](configs/examples/example.toml)

```sh
uv run --locked --all-packages python tests/integration/prime/scripted_model.py configs/examples/example.toml
```

Both commands below score every scenario in the published bundle, using its saved starting state and grading rules.

```sh
uv run --locked --all-packages --extra inspect agws evaluate --config configs/examples/example.toml
uv run --locked --all-packages --extra inspect agws evaluate --config configs/examples/example.toml --backend inspect-ai
```

Set `evaluation.scenario_ids` for a saved subset or pass `--scenario-id ID` for a one-off selection. Repeat the flag to select several cases. To evaluate an existing bundle elsewhere, pass `--bundle PATH`. Each run records the bundle revision and selected IDs. [Native Prime quickstart](environments/agent_world_studio_taskset/README.md)

## Development

Install the commit hooks once, then run the local checks as needed.

```sh
uv run --locked pre-commit install
uv run --locked ruff format --check src environments tests
uv run --locked ruff check src environments tests
uv run --locked --extra generation --extra dashboard pytest -m 'not provider'
uv run --locked --all-packages --all-extras pytest
```

The hooks format staged Python and check for unused imports and undefined names. If Ruff reformats a file, review and re-stage it before retrying the commit. [GitHub Actions workflow](.github/workflows/python-checks.yml)

For the decisions behind world permissions, scenario generation, replay and runner compatibility, see the [architecture guide](docs/architecture.md).
