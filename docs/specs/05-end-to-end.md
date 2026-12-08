# Stage 05 — End-to-End Generation and Evaluation

**Project:** Agent World Studio | **Prerequisites:** Stages 01–04 (record approved scope reductions) | **Output:** Reproducible developer/user workflow and release-quality MVP evidence

## 1. Objective

Connect the independently tested world, task, scenario/verifier and Prime integration components into a coherent SDK and CLI. A user supplies one world YAML and can choose an output directory. The pipeline produces a portable evaluation bundle. A separate Prime command evaluates any compatible agent without regenerating the bundle.

This stage is integration and hardening, not a second implementation of the individual generators or a redesign of their contracts. Do not introduce new simulators, mixed-provider worlds, arbitrary executable generation, or new evaluation infrastructure.

## 2. Complete user interface

Install from a released wheel when available; during development use `uv sync` in the repository. No fork is required for ordinary package users. Actual package publication is optional for the MVP; clean-install smoke testing is required.

The proposed Stage 05 configuration extends the Stage 01 world YAML with task and scenario settings.

```yaml
# world.yaml
business:
  name: atlas_logistics
  industry: logistics
  description: A freight forwarding company managing shipments, billing and customer support.
  applications:
    required: [email, team_messaging]
    preferred: [crm]
  scale:
    employees: 10
    customers: 20
    historical_days: 90
    events: 20
providers:
  automationbench: {}
application_mapping:
  email: {provider: automationbench, app: gmail}
  team_messaging: {provider: automationbench, app: slack}
  crm: {provider: automationbench, app: hubspot}
generation:
  models:
    default:
      model: <model-id>
      base_url: <openai-compatible-endpoint>
      api_key_env: GENERATION_API_KEY
      temperature: 0.2
run:
  until: runtime
tasks:
  families: 5
  plans_per_family: 2
scenarios:
  variants_per_plan: 2
  backend: python
```

Set optional model overrides for `tasks`, `state`, and `verifiers` under `generation.models`. Document defaults for optional settings and report missing required provider or model credentials. Store the API key environment variable name and read the credential at runtime. Enable Data Designer only if Stage 03 accepts it. Report unsupported backend and model selections.

```bash
uv run agws generate --world world.yaml \
  --output outputs/bundles/atlas-logistics
uv run agws validate --bundle outputs/bundles/atlas-logistics
uv run agws inspect --bundle outputs/bundles/atlas-logistics
uv run --locked --package agent-world-studio-taskset vf-run @ configs/evaluation/atlas.toml \
  --env.taskset.world_path outputs/bundles/atlas-logistics \
  --select.include.ids '["<published-scenario-id>"]' \
  -m "$EVAL_MODEL" --client.base_url "$EVAL_BASE_URL"
```

```python
from pathlib import Path
from agent_world_studio import generate, load_bundle


def review(world: Path, revision: str) -> str | None:
    print(world / "domain_model.json", world / "tools.json", revision, sep="\n")
    return (
        input("Enter the reviewed revision, or leave blank to stop: ").strip() or None
    )


path = generate(
    config="world.yaml",
    output_dir="outputs/bundles/atlas-logistics",
    review_permissions=review,
)
bundle = load_bundle(path)
```

Keep the earlier commands (`generate-world`, `generate-tasks`, `generate-scenarios`) as independent steps. The unified command shows the generated world's revision and the locations of its domain permissions and tool catalog. The operator can enter that exact revision to continue or end input to review the saved world separately. In the SDK, the caller supplies a review function that receives the world directory and revision and returns the reviewed revision or `None`. Task planning starts only after the saved world passes the existing revision-specific approval check. [Stage 02 input contract](02-task-generation.md#2-input-and-output-contracts)

Use a scenario ID from the published manifest and a streaming, tool-capable evaluation endpoint. Prime-RL rollout compatibility has its own gate. An optional `agws serve` wrapper can launch the shared MCP implementation. [Standalone taskset quickstart](../../environments/agent_world_studio_taskset/README.md) · [Tested Prime interfaces](../prime_integration.md)

