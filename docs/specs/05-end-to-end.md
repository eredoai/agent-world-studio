# Stage 05 — End-to-End Generation and Evaluation

**Project:** Agent World Studio | **Prerequisites:** Stages 01–04 (record approved scope reductions) | **Output:** Reproducible developer/user workflow and release-quality MVP evidence

## 1. Objective

A single Studio workflow TOML configures world, task, and scenario generation and evaluation. Generation publishes a portable bundle. Evaluation opens that bundle in Prime Verifiers, Inspect AI, or Halo.

This stage is integration and hardening, not a second implementation of the individual generators or a redesign of their contracts. Do not introduce new simulators, mixed-provider worlds, arbitrary executable generation, or new evaluation infrastructure.

## 2. Complete user interface

Install from a released wheel when available; during development use `uv sync` in the repository. No fork is required for ordinary package users. Actual package publication is optional for the MVP; clean-install smoke testing is required.

The Atlas workflow defines the business, providers, generation model, task counts, scenario counts, evaluation model, and backend. The top-level `bundle` path is the output of `agws generate` and the input to `agws evaluate`. Relative bundle and evaluation output paths resolve from the TOML directory. [Atlas workflow](../../configs/examples/atlas.toml)

```toml
# Excerpt from configs/examples/atlas.toml
bundle = "../../outputs/bundles/atlas"

[tasks]
families = 5
plans_per_family = 2

[scenarios]
variants_per_plan = 2

[evaluation]
backend = "verifiers-v1"
model = "scripted"
base_url = "http://127.0.0.1:18731/v1"
output_dir = "../../outputs/evaluations/atlas"
```

From the repository root, set `generation.models.default.model` and `generation.models.default.base_url` to your generation endpoint and export its credential in `GENERATION_API_KEY`. The destination must be fresh. Review the world and enter its revision when prompted.

```bash
uv run --locked --extra generation --extra automationbench agws generate --config configs/examples/atlas.toml
uv run --locked --extra automationbench agws validate --bundle outputs/bundles/atlas
```

For the scripted control, start the local evaluation endpoint in a separate terminal after generation finishes.

```bash
uv run --locked --all-packages python tests/integration/prime/scripted_model.py configs/examples/atlas.toml
```

Run Prime and Inspect AI against all published scenarios. An optional `evaluation.scenario_ids` list selects a fixed subset. Use `--scenario-id` to select a case for one run. The results record the bundle revision and evaluated IDs.

```bash
uv run --locked --all-packages --extra inspect agws evaluate --config configs/examples/atlas.toml
uv run --locked --all-packages --extra inspect agws evaluate --config configs/examples/atlas.toml --backend inspect-ai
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
    config="configs/examples/atlas.toml",
    review_permissions=review,
)
bundle = load_bundle(path)
```

Keep the earlier commands (`generate-world`, `generate-tasks`, `generate-scenarios`) as independent steps. The unified command shows the generated world's revision and the locations of its domain permissions and tool catalog. The operator can enter that exact revision to continue or end input to review the saved world separately. In the SDK, the caller supplies a review function that receives the world directory and revision and returns the reviewed revision or `None`. Task planning starts only after the saved world passes the existing revision-specific approval check. [Stage 02 input contract](02-task-generation.md#2-input-and-output-contracts)

For a live Prime evaluation, set the model ID, streaming tool-capable endpoint, and credential environment variable under `[evaluation]`. Prime-RL rollout compatibility has its own gate. [Standalone taskset quickstart](../../environments/agent_world_studio_taskset/README.md) · [Tested Prime interfaces](../prime_integration.md)

## 3. Artifact organization and pipeline ownership

```text
outputs/bundles/atlas/              # user-configurable destination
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
    examples/atlas.toml
    evaluation/prime-rl-smoke.toml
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
| E3 | Live end-to-end demonstration | Publish a validated bundle from the workflow TOML, run Prime evaluation on the saved artifacts and preserve trace evidence. |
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
