# Studio workflows

Run the commands from the repository root. They use the Atlas Logistics workflow and its default output directory, `outputs/atlas`. The top-level `output_dir` resolves relative to the workflow TOML and defaults to `outputs/` beside it. [Atlas workflow](../configs/examples/example.toml)

## Configure models

Set `model` and `base_url` in `[generation.models.default]`. The endpoint must support OpenAI-compatible Chat Completions with JSON mode. Include the version prefix in `base_url`, such as `/v1`. Export the endpoint's API key in the variable named by `api_key_env`. The Atlas configuration uses `GENERATION_API_KEY` and initially points at a local endpoint.

Override an operation with a complete table such as `[generation.models.tasks]`, including `model`, `base_url`, `api_key_env`, and `temperature`. Each override can use its own endpoint and key. The available operations are `company`, `services`, `domain_model`, `domain_tools`, `tasks`, `state`, and `verifiers`. For general behaviors the `verifiers` model writes the public request, private grader and replay attempts after inspecting the populated scenario. Use `timeout_seconds` to override the 60-second default request timeout. [Model override examples](../configs/examples/example.toml)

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

Choose behaviors by their level-two Markdown heading. The planner receives each selected section's guidance and examples and binds its proposal to the world's available tools. It cycles through the feasible selections within the plan budget. The plan report records rejections and accepted counts. Workflows that omit the table use the family planner. [Packaged behavior catalog](../src/agent_world_studio/behaviors.md)

```toml
[tasks.behaviors]
direct_lookup = {}
aggregate = {}
summarize = {}
execute_dependent_steps = {}
```

To add a behavior, set `behavior_catalog = "./team-behaviors.md"` under `[tasks]`. In that file, write a section such as `## review_renewal` with the instruction and a few examples. Enable it with `review_renewal = {}` under `[tasks.behaviors]`. You can also supply inline guidance, for example `review_renewal = { guidance = "Compare the customer's renewal request with its approved contract terms." }`.

The Sales defaults for `direct_lookup` and `calculate` deliver a field or arithmetic result by email. The `search` default grades a reply in the latest matching Gmail thread. Set `kind = "general"` on any of these three to use the model-authored grader. The other catalog entries use that grader by default.

## Generate scenarios

Build concrete business records and app data from the plans. Studio publishes scenarios only after the reference and negative replays pass their checks.

For behavior-directed plans, the first run saves the model-authored company database and history at `world/background.json`. The configured event count covers company communications across the available Gmail and Slack apps in addition to the business rows. Each variant binds roles to saved identities and adds missing rows or correspondence to its own seed. Subsequent bundles from that world reuse the saved population. The bundle includes its own `background.json`, and its validation report records `published_by_behavior`. The search reference calls the public mailbox tool and compares message times. Separate replays test an older matching thread and a newer off-topic thread.

```sh
uv run --locked --extra generation --extra automationbench agws generate-scenarios \
  --config configs/examples/example.toml
```

Use `scenarios.variants_per_plan` to control how many variants Studio attempts per plan and `scenarios.max_concurrency` to build variants in parallel. Set `--bundle-name` to publish a new bundle from the same world and plans. Use `--world` and `--plans` to select inputs outside the workflow's output tree. To run all three stages together, use `agws generate` as in the [Atlas example](../README.md#try-the-example).

For general behaviors, the model binds existing records and messages or authors missing facts. Once the simulator loads them, the model sees the actual starting snapshot and scoped tools. It authors read-only SQL checks over rows, apps, successful tool calls and the final answer. For a written response it can also author a rubric and a query that selects the evidence the judge should use. A later reference action can take its ID or another argument from an earlier tool result. Publication requires a successful reference and failed empty and incorrect attempts. Inspect each scenario's `verifier.json`, `reference_solution.json` and `validation_report.json` to review those checks.

## Validate a bundle

Both commands below verify the bundle inventory and replay the controls without a generation endpoint. The second command also republishes the passing scenarios to a fresh directory. Offline replay reuses a saved semantic judgment only for its exact task, criterion, evidence and control answer. Evaluating a new written answer calls the configured judge.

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

The generator can choose a semantic rubric for a general task. It saves the criterion, a query for relevant starting facts and the text to grade. A rubric defaults to the final answer. For email or Slack, it identifies the destination, and the grader reads the body of the new message there. Deterministic assertions check delivery and permitted state changes. The judge returns a boolean verdict and a reason.

Set the judge's `model`, `base_url`, `api_key_env` and `temperature` under `[evaluation.judge]`. If omitted, the author workflow uses `[generation.models.verifiers]` or its default generation model. A published collection defaults to the evaluated model and endpoint. Each runner uses the same verifier.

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

The Python SDK can score the initial and final session snapshots. Use `verify(scenario=..., initial=..., final=...)` for the bundle's published assertions. For general tasks, pass the agent's text as `final_answer` and `session.trace` as `trace`. If the verifier includes a rubric, pass `judge=model_judge(settings)` using your own `ModelSettings`, or supply a callable that maps a `RubricInput` to a `RubricDecision`. To supply your own declarative checks, pass `verifier=...` with a `VerifierSpec` in place of `scenario=...`. [Verifier schema](../src/agent_world_studio/scenarios.py) · [Python scoring API](../src/agent_world_studio/verification/scoring.py) · [Judge API](../src/agent_world_studio/verification/judge.py)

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

For a collection containing Fieldstone Sales, run the published launcher and native Halo checks with the collection's installed Python.

```sh
repo=/path/to/checkout
uv run --directory "$repo" --locked python "$PWD/tests/release/check_published_sales.py"
uv run --directory "$repo" --locked python "$PWD/tests/release/check_native_halo.py"
```
