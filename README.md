# Agent World Studio

Agent World Studio turns business briefs into reusable environments for evaluating agents. A world bundles a business schema, simulated apps, and tools that agents can call over MCP.

## Try the example

Install `uv` and run these commands from the repository root. The project uses Python 3.13 and requires SQLite 3.37 or newer for the world runtime.

```sh
uv run --locked --extra dashboard agws dashboard --root tests/fixtures/worlds
```

Open the URL printed in the terminal and select Atlas Logistics.

## Output layout

Set one top-level `output_dir` in the workflow TOML. Relative paths resolve from the TOML file and the default is `outputs/` beside it. The Atlas example uses `output_dir = "../../outputs/atlas"`.

```text
outputs/atlas/
  generation/              # Full-run config snapshot and status
  world/                   # Reusable, runtime-validated world
  task_plans/              # Task plans for that world
  bundles/<bundle-name>/   # Portable scenarios, world, plans, and verifiers
  eval/<run-id>/           # Scores, run configuration, and backend traces
```

## Generate a world

Set `generation.models.default.model` and `generation.models.default.base_url` for an OpenAI-compatible endpoint that supports Chat Completions JSON mode. Export the endpoint's API key as `GENERATION_API_KEY`. [Atlas Logistics config](configs/examples/example.toml)

Use HTTPS for generation and evaluation endpoints that receive an API key. Local servers on `localhost` or a loopback IP address can use HTTP.

Select `"automationbench"` or `"env0"` in `[business.applications]`. With only `provider`, the generator chooses both the categories and the apps. Add a category to require it by default. Omit `app` to let the generator choose an app for that category.

```toml
[business.applications]
provider = "automationbench"
email = { app = "gmail" }                   # Require Gmail for email.
team_messaging = { required = true }        # Require messaging and let the generator choose the app.
crm = { app = "hubspot", required = false } # Use HubSpot if CRM is included.
```

Optional `timeout_seconds` on a generation model controls the HTTP timeout and defaults to 60. The client retries HTTP 429, 502, 503 and 504 up to twice.

```sh
# Any nonempty value works with the local example server.
export GENERATION_API_KEY=local-test
uv run --locked --extra generation --extra automationbench agws generate-world \
  --config configs/examples/example.toml
```

`agws generate-world` builds the world and verifies its tool catalog in a runtime session. The Atlas Logistics example saves the world to `outputs/atlas/world/`. Use `--output` with a fresh path to rerun generation. To inspect generated worlds, start the dashboard with `--root outputs` and open `http://127.0.0.1:8501`. Use `--port` to select a different local port. The dashboard serves its templates, stylesheet, and HTMX locally.

Generation commands show a colored row with a spinner and elapsed time for each active operation. Each completed stage prints a brief summary. World generation counts entities, services, and tools by source. Task planning counts accepted plans, families, and rejected proposals. Scenario generation counts published scenarios, rejected variants, and passed replays. Redirecting stderr gives plain-text summaries and a list of active operations every ten seconds. The final JSON result goes to stdout.

Configure your MCP client to launch this stdio command with the repository root as its working directory.

```sh
uv run --locked --extra automationbench --extra runtime \
  python -m agent_world_studio.runtime.server --world outputs/atlas/world
```

## Generate task plans and runnable scenarios

To generate a world, its task plans, and a bundle together, start with a fresh output root. If you already generated the world, continue with the individual stages below.

```sh
uv run --locked --extra generation --extra automationbench agws generate \
  --config configs/examples/example.toml
```

`agws generate` and the Python SDK's `generate(config=...)` generate a runtime-validated world, plan its tasks, and publish the scenario bundle in one run.

Both the full CLI run and the individual generation commands show each task plan proposal and retry by plan ID. For each scenario variant, they report initial state generation, verifier and reference solution construction, replay, and saving. The full run ends with bundle publication.

The full run publishes to `bundles/default/` and stores its config snapshot and status in `generation/`. Use `agws generate --output PATH` to choose a fresh root for another full run.

The individual stages find their inputs under the same root. Between stages you can inspect the world’s write permissions in `world/domain_model.json`, its tools in `world/tools.json`, and the plans in `task_plans/tasks.json`.

```sh
world=outputs/atlas/world
plans=outputs/atlas/task_plans
bundle=outputs/atlas/bundles/default
config=configs/examples/example.toml

uv run --locked --extra automationbench --extra generation agws generate-tasks \
  --config "$config"
uv run --locked --extra automationbench agws validate-tasks \
  --world "$world" --plans "$plans"
uv run --locked --extra automationbench --extra generation agws generate-scenarios \
  --config "$config"
uv run --locked --extra automationbench agws validate --bundle "$bundle"
uv run --locked --extra dashboard agws dashboard --root outputs
```

To publish another bundle from the same world and plans, run `agws generate-scenarios --config "$config" --bundle-name experiment`. This creates `bundles/experiment/`. To use a different set of plans, generate them with `generate-tasks --output PATH` and select them with `generate-scenarios --plans PATH`. Each generation command requires a fresh destination for the artifacts it creates.

The validation report preserves rejected candidates and their reasons. A task plan binds symbolic roles, tools, and outcomes to the exact world revision used for planning. Scenario generation creates concrete business rows and native application seeds, then runs the reference solution and negative cases in independent sessions. Validation of a saved bundle replays the cases with the generation endpoint disabled.

Set `tasks.max_concurrency` to propose plans for multiple families at once. Each family sees its earlier accepted plans. If two families propose the same workflow for their first plan, the generator accepts the first in seeded family order and asks the other for a replacement. Set `scenarios.max_concurrency` to generate and replay multiple independent variants at once. Both settings default to one.

