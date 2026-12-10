# Studio workflows

Run the commands from the repository root. They use the Atlas Logistics workflow and its default output directory, `outputs/atlas`. The top-level `output_dir` resolves relative to the workflow TOML and defaults to `outputs/` beside it. [Atlas workflow](../configs/examples/example.toml)

## Configure models

Set `model` and `base_url` in `[generation.models.default]`. The endpoint must support OpenAI-compatible Chat Completions with JSON mode. Include the version prefix in `base_url`, such as `/v1`. Export the endpoint's API key in the variable named by `api_key_env`. The Atlas configuration uses `GENERATION_API_KEY` and initially points at a local endpoint.

Override an operation with a complete table such as `[generation.models.tasks]`, including `model`, `base_url`, `api_key_env`, and `temperature`. Each override can use its own endpoint and key. The available operations are `company`, `services`, `domain_model`, `domain_tools`, `tasks`, `state`, and `verifiers`. The `verifiers` model can draft a negative replay example. Studio derives scoring assertions from the task plan and runs them in Python. Use `timeout_seconds` to override the 60-second default request timeout. [Model override examples](../configs/examples/example.toml)

## Choose an app environment

Set one simulator in `[business.applications]`. Install the matching extra, `automationbench` or `env0`, when running a generation or runtime command. To browse their catalogs:

```sh
uv run --locked --extra automationbench --extra env0 agws apps list
```

Specify just the provider to let Studio choose categories and apps. Adding a category makes it required by default. Omit `app` to let Studio choose an app within the category.

```toml
[business.applications]
provider = "automationbench"
email = { app = "gmail" }
team_messaging = { required = true }
crm = { app = "hubspot", required = false }
```