## 3. Artifact organization and pipeline ownership

```text
outputs/bundles/atlas-logistics/      # user-configurable destination
  manifest.json                     # evaluation_bundle, hashes and revisions
  world/                            # Domain model, approved tools, and provider contracts
  task_plans/                       # Stage 02 immutable plans
  scenarios/                        # Domain rows, provider seeds, tasks and private verifiers
  validation_report.json
```

The Stage 05 orchestrator persists intermediate stage artifacts for inspection. Stage-level provenance records input and output hashes, pinned versions, generation models, any sampling seeds used by the stage, stage status and errors. Write artifacts atomically and publish the final manifest only after all required checks pass. Keep diagnostics for failed runs. Require a new output directory for each run, including retries.

The existing scenario publisher creates its destination and copies the validated world and task plans into it. For E0–E1, generate those two inputs in a separate run directory, then pass their paths and the fresh bundle destination to the publisher. This preserves the independent CLI contracts and leaves the inputs available if publication fails. [Bundle assembly](../../src/agent_world_studio/runtime/bundle.py) · [Output checks](../../src/agent_world_studio/artifacts.py)

The independent stage commands accept validated inputs from earlier stages. Check dependency hashes before using those inputs. Loaders reject incomplete or incompatible bundles and run without an LLM.

The installed runtime loads the published bundle and compatible providers. Each rollout builds its SQLite database from the saved business model and scenario rows and initializes the provider from its native seed. The bundle contains data and definitions. The shared server and handlers ship with the runtime. Save evaluation results, logs, and traces in `outputs/evaluations/` or a separate user-selected path. Expose only agent-visible context and approved tools.

## 4. Repository and distribution

```text
agent-world-studio/
  pyproject.toml
  uv.lock
  README.md
  AGENTS.md
  src/agent_world_studio/
    config.py
    models.py
    cli.py
    pipeline.py
    app_providers/
    generation/
      world/
        prompts/
      tasks/
        prompts/
      state/
        prompts/
      verifiers/
        prompts/
    population/
    llm/
      client.py
      rendering.py
    validation/
    verification/
    runtime/
      server.py
  environments/agent_world_studio_taskset/         # independently installable Prime adapter
  configs/
    examples/
    evaluation/
    prime-rl/
  tests/
  examples/
  docs/
  outputs/                           # ignored
```

