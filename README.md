# Agent World Studio

[![Python checks](https://github.com/eredoai/agent-world-studio/actions/workflows/python-checks.yml/badge.svg)](https://github.com/eredoai/agent-world-studio/actions/workflows/python-checks.yml)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](.pre-commit-config.yaml)

## Overview

Describe a business in TOML and Agent World Studio builds a benchmark for tool-using agents. Each task comes with company records, simulated apps, MCP tools, and a verifier that checks the agent’s work.

- **Generation guardrails.** Studio rejects plans that require unavailable tools or unauthorized writes and checks each task’s prerequisites against the generated data.
- **Grader validation.** Before Studio publishes a task, its verifier must accept the reference solution and reject both a wrong outcome and an empty attempt.
- **Staged generation.** Generate the world, task plans, and scenarios [one stage at a time](docs/workflows.md#generate-in-stages). Review and rerun each stage before moving on.
- **Targeted behaviors.** Select any of [18 built-in behaviors](src/agent_world_studio/behaviors.md) under `[tasks.behaviors]` or define your own in Markdown.
- **Custom policies and permissions.** Write [company policies](docs/workflows.md#define-the-business) in plain language and specify which fields each role can edit.
- **Simulated apps.** Pick apps from AutomationBench or env0, or let Studio choose them based on your business description.
- **Your models and API keys.** Use one OpenAI-compatible model or set a different model, endpoint, and key [for each generation stage](docs/workflows.md#configure-models).
- **Bring your own evaluation framework.** Use [Prime Verifiers V1](environments/agent_world_studio_taskset/README.md), [Inspect AI](https://inspect.aisi.org.uk/), or [Halo](https://github.com/whitecircle/halo). [Connect your own runner](docs/workflows.md#connect-your-own-runner) with `open_episode()` and `StudioEpisode.grade()`. Each attempt starts with a fresh copy of the same records and app state.
- **Portable benchmarks.** Package multiple companies in a Git repository with locked dependencies, evaluation scripts, and a results dashboard.

<details>
<summary>Preview the evaluation dashboard</summary>

![Dashboard showing an agent’s tool calls and the failed check for a missing 10% discount on a renewal quote](docs/assets/dashboard.png)

</details>

## Setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Studio requires Python 3.13 or newer and SQLite 3.37 or newer.

```sh
git clone https://github.com/eredoai/agent-world-studio.git
cd agent-world-studio
uv sync --locked --extra dashboard --extra generation
uv run --locked agws --help
```

## Quick start

### Explore without an API key

```sh
uv run --locked --extra dashboard agws dashboard --root tests/fixtures/worlds
```

Open the printed URL and select **Atlas Logistics** to inspect its schema, apps, and tools.

### Generate a benchmark

In the [Atlas configuration](configs/examples/example.toml), set `model` and `base_url` under `[generation.models.default]` for an OpenAI-compatible endpoint with JSON mode. Export its API key as `GENERATION_API_KEY`.

```sh
uv run --locked --extra generation --extra automationbench agws generate \
  --config configs/examples/example.toml
```

Studio saves the world, task plans, and scenarios in `outputs/atlas/`. Restart the dashboard with `--root outputs` to review them.

## Docs

- [**Generation**](docs/workflows.md#generate-a-benchmark) — Turn a TOML workflow into a company, task plans, and runnable scenarios.
- [**Configuration**](docs/workflows.md#configure-models) — Choose models, app simulators, company policies, and write permissions.
- [**Task design**](docs/workflows.md#generate-task-plans) — Target specific behaviors and control how many tasks and variants Studio generates.
- [**MCP**](docs/workflows.md#serve-over-mcp) — Connect an agent to a whole world or the tools allowed for one scenario.
- [**Evaluation**](docs/workflows.md#evaluate-a-published-bundle) — Run a benchmark with your preferred framework and inspect scores and traces.
- [**Custom verifiers**](docs/workflows.md#use-your-own-verifier) — Supply your own checks or judge through the Python SDK.
- [**Publishing**](docs/workflows.md#publish-a-benchmark) — Share a benchmark as a standalone Git repository.
- [**Architecture**](docs/architecture.md) — Learn how Studio validates tools, isolates attempts, and tests graders through replay.

## Contributing

We welcome bug reports, new behaviors, integrations, and documentation improvements. [Open an issue](https://github.com/eredoai/agent-world-studio/issues) to report a bug or propose a feature. For code changes, open a draft pull request, link any related issue, and describe the checks you ran.

### Pre-commit hooks

Install the [Ruff hooks](.pre-commit-config.yaml) once per checkout to format and lint staged Python files.

```sh
uv run --locked pre-commit install
```

### Tests

After [setup](#setup), run the suite without app simulators or choose a subset.

```sh
uv run --locked pytest -m 'not provider'                    # All non-provider tests
uv run --locked pytest tests/unit -m 'not provider'         # Unit tests
uv run --locked pytest tests/integration -m 'not provider'  # Integration tests
```

See the [CI workflow](.github/workflows/python-checks.yml) for provider, Halo, and publication checks.

## License

Studio’s original code is licensed under the [Apache License 2.0](LICENSE). [Halo](environments/agent_world_studio_halo/LICENSE) and [htmx](src/agent_world_studio/dashboard/static/htmx.LICENSE) retain their own terms.