The world catalog sets the available operations. Each plan saves `required_tool_ids` for its workflow and `allowed_tool_ids` for the complete set the agent may call. For example, the Atlas example world has 79 tools. Its tightly scoped customer reply task exposes Gmail message lookup, Gmail reply, and order lookup. A direct call to Gmail's new-message operation returns an unknown-tool error in that session.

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

The Sales workflow selects `direct_lookup`, `calculate` and `search` under `[tasks.behaviors]`. Its first bundle builds a reusable company database and 40 dated communications. To generate other behaviors, enable catalog entries such as `summarize` or `reconcile`, or supply your own Markdown guidance and examples. The generator authors the scenario data, private success checks and replay attempts. Each solver starts from an isolated copy of the published scenario. [Sales config](configs/sales.toml) · [Behavior selection and artifacts](docs/workflows.md#generate-task-plans)

Task plans can record starting assumptions in `initial_state_checks` in `tasks.json`. An overdue-invoice follow-up can require a past due date. A vehicle booking can require that the parcel’s weight fits within the vehicle’s available capacity. The scenario generator uses these checks to choose the starting data and verifies the resulting records before replay. Each check applies to the roles named in its plan.

The following command replays the saved plans and scenarios offline into a fresh bundle.

```sh
uv run --locked --extra automationbench agws revalidate-scenarios \
  --bundle "$bundle" --output outputs/atlas/bundles/revalidated
```

In the new bundle's `validation_report.json`, `revalidation` counts the scenarios attempted, passed, and failed during this replay and records rejection reasons by scenario ID. The top-level counts and rejections retain the generation history. `source_bundle_revision` identifies the bundle that was replayed.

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

bundle = load_bundle("outputs/atlas/bundles/default")
scenario_id = bundle.manifest.scenario_ids[0]
scenario = bundle.scenario(scenario_id)
with bundle.open_session(scenario_id) as session:
    initial = session.state()
    # Agent calls go through session.execute(tool_id, args).
    outcome = verify(scenario=scenario, initial=initial, final=session.state())
    print(outcome.score)
```

For custom assertions, pass `verifier=your_spec` to `verify`. A `FieldEquals` assertion with `require_change=False` accepts a field that already has the expected value or reaches it during the episode. Other fields remain subject to `PreserveUnrelated`.

`NewRecord.values` specifies the fields of one new row. Every listed field must match, including `id` when supplied. Omit `id` to accept a generated ID. All other unspecified fields must be null.

## Evaluate a published bundle

### Publish a recipient repository

Use `agws publish` to package one or more validated bundles with their original revisions. The publisher uses uv to lock dependencies and Git to create a cloneable local repository with an initial release commit. Select the native runners with repeated `--backend` flags. The default for an existing bundle is Halo.

```sh
uv run --locked --extra generation --extra automationbench agws publish \
  --bundle outputs/fieldstone/bundles/default --bundle outputs/atlas/bundles/default \
  --backend halo --backend verifiers-v1 --backend inspect-ai \
  --publish-to releases/business-evals
```

To generate one company per workflow and package the results together, pass multiple configs to `agws generate`.

```sh
uv run --locked --extra generation --extra automationbench agws generate \
  --config configs/fieldstone.toml --config configs/atlas.toml \
  --publish-to releases/business-evals
```

Each workflow keeps its own generation output. If several configs specify the same output directory, Studio creates a subdirectory named for each config. The published collection uses the configured evaluation backends unless you pass `--backend`. Its README includes locked setup, direct native commands and examples for its companies. The root `eval.py` runs the collection, `companies/<company_id>/eval.py` runs that company, and `eval.py dashboard` reads the shared `results/` directory.

### Run a bundle in Studio

The `[evaluation]` table is optional for generation. Studio validates every setting supplied in that table when it reads the workflow. You can supply or override the backend and model later with the `--backend` and `--model` flags on `agws evaluate`.

Use the same TOML you passed to `agws generate`. Set the model under test and its endpoint in `[evaluation]`. To run the Atlas example with the default `scripted` model, start its reference endpoint in a separate terminal. [Atlas workflow](configs/examples/example.toml)

```sh
uv run --locked --all-packages python tests/integration/prime/scripted_model.py configs/examples/example.toml
```

Both commands below score every scenario in the published bundle, using its saved starting state and grading rules.

```sh
uv run --locked --all-packages --extra inspect agws evaluate --config configs/examples/example.toml
uv run --locked --all-packages --extra inspect agws evaluate --config configs/examples/example.toml --backend inspect-ai
```

Set `evaluation.scenario_ids` for a saved subset or pass `--scenario-id ID` for a one-off selection. Repeat the flag to select several cases. Evaluation automatically selects the only published bundle in `bundles/`. If there are several bundles or you want one stored elsewhere, pass `--bundle PATH` to both the scripted endpoint and `agws evaluate`. Each evaluation writes its own directory under `eval/`, including the resolved configuration, bundle revision, selected scenario IDs, and results. [Native Prime quickstart](environments/agent_world_studio_taskset/README.md)

The saved `config.json` and each scored episode in `results.json` include `runtime_revision`, a SHA-256 digest of Studio's installed Python source files. Use it with `bundle_revision` to identify the grader and the scenario data behind a score.

Studio publishes scores only when the runner reports every assertion declared by the scenario and the score agrees with those results. An episode earns 1 when every assertion passes and 0 when any assertion fails.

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

When preparing a Fieldstone Sales Bench release, run its launcher, MCP isolation and evaluation checks from the Studio repository root. Set `--directory` to the exported checkout so the checks use its locked dependencies and data.

```sh
uv run --directory outputs/bundles/sales-bench --locked python "$PWD/tests/release/check_sales_bench.py"
```

For the decisions behind world permissions, scenario generation, replay and runner compatibility, see the [architecture guide](docs/architecture.md).