See the [Stage 01 repository layout](01-world-system.md#repository-layout) for the generation modules and individual prompt files. Include each generation package's `system.md` and Jinja2 user templates in the wheel. Test prompt loading from an installed wheel with a working directory outside the checkout.

Keep a single monorepo and stable artifact contracts. Install Jinja2 with the generation dependencies. Test runtime-only installation without generation dependencies, Data Designer or Prime-RL. The taskset adapter depends on the runtime and Verifiers. Pin provider and runtime revisions and document compatibility. Only small fixtures and example configurations belong in Git. Large generated bundles may later be distributed separately (e.g. artifact storage or Hugging Face), after checking upstream license and private data policy. No publishing operation is required for the MVP.

## 5. End-to-end validation plan

Use two kinds of reproducible tests:

1. Offline generation with fixed structured LLM fixtures, real viable simulator, real world/session mutation and deterministic verifier; tests are runnable without paid generation credentials. Do not mock away the provider itself for integration tests.
2. Live generation with a configured model and real viable simulator; use a small world and at least ten accepted scenarios across three or more families when supported. Evaluate a representative subset through the verified Prime adapter. Demonstrate the second domain/provider as established in Stage 01; do not claim support for untested combinations.

Record the attempted/accepted scenario counts, failure causes, family and capability coverage, generation latency/calls/tokens where measurable, accepted-task cost if available, and verifier test evidence. Record evaluation success/failure and infrastructure errors separately. These are initial quality and reproducibility diagnostics, not evidence of improved post-training or broad benchmark validity. Maintain documented held-out scenario/world splits if later using the bundles for training; avoid overlapping exact scenario IDs/content across train and eval.

## 6. Checkpoints

| Checkpoint | Deliverable | Review procedure |
|---|---|---|
| E0 | CLI/SDK orchestrator reusing stage APIs | One command completes world → plans → scenarios; unit tests verify call order and failure propagation. |
| E1 | Artifact assembly and integrity | Interrupt after each major stage and inspect the saved diagnostics. Check that incomplete bundles, changed or corrupt inputs, and existing output directories are rejected. |
| E2 | Clean installation and relocation | Install the wheel and render packaged prompts from outside the checkout. In a runtime-only environment with the taskset installed, load and score a relocated bundle without generation dependencies or credentials. |
| E3 | Live end-to-end demonstration | Business YAML to validated bundle; run Prime evaluation on saved artifacts and preserve trace evidence. |
| E4 | Comparison and compatibility demonstration | Two agent/model configs against same revision; reproduce Stage 04 Prime-RL smoke; record actual support. |
| E5 | Documentation and release gate | README quickstart, examples, troubleshooting, pinned versions, test commands, capability matrix and limitations. |

### Readiness as of December 7, 2026

The workspace suite passed all 118 tests. A Studio 0.1.0 wheel contained the four system prompts and all eight Jinja templates. From outside the checkout, an isolated installation with the generation extra rendered every template using the packaged resources. An installation with the runtime and AutomationBench extras replayed all 17 scenarios from a relocated Atlas bundle with generation credentials removed. The installed Studio and taskset wheels also scored the relocated Atlas threaded reply 1 using standalone Verifiers on Python 3.13. [Prompt renderer](../../src/agent_world_studio/llm/rendering.py) · [Atlas bundle](../stage-03-report.md) · [Wheel-install trace](../../outputs/evaluations/atlas/relocated-wheels/traces.jsonl)

The independent generation commands ran from a fresh Luna 6 world through revision-specific permission review, plan validation, scenario publication and offline replay. Prime Verifiers V1, Inspect AI and White Circle Halo evaluated Luna 5.6 on all six new scenarios. Each native score and every assertion matched a fresh replay of the agent’s own tool calls. The dashboard shows the results by bundle revision. The unified SDK produced the same bundle manifest as staged generation for a deterministic retail case. A loopback model fixture exercised the installed CLI through publication and through interruption in each of its four stages. The Prime-RL trainer-side result remains open. [Live end-to-end report](../stage-05-report.md) · [Pilot controls](../evaluation-pilot.md) · [Trainer compatibility](../prime_integration.md)

## 7. Final acceptance gate

- A fresh developer can follow documented install commands and run a world generation example. A separate user can install only the evaluation dependencies and load the resulting bundle without model generation access.
- Each independent command can run using saved inputs; `agws generate` produces the same artifact contract as manual staged execution (byte-identical LLM generation is not required).
- At least one world uses both a real simulator and the Agent World Studio business store end to end. Verify independent rollouts of the same scenario and meet the Stage 01 second-domain and provider portability targets or report approved deviations.
- Every accepted scenario has evidence of solvability, negative verifier tests and correct reset/initialization from Stage 03. No verifier-only ground truth exposed to the solver.
- Prime eval saves scores/traces for at least three validated scenarios. Controlled successful and failing trajectories agree with the standalone verifier; two configurations can evaluate the same immutable bundle. Report any unverified live model/harness configurations and Prime-RL compatibility separately.
- All required tests pass; external dependencies, credentials and hardware requirements are documented. No upstream limitation or incomplete stage is reported as success. No LLM calls are necessary to reload, execute or score a published bundle.

Deliver `docs/stage-05-report.md`, a reproducible command transcript (sanitize secrets), example bundle paths and evaluation trace paths, test results, and a list of known limitations. The MVP is complete only when required gates pass or the user explicitly approves a reduced scope.

## 8. Deferred work

Deferred work includes resume and selective regeneration, multi-provider worlds, dynamic task generation during RL, hosted or distributed workers beyond tested scope, benchmark hub publication, human review pipelines at scale, and larger training runs to measure SFT or RL gains.