The world catalog can include apps that the task planner has no operations for, such as HubSpot and Google Sheets. The task-plan validation report identifies uncovered apps. New simulators need an adapter that implements app discovery, seeding, tool execution, state inspection, reset, and session isolation. Generation also needs provider-specific support for the task operations it will use. [World permissions and providers](architecture.md#world-permissions-and-providers) · [Provider contract](../src/agent_world_studio/app_providers/contracts.py)

## Generate a world

Configure your models and app environment, then build and validate the world. Studio checks the tool catalog in a runtime session before saving it.

```sh
uv run --locked --extra generation --extra automationbench agws generate-world \
  --config configs/examples/example.toml
```

Inspect the world in the dashboard or read `world/domain_model.json` for write permissions and `world/tools.json` for the published tools. Each generation command needs a fresh destination for the artifacts it writes. Use `--output` to choose another directory.

## Generate task plans

From a runtime-validated world, plan task families and bind the chosen workflows to its roles, tools, and required outcomes.

```sh
uv run --locked --extra generation --extra automationbench agws generate-tasks \
  --config configs/examples/example.toml
uv run --locked --extra automationbench agws validate-tasks \
  --world outputs/atlas/world --plans outputs/atlas/task_plans
```

Inspect the plans in `task_plans/tasks.json` and rejected proposals in `task_plans/validation_report.json`. Set `tasks.families` and `tasks.plans_per_family` to control how many plans Studio requests. Set `tasks.max_concurrency` to plan families in parallel. If you generated the world outside the workflow output tree, pass its path with `--world`.

## Generate scenarios

Build concrete business records and app data from the plans. Studio publishes scenarios only after the reference and negative replays pass their checks.

```sh
uv run --locked --extra generation --extra automationbench agws generate-scenarios \
  --config configs/examples/example.toml
```

Use `scenarios.variants_per_plan` to control how many variants Studio attempts per plan and `scenarios.max_concurrency` to build variants in parallel. Set `--bundle-name` to publish a new bundle from the same world and plans. Use `--world` and `--plans` to select inputs outside the workflow's output tree. To run all three stages together, use `agws generate` as in the [Atlas example](../README.md#try-the-example).

## Validate a bundle

Validate the bundle inventory and replay the published scenarios using saved data. You can also replay and republish to a fresh directory. Both commands run without a generation endpoint.

```sh
uv run --locked --extra automationbench agws validate \
  --bundle outputs/atlas/bundles/default
uv run --locked --extra automationbench agws revalidate-scenarios \
  --bundle outputs/atlas/bundles/default --output outputs/atlas/bundles/revalidated
```

## Serve over MCP

Configure your MCP client to launch Studio over stdio with the repository root as its working directory. To serve a standalone world:

```sh
uv run --locked --extra automationbench --extra runtime \
  python -m agent_world_studio.runtime.server --world outputs/atlas/world
```

To serve one published scenario, choose an ID from the bundle manifest and replace `--world PATH` with `--bundle outputs/atlas/bundles/default --scenario ID`. The server returns the rendered task as MCP instructions and exposes its allowed tools. Keep the bundle and dashboard on the evaluator side because they contain private assertions and reference actions.

## Evaluate a published bundle

Set the agent model, endpoint, and API key variable in `[evaluation]`. Choose one of three runners:

- **Prime Verifiers V1** (`verifiers-v1`). Run with `--all-packages` to install the workspace taskset. The model endpoint needs streaming Chat Completions and must accept the scenario's exact tool names. [Native Prime quickstart](../environments/agent_world_studio_taskset/README.md)
- **Inspect AI** (`inspect-ai`). Run with `--extra inspect` and the extra for the bundle's app provider.
- **Halo** (`halo`). Install the standalone runner with `uv sync --project environments/agent_world_studio_halo --locked --python 3.12`. Put `agws-halo` on your `PATH` or set `evaluation.halo_executable` relative to the workflow TOML. Run Studio with the extra for the bundle's app provider.

To check the Atlas bundle with the reference actions, keep the example's `scripted` model and launch its local endpoint in one terminal:

```sh
uv run --locked --all-packages python \
  tests/integration/prime/scripted_model.py configs/examples/example.toml
```

In another terminal, run Prime Verifiers V1 or Inspect AI. Either runner should give the reference control a score of 1 in every scenario.

```sh
uv run --locked --all-packages agws evaluate --config configs/examples/example.toml
uv run --locked --extra automationbench --extra inspect agws evaluate \
  --config configs/examples/example.toml --backend inspect-ai
```

Use `--bundle PATH` on both the scripted endpoint and `agws evaluate` if you have multiple bundles in `bundles/` or the bundle is elsewhere. To evaluate a subset, set `evaluation.scenario_ids` or pass one or more `--scenario-id ID` flags to `agws evaluate`. Each run writes scores, traces, and its resolved configuration under `eval/`.

## Use your own verifier

The Python SDK can score the initial and final session snapshots. Use `verify(scenario=..., initial=..., final=...)` for the bundle's published assertions. To supply your own declarative checks, pass `verifier=...` with a `VerifierSpec` in place of `scenario=...`. For custom scoring logic, use the same snapshots in your own runner. [Verifier schema](../src/agent_world_studio/scenarios.py) · [Python scoring API](../src/agent_world_studio/verification/scoring.py)

```python
from agent_world_studio import load_bundle, verify

bundle = load_bundle("outputs/atlas/bundles/default")
scenario_id = bundle.manifest.scenario_ids[0]
with bundle.open_session(scenario_id) as session:
    initial = session.state()
    # Agent calls go through session.execute(tool_id, args).
    result = verify(
        scenario=bundle.scenario(scenario_id),
        initial=initial,
        final=session.state(),
    )
    print(result.score)
```

## Development

```sh
uv run --locked pre-commit install
uv run --locked ruff format --check src environments tests
uv run --locked ruff check src environments tests
uv run --locked --extra generation --extra dashboard pytest -m 'not provider'
```

For the provider and Halo checks, see the [GitHub Actions workflow](../.github/workflows/python-checks.yml).

For a Fieldstone Sales Bench release, run the launcher, MCP isolation, and evaluation checks against the exported checkout.

```sh
uv run --directory outputs/bundles/sales-bench --locked python \
  "$PWD/tests/release/check_sales_bench.py"
```
