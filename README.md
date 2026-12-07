# Agent World Studio

Agent World Studio turns business briefs into reusable environments for evaluating agents. A world bundles a business schema, simulated apps, and tools that agents can call over MCP.

## Try the example

Install `uv` and run these commands from the repository root. The project uses Python 3.13 and requires SQLite 3.37 or newer for the world runtime.

```sh
uv run --locked --extra dashboard agws dashboard --root tests/fixtures/worlds
```

Open the URL printed in the terminal and select Atlas Logistics.

## Generate a world

Set `generation.models.default.model` and `generation.models.default.base_url` for an OpenAI-compatible endpoint that supports Chat Completions JSON mode. Export the endpoint's API key as `GENERATION_API_KEY`. [Atlas Logistics config](configs/examples/logistics.yaml)

```sh
# Any nonempty value works with the local example server.
export GENERATION_API_KEY=local-test
uv run --locked --extra generation --extra automationbench agws generate-world \
  --world configs/examples/logistics.yaml
```

The YAML sets the generation checkpoint in `run.until`. The Atlas Logistics example writes a runtime bundle to `outputs/worlds/atlas_logistics/`. Use `--output` with a fresh path to rerun generation. To inspect generated worlds, start the dashboard with `--root outputs` and open `http://127.0.0.1:8501`. Use `--port` to select a different local port. The dashboard serves its templates, stylesheet, and HTMX locally.

Configure your MCP client to launch this stdio command with the repository root as its working directory.

```sh
uv run --locked --extra automationbench --extra runtime \
  python -m agent_world_studio.runtime.server --world outputs/worlds/atlas_logistics
```

## Generate task plans and runnable scenarios

Use a world generated through the `runtime` checkpoint. Inspect its domain write permissions and tool catalog in the dashboard, then approve the exact revision you reviewed. The earlier Atlas example writes the world used by these commands.

```sh
world=outputs/worlds/atlas_logistics
plans=outputs/task-plans/atlas
bundle=outputs/bundles/atlas
config=configs/examples/logistics.yaml

uv run --locked --extra automationbench agws approve-permissions \
  --world "$world" --revision "<revision-you-reviewed>"
uv run --locked --extra automationbench --extra generation agws generate-tasks \
  --world "$world" --config "$config" --output "$plans"
uv run --locked --extra automationbench agws validate-tasks \
  --world "$world" --plans "$plans"
uv run --locked --extra automationbench --extra generation agws generate-scenarios \
  --world "$world" --plans "$plans" --config "$config" --output "$bundle"
uv run --locked --extra automationbench agws validate --bundle "$bundle"
uv run --locked --extra dashboard agws dashboard --root outputs
```

Use a fresh output directory for each generation attempt. The validation report preserves rejected candidates and their reasons. A task plan binds symbolic roles, tools, and outcomes to its reviewed world. Scenario generation creates concrete business rows and native application seeds, then runs the reference solution and negative cases in independent sessions. Validation of a saved bundle replays the cases with the generation endpoint disabled.

The world catalog sets the available operations. Each plan saves `required_tool_ids` for its workflow and `allowed_tool_ids` for the complete set the agent may call. For example, the reviewed Atlas world has 79 tools. Its tightly scoped customer reply task exposes Gmail message lookup, Gmail reply, and order lookup. A direct call to Gmail's new-message operation returns an unknown-tool error in that session.

The example configurations use `gpt-5.6-luna` at `http://127.0.0.1:18001/v1` with temperature 0.2 and seed 42. Run `export GENERATION_API_KEY=local-test` for this local server. On the development machine, restart the local endpoint from the repository root with the following command. Other installations can use their own OpenAI-compatible endpoint.

```sh
uv run python codex_server/server.py --host 127.0.0.1 --port 18001
```

`generation.seed` controls task sampling and scenario identifiers. Model output can vary between runs. The same world YAML accepts the following generation targets.

```yaml
tasks:
  families: 5
  plans_per_family: 2
scenarios:
  variants_per_plan: 2
  backend: python
```

A reviewed schema can also declare time-based requirements. For an Atlas world with `invoices.status` and `invoices.due_date`, the following rule requires every overdue invoice to have a due date before the simulated UTC day.

```yaml
scenarios:
  chronology:
    - id: overdue_due_before_today
      entity: invoices
      when: {field: status, equals: overdue}
      date_field: due_date
      relation: before_clock_date
```

Use the rules in your generation config for new scenarios. To apply additional rules to an existing bundle, replay it into a fresh output directory. This operation uses the saved cases and records which ones qualify.

```sh
uv run --locked --extra automationbench agws revalidate-scenarios \
  --bundle "$bundle" --config "$config" --output outputs/bundles/atlas-reviewed
```

Open **Worlds** and select a revision to see its related task plans and scenario bundles. Within **Scenarios**, switch between **Instruction**, **Initial state**, and **Verifier replays**. Copy the URL to reopen the selected scenario or replay. **Evaluations** shows model, backend, harness and scores by bundle revision. Open a run to see each assertion and native trace. **Activity** shows generation progress, and **Artifacts** lets you search, preview, and download saved files. This local dashboard is a trusted author view. Give a solver the MCP stdio interface and rendered instruction. The bundle directory contains private scoring and solution data.

The task compiler supports observable domain text updates, Gmail sends, and AutomationBench replies in their original thread, including conditional workflows that read Gmail, Slack, and business records. The planning validator reports a capability gap when a requested action lacks an approved handler or a deterministic scoring rule. [Planning and validation report](docs/stage-02-report.md)

To serve one scenario from a relocated bundle, choose an ID from its manifest:

```sh
uv run --locked --extra automationbench --extra runtime \
  python -m agent_world_studio.runtime.server --bundle "$bundle" --scenario "<scenario-id>"
```

The server supplies the rendered task as MCP instructions and advertises the task's allowed tools. Direct calls to an excluded tool fail. Each session starts from the same saved scenario seed.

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

Use `agws evaluate` with Prime Verifiers V1, Inspect AI or White Circle Halo. One pilot TOML selects the bundle, scenarios, model endpoint and harness. Each runner uses Studio’s session and grading rules. The Atlas quickstart includes credential-free controls, live model settings and the native trace locations. [Evaluation pilot](docs/evaluation-pilot.md) · [Luna end-to-end run](docs/stage-05-report.md) · [Pilot TOML](configs/evaluation/pilot.toml) · [Native vf-run quickstart](environments/agent_world_studio_taskset/README.md)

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

The staged specifications describe the acceptance gates. The reports record the tested revisions, generation runs and replay results. [Project specifications](docs/specs/README.md) · [World validation](docs/w7-world-validation.md) · [Provider portability](docs/provider_integration.md) · [Task planning](docs/stage-02-report.md) · [Runnable scenarios](docs/stage-03-report.md)
