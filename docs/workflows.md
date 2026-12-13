# Studio workflows

Run these commands from the repository root with `uv`, Python 3.13 or newer, and SQLite 3.37 or newer.

## Generate a benchmark

Choose an OpenAI-compatible Chat Completions endpoint with JSON mode. In the [Atlas Logistics workflow](../configs/examples/example.toml), set `model` and `base_url` under `[generation.models.default]`. Export the endpoint’s API key as `GENERATION_API_KEY`.

```sh
uv run --locked --extra generation --extra automationbench agws generate \
  --config configs/examples/example.toml
uv run --locked --extra dashboard agws dashboard --root outputs
```

Open **Scenarios** in the dashboard to inspect the instructions, starting records, and verifier replays. To rerun the entire workflow, pass `--output` with a fresh directory. To review intermediate results, [generate in stages](#generate-in-stages).

```text
outputs/atlas/
  generation/       Config snapshot and run status
  world/            Reusable company, apps, and tools
  task_plans/       Plans and rejected proposals
  bundles/default/  Runnable scenarios, verifiers, and replay results
  eval/<run-id>/    Scores and traces after evaluation
```

The top-level `output_dir` resolves relative to the TOML file and defaults to `outputs/` beside it. Progress goes to stderr and the final JSON result to stdout. The [Python SDK](../src/agent_world_studio/__init__.py) provides `generate(config=...)` for the full run and async `generate_world`, `generate_tasks`, and `generate_scenarios` for individual stages.

## Configure models

Include the API version prefix in `base_url`, such as `/v1`. Set `api_key_env` to the name of the environment variable holding the key. Generation and evaluation endpoints that receive keys require HTTPS outside localhost and loopback addresses.

To [override the default model](../configs/examples/example.toml), provide a complete table such as `[generation.models.tasks]` with `model`, `base_url`, `api_key_env`, and `temperature`. Available operations are `company`, `services`, `domain_model`, `domain_tools`, `tasks`, `state`, and `verifiers`. For general behaviors, the `verifiers` model inspects the populated scenario and writes the request, grader, and replay attempts.

`timeout_seconds` defaults to 60 per request. The client retries HTTP 429, 502, 503, and 504 up to twice.

## Read token usage and costs

Set any spending limits with your provider. Studio reads token counts and USD costs from model responses. Missing values appear as `null` and leave the affected totals unknown. A provider can omit pricing or all usage data without interrupting the run.

- **Generation** writes `generation/usage.json` when the built-in client makes requests. The report lists token counts and USD costs by stage and in total. It also separates shared work from direct costs by scenario. Open **Workspace → Activity** to review generation reports, or read the stage summaries on stderr. The average divides all reported generation costs, including rejected drafts, repairs and replay judgments, by newly accepted scenarios. A standalone stage writes a sibling file such as `bundles/default.usage.json`. Reused checkpoints add no calls or accepted cases to that invocation.
- **Evaluation** writes `eval/<run-id>/usage.json` alongside the scores when usage was recorded. Inspect, Prime and Halo report solver and judge usage separately for each graded task. The average covers completed grades, counting resumed grades once and excluding abandoned attempts. A missing solver or judge price leaves the combined cost unknown.

The CLI sends task starts, outcomes, progress counts and usage to stderr. Successful evaluations return JSON on stdout. The reports cover responses visible to Studio. Check the provider dashboard for account charges, including any internal retries.

## Choose an app environment

Set one simulator in `[business.applications]`. Install the matching extra, `automationbench` or `env0`, for generation and runtime commands. Browse both catalogs with this command.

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

## Define the business

Describe the company, activities, and records under `[business]`. Use `[business.scale]` to size the employee and customer rosters, history window, and event count. The [Sales workflow](../configs/sales.toml) shows how to combine these settings with targeted behaviors.

Add each policy as a `[[business.policies]]` entry with a unique `id` and `text`. General tasks include selected policies in the agent’s instructions. To require a reply in the original Gmail thread, use `enforcement = "reply_in_original_thread"` with AutomationBench. Configure [role and field permissions](architecture.md#world-permissions-and-providers) separately under `[business.write_permissions]` to restrict writes at runtime.

## Generate in stages

Run each stage separately and review its output in the dashboard with `--root outputs`. Adjust the workflow TOML and rerun any stage with a fresh destination to keep both versions.

| Stage | What to review | How to rerun |
| --- | --- | --- |
| [`agws generate-world`](#generate-a-world) | Schema, permissions, apps, and tools | Pass `--output PATH`. Use that path as `--world PATH` for both later stages. |
| [`agws generate-tasks`](#generate-task-plans) | Proposed workflows, allowed tools, and rejection reasons | Pass `--output PATH`. Select those plans with `--plans PATH` when generating scenarios. |
| [`agws generate-scenarios`](#generate-scenarios) | Instructions, starting data, and verifier replays | Pass `--bundle-name NAME` to create another bundle from the same world and plans. |

Plans belong to a specific world revision. If you change the world, generate new plans for that revision. If you change only the scenarios, reuse both the world and plans.

### Generate a world

Configure your models and app environment, then build and validate the world. Studio checks the tool catalog in a runtime session before saving it.

```sh
uv run --locked --extra generation --extra automationbench agws generate-world \
  --config configs/examples/example.toml
```

Inspect the world in the dashboard or read `world/domain_model.json` for write permissions and `world/tools.json` for the published tools. Each generation command needs a fresh destination for the artifacts it writes. Use `--output` to choose another directory.

### Generate task plans

From a runtime-validated world, plan task families and bind the chosen workflows to its roles, tools, and required outcomes.

```sh
uv run --locked --extra generation --extra automationbench agws generate-tasks \
  --config configs/examples/example.toml
uv run --locked --extra automationbench agws validate-tasks \
  --world outputs/atlas/world --plans outputs/atlas/task_plans
```

Inspect the plans in `task_plans/tasks.json` and rejected proposals in `task_plans/validation_report.json`. Set `tasks.families` and `tasks.plans_per_family` to control how many plans Studio requests. Set `tasks.max_concurrency` to plan families in parallel. If you generated the world outside the workflow output tree, pass its path with `--world`.

Select behaviors by their headings in the [behavior catalog](../src/agent_world_studio/behaviors.md). The planner divides the plan budget evenly among feasible behaviors. Full rounds follow configuration order. It draws remaining slots without replacement from sorted behavior IDs using `tasks.seed` or the generation seed. Omit `[tasks.behaviors]` to let the family planner choose workflows. To shape task complexity, select behaviors and describe the steps in their guidance. The planner assigns difficulty labels.

In `task_plans/validation_report.json`, `coverage.behavior_quotas` lists requested slots, proposed plans including retries, accepted plans and unfilled slots by behavior. Unsupported behaviors receive zero slots and a reason in `unsupported_behaviors`. Within a batch, an exact duplicate loses to the earlier slot even if its model response arrived first. Only failed slots receive a second proposal. Similar workflows remain visible in `near_duplicates`. The collection's `replay_report.json` includes this coverage alongside rejection reasons, published scenario counts and each reference workflow's ordered tools and explicit dependencies.

```toml
[tasks.behaviors]
direct_lookup = {}
aggregate = {}
summarize = {}
execute_dependent_steps = {}
```

To add a behavior, set `behavior_catalog = "./team-behaviors.md"` under `[tasks]`. In that file, write a section such as `## review_renewal` with the instruction and a few examples. Enable it with `review_renewal = {}` under `[tasks.behaviors]`. You can also supply inline guidance, for example `review_renewal = { guidance = "Compare the customer's renewal request with its approved contract terms." }`.

The Sales defaults for `direct_lookup` and `calculate` deliver a field or arithmetic result by email. The `search` default grades a reply in the latest matching Gmail thread. Set `kind = "general"` on any of these three to use the model-authored grader. The other catalog entries use that grader by default.

### Generate scenarios

Build concrete business records and app data from the plans. Studio publishes scenarios only after the reference and negative replays pass their checks.

```sh
uv run --locked --extra generation --extra automationbench agws generate-scenarios \
  --config configs/examples/example.toml
```

When you select behaviors, Studio saves the company database and history in `world/background.json` and reuses them across bundles. The event count covers Gmail and Slack communications. Each variant can add records and messages to its own starting state. Each bundle contains a copy of `background.json` and reports counts under `published_by_behavior`.

Use `scenarios.variants_per_plan` to control how many variants Studio attempts per plan and `scenarios.max_concurrency` to build variants in parallel. Set `--bundle-name` to publish a new bundle from the same world and plans. Use `--world` and `--plans` to select inputs outside the workflow's output tree.

Each available worker starts the next variant immediately. Under `[scenarios]`, `max_model_concurrency`, `max_provider_concurrency` and `max_replay_concurrency` can limit model requests, simulator sessions and control replays separately. Each defaults to the overall worker limit.

For restartable scenario generation, pass `--checkpoint-dir PATH` to `generate-scenarios`. Use a dedicated private directory outside the world, plans and bundle. After an interruption, repeat with the same inputs and checkpoint directory and a fresh `--output`. Studio reuses completed candidates, including rejections, only when the world, plans, shared data, settings, runtime and prompt revisions match. Checkpoints contain the private references and graders.

For general behaviors, the model inspects the starting state and available tools, then writes read-only SQL checks and optional rubrics for written responses. Inspect `verifier.json`, `reference_solution.json`, and `validation_report.json` for the checks, solution, and [replay results](architecture.md#scenario-generation-and-scoring).

## Validate a bundle

Both commands below verify the bundle inventory and replay the controls without a generation endpoint. The second command also republishes the passing scenarios to a fresh directory. Offline replay reuses a saved semantic judgment only for its exact task, criterion, evidence and control answer. Evaluating a new written answer calls the configured judge.

Use `bundle.replay(scenario_id)` in Python to include saved omission and equivalent attempts. A missing decision for a new paraphrase requires fresh authoring. Older bundles without authoring controls report that gap. If the rubric query depends on a private domain field, revise the evidence query or provide an approved read path before evaluating the case. Check filters and joins as well as the output columns.

```sh
uv run --locked --extra automationbench agws validate \
  --bundle outputs/atlas/bundles/default
uv run --locked --extra automationbench agws revalidate-scenarios \
  --bundle outputs/atlas/bundles/default --output outputs/atlas/bundles/revalidated
```

## Publish a benchmark

Package a validated bundle in a new local Git repository. Repeat `--bundle` for more companies and `--backend` for each runner. With no backend flag, `agws publish` selects Halo.

```sh
uv run --locked --extra generation --extra automationbench agws publish \
  --bundle outputs/atlas/bundles/default \
  --backend halo --backend verifiers-v1 --backend inspect-ai \
  --publish-to releases/business-evals
```

To generate and package several companies together, configure each workflow’s models and use fresh output directories. This command uses the runners in the workflows unless you override them with `--backend`.

```sh
uv run --locked --extra generation --extra automationbench agws generate \
  --config configs/sales.toml --config configs/examples/example.toml \
  --publish-to releases/sales-and-logistics
```

If workflows share an output directory, Studio adds a subdirectory named after each config file. Before creating the initial commit, Studio installs the locked runtime in a temporary environment and replays every control. It reuses saved semantic decisions for identical inputs. If scores or assertion outcomes differ, review the changes and [revalidate the bundle](#validate-a-bundle). The repository’s `replay_report.json` records each outcome, bundle and runtime revisions, provider versions, and the lockfile digest.

Follow the generated README for setup. Use `eval.py` for the collection, `companies/<company_id>/eval.py` for one company, and `uv run python eval.py dashboard` to inspect `results/`. Both `controls` and `evaluate` print the selected company and task IDs to stderr. For a shared task ID, use the company script or run `uv run python eval.py --company COMPANY_ID controls --task TASK_ID`.

## Review a scenario independently

Run [the two-stage review](../src/agent_world_studio/verification/independent.py) on the evaluator side, outside the bundle. Choose an assessor who has not seen the authored solution. The assessor receives the instruction and allowed tool contracts. The separate `reviewer_only` section contains the initial state, company policies and grants for the starting role. Treat those as private facts. A solver can rely on a policy only when the instruction states it or a public tool can reveal it.

The following example prompts two human reviewers in a private terminal. Replace the reviewer names with their identifiers. For a model or script callback, supply its `kind`, `name`, and where available `revision` and `prompt_revision`. The caller records this provenance. The review interface makes no model calls of its own.

```python
from pathlib import Path
from agent_world_studio import load_bundle
from agent_world_studio.verification.independent import (
    Assessment, Comparison, Reviewer, review_scenario,
)

def assess(request):
    print(request.model_dump_json(indent=2))
    return Assessment.model_validate_json(input("Enter assessment JSON > "))

def compare(revealed):
    print(revealed.model_dump_json(indent=2))
    return Comparison.model_validate_json(input("Enter comparison JSON > "))

bundle = load_bundle("outputs/atlas/bundles/default")
key = bundle.manifest.scenario_ids[0]
result = review_scenario(
    bundle.world, bundle.scenario(key),
    assess=assess, assessor=Reviewer(kind="human", name="operations-reviewer"),
    compare=compare, comparator=Reviewer(kind="human", name="grader-reviewer"),
    output_dir=Path("private_reviews/atlas") / key,
)
print(result.next_step)
```

Enter a one-line object with `verdict` (`supported`, `ambiguous`, `blocked` or `uncertain`), an `obligations` list and a `repair` recommendation. Use `null` for repair only when supported. For each obligation include a verbatim instruction `clause`, private `evidence` explaining what a solver can learn, an ordered `tool_path` of allowed IDs, and lists of `missing_facts` and `missing_permissions`. An empty path requires a gap. A supported verdict requires both gap lists to be empty.

Studio saves `assessment.json` before revealing the reference and verifier to the second callback. Compare them with every obligation. Return a JSON object with a text `rationale` and a `conflicts` list of strings. The private `review.json` records both decisions and input digests. Conflicts or uncertainty route to `human_review`. Blocked or ambiguous tasks route to `repair`. A supported task with no conflicts receives `clear`. A callback failure propagates and leaves any completed assessment intact. Use a new directory for each review.

To build a bundle limited to reviewed cases, store each pair of files under the scenario ID and run the following command. Use the resulting bundle for evaluation or publication.

```sh
uv run --locked --extra automationbench agws revalidate-scenarios \
  --bundle outputs/atlas/bundles/default \
  --require-reviews private_reviews/atlas \
  --output outputs/atlas/bundles/reviewed
```

The SDK accepts the same directory through `revalidate_scenarios(..., require_reviews=path)`. Each case must pass replay and have a matching assessment and comparison that resolve to `clear`. The checks cover the world, instruction, tools, starting state, policies, grants, reference and verifier. Missing, stale or conflicting reviews exclude that case. Zero accepted cases leave a failure report without a manifest. The bundle records review digests under `revalidation.review_digests` and keeps reviewer names and notes in the private directory. Keep those inputs trusted. Digests detect changed inputs but do not authenticate a reviewer. Omitting the option runs ordinary offline replay without consulting reviews.

## Serve over MCP

Configure your MCP client to launch Studio over stdio from the repository root. This command serves a standalone world.

```sh
uv run --locked --extra automationbench --extra runtime \
  python -m agent_world_studio.runtime.server --world outputs/atlas/world
```

To serve one published scenario, choose an ID from the bundle manifest and replace `--world PATH` with `--bundle outputs/atlas/bundles/default --scenario ID`. The server returns the rendered task as MCP instructions and exposes its allowed tools. Keep the bundle and dashboard on the evaluator side because they contain private assertions and reference actions.

## Evaluate a published bundle

Use the evaluation framework you already work with. Each runner controls the agent loop. Studio restores the same starting state for each attempt and scores it with the bundle’s verifier. To supply your own checks, use the [Python SDK](#use-your-own-verifier).

Set the agent model, endpoint, and API key variable in `[evaluation]`. You can omit this table during generation and override the runner and model with `agws evaluate --backend` and `--model`. Studio supports three runners.

- **Prime Verifiers V1** (`verifiers-v1`). Run with `--all-packages` to install the workspace taskset. The model endpoint needs streaming Chat Completions and must accept the scenario's exact tool names. [Native Prime quickstart](../environments/agent_world_studio_taskset/README.md)
- **Inspect AI** (`inspect-ai`). Run with `--extra inspect` and the extra for the bundle's app provider.
- **Halo** (`halo`). Install the standalone runner with `uv sync --project environments/agent_world_studio_halo --locked --python 3.12`. Put `agws-halo` on your `PATH` or set `evaluation.halo_executable` relative to the workflow TOML. Run Studio with the extra for the bundle's app provider.

### Run the Atlas benchmark

To check the Atlas bundle with the reference actions, keep the example's `scripted` model and launch its local endpoint in one terminal.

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

`agws evaluate` shows elapsed time, active scenarios, grades, passes, incorrect answers and attempt errors on stderr. Redirect stdout to save the final JSON report. Redirected progress logs update when counts change and every 10 seconds during long attempts.

Selected evaluations verify shared files and the selected scenarios. Publication and full validation still check the entire bundle. To continue an interrupted evaluation, repeat the command with `--resume-from PATH` pointing to its run directory. Studio checks the revisions, settings, ordered selection and private grading evidence before reusing completed attempts. It keeps the run ID, writes to a fresh directory and dispatches only unfinished or failed attempts. The new native runner log covers those attempts. The final portable scores cover the full selection.

### Configure a judge

The generator can choose a semantic rubric for a general task. It saves the criterion, a query for relevant starting facts and the text to grade. A rubric defaults to the final answer. For email or Slack, it identifies the destination, and the grader reads the body of the new message there. Deterministic assertions check delivery and permitted state changes. The judge returns a boolean verdict and a reason.

Set the judge's `model`, `base_url`, `api_key_env` and `temperature` under `[evaluation.judge]`. If omitted, the author workflow uses `[generation.models.verifiers]` or its default generation model. A published collection defaults to the evaluated model and endpoint. Each runner uses the same verifier. For solver comparisons, set the same independent judge model and settings for every run. A matching solver and judge model is labeled self-judged.

### Inspect results

The trusted recorder writes `private/<scenario-id>.json` inside the run directory before sending a score to the runner. Each file binds the full assertion results to the run, attempt, company, scenario, bundle and runtime. Semantic checks include the actual text, selected facts and input digest. A judge response adds the explanation, model, prompt revision and settings. Keep this directory private when sharing results. Share `results.json` for scores and assertion flags.

The run's `config.json` records model settings, deadlines and the selected task IDs. Its `environment` section identifies the Studio runtime, Python, SQLite, providers, runner packages, adapter source and available workspace lockfiles. Halo reports its separate Python installation. A null sampling option means the runner supplied no explicit value. Custom executables that omit runner metadata leave that entry null. The recorder saves API key variable names without their values.

Open **Evaluations** in Studio or start the published collection's local dashboard with `uv run python eval.py dashboard`. **Traces** shows the latest run. Search or filter tasks, then use the arrow keys to move between them. Local reviewers can inspect successful tool calls and the final answer. **Overview** shows pass rates and usage, **Compare** pairs shared tasks from matching bundle and runtime revisions, and **Reports** exports failed checks and unscored tasks as Markdown. Open the run picker for **All evaluation runs**.

Select a run and choose **View judge trace** on a graded rubric to see the judge's verdict, explanation, criterion, graded text, selected facts and prompt. Judge usage is shown separately for the attempt and across graded scenarios in the run. Cached input tokens are included in input tokens. Missing counts appear as **Not reported**. For deterministic checks choose **Review assertion evidence**.

Anyone who can access the local dashboard can review that run's evidence. Keep it on a trusted machine. The generic file browser and downloads exclude private records. Workers update their heartbeat every 30 seconds. The dashboard marks an attempt stale after 90 seconds without an update. A grading failure leaves the attempt unscored.

[Review recorded attempts](attempt-review.md) to collect blind human labels and measure grading errors by behavior. Use [held-out attempts](difficulty.md) to compare difficulty targets with verified solver performance.

### Match Halo tool names to Studio traces

The `agws-halo` runner uses the same canonical tool IDs as Prime and Inspect, including dots. The native `halo run eval-env` runner uses portable function names. It preserves valid names, replaces dots with double underscores when the result fits and is available, and allocates an unused `studio_tool_N` for collisions or unsupported names. Both built-in Halo runners save the actual registration under `private/halo_tools/<scenario-id>.json` before the first model request. Use its `solver_to_canonical` mapping to compare trajectory calls with Studio receipts. Each record includes the run and attempt IDs and the bundle and runtime revisions.

## Connect your own runner

Use the [Python episode API](../src/agent_world_studio/runtime/episode.py) to keep your framework’s agent loop and Studio’s scoring. The CLI accepts the three built-in runners. For another framework, call `open_episode()` once per attempt in your evaluator.

```python
from agent_world_studio import load_bundle
from agent_world_studio.runtime.episode import open_episode

bundle = load_bundle("outputs/atlas/bundles/default")

def run_attempt(scenario_id, solve, judge=None):
    with open_episode(bundle, scenario_id) as episode:
        answer = solve(
            episode.scenario.task.instruction,
            episode.session.tools(),
            episode.session.execute,
        )
        return episode.grade(answer, judge=judge).score
```

Your `solve` function receives the instruction, tool definitions, and a callback. Register each tool’s `id`, `description`, and `parameters` with your framework. Route calls to `execute(tool_id, arguments)` on the session’s thread, then return the agent’s final text. The [Inspect AI adapter](../src/agent_world_studio/evaluation/inspect_backend.py) shows how to translate tool results and errors.

Each episode restores the same starting records and app state. Keep the bundle and grader private. For tasks with a written-answer rubric, pass a [judge](#use-your-own-verifier) to `run_attempt`.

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

For custom checks, set `require_change=False` on `FieldEquals` to accept an existing correct value. A new row must match every field in `NewRecord.values`. Omit `id` to allow a generated ID. Other unspecified fields must be null. Use `PreserveUnrelated` to detect changes outside the requested outcome.

For email, `body_match = "standalone"` accepts the exact answer with an optional greeting and sign-off on separate lines. Extra explanations fail. The default, `"exact"`, requires a verbatim match.

## Development

```sh
uv run --locked pre-commit install
uv run --locked ruff format --check src environments tests
uv run --locked ruff check src environments tests
uv run --locked --extra generation --extra dashboard pytest -m 'not provider'
```

For the provider and Halo checks, see the [GitHub Actions workflow](../.github/workflows/python-checks.yml).

Run the [publication smoke check](../tests/release/check_publication.py) with recorded sales responses. It creates a temporary collection, moves it, checks company selection and confirms that file tampering and changed replay outcomes block publication. Setup can download dependencies. The replay uses saved rubric decisions without contacting a model.

```sh
uv run --locked --extra generation --extra automationbench pytest -q tests/release/check_publication.py
```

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
