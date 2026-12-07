# Stage 03 Data Designer evaluation

Keep `scenarios.backend: python`. NVIDIA Data Designer 1.1.0 produced valid content for the dispatch-note family and generated two rows concurrently. Its engine requires `mcp>=1.30.0,<2`, while Agent World Studio's runtime requires `mcp==2.2.0`. Supporting both would require a separate generation environment and a data exchange boundary. The Python materializer already supplies the IDs, relationships, provider seeds and verification needed by this family. [Pinned Data Designer release](https://pypi.org/project/data-designer/1.1.0/) · [Engine dependency metadata](https://pypi.org/pypi/data-designer-engine/1.1.0/json) · [Runtime dependencies](../pyproject.toml)

## Generating dispatch text for two scenarios

The probe used the Atlas Logistics fixture, the `dispatch_notes` family and the same local OpenAI-compatible endpoint (`gpt-5.6-luna`, temperature setting 0.2). Each generator received the same instructions and produced a customer name, an initial request, and a revised dispatch confirmation. The Python loop and Data Designer's ordered seed dataset used the same two statuses, shipped and paid. Data Designer validated a structured column against a Pydantic schema. Both sets of rows then went through the project's materializer, real AutomationBench Gmail evidence, SQLite business store and verifier. [Probe](../examples/data_designer_spike.py) · [Task family](../tests/fixtures/task_plans/atlas_logistics/tasks.json)

Each row in this comparison represents one scenario. The three generated text fields were bundled into one model request per row. Data Designer’s `EnvironmentResolver` read `GENERATION_API_KEY` from the environment. The local HTTP server accepts any nonempty placeholder from the client and runs the machine’s authenticated Codex CLI for the actual inference. Replaying the saved rows requires no model credentials.

| Measured on December 7, 2026 | Python structured client | Data Designer 1.1.0 |
|---|---:|---:|
| Model requests | 2 | 2 |
| Generated rows accepted by replay | 2 of 2 | 2 of 2 |
| Content generation, second run | 19.02 s | 10.61 s |
| Content generation, first run | 21.01 s | 42.55 s |
| Materialize and replay two saved rows, second run | 0.38 s | 0.36 s |
| Structural workflows exercised | 1 | 1 |

Data Designer reported 10.1 seconds of generation work in its second run. The Python client performed sequential requests. The timings include imports and local initialization after the probe starts. These two runs do not estimate throughput at scale. The endpoint supplied no token usage or billing data. The isolated Data Designer installation added 91 packages on CPython 3.13.18.

Every saved row produced a reference score of 1 and scores of 0 for no operation, a wrong outcome and an unrelated mutation. Each approach exercised both branches and varied the generated text within one workflow. The probe calls per-scenario materialization with the checked-in world fixture and a fixed negative-case value. Production bundle publication uses the reviewed-world and task-plan checks in `generate-scenarios`.

The timing table records the paired live comparison. A separate offline replay of those saved rows with the final materializer and its neutral Gmail subjects reproduced all four scores for every scenario. Each two-row replay took 0.35 seconds. The following prefixes identify the resulting state revisions.

| Order status | Python | Data Designer |
|---|---|---|
| Shipped | `cfbe450b901c` | `473b526dab47` |
| Paid | `d337d9758e91` | `9790ea38c73f` |

## Generating orders within one scenario

A separate offline check exercised ordinary business records at two sizes. Plain Python used a seeded random generator. Data Designer 1.1.0 used a UUID sampler for the order ID and category samplers for the customer ID and order status, with an empty model configuration. Both drew customer IDs from the same six fictional customers and statuses from `paid` and `shipped`. Outbound connections were blocked during generation.

| Orders requested per scenario | Plain Python | Data Designer samplers | LLM requests |
|---|---|---|---:|
| 1 | 1 order, 1 linked customer | 1 order, 1 linked customer | 0 each |
| 50 | 50 orders, 6 linked customers | 50 orders, 6 linked customers | 0 each |

All four datasets loaded into the Atlas fixture’s SQLite schema. Order IDs were unique, every customer reference resolved, and the 50-order samples contained both statuses. This check covers row generation and relational integrity. It did not measure agent performance on a 50-order search or replay a new task.

For a reply task, seed the target thread and the customer or order the agent must consult. A search task can add 49 plausible alternatives if identifying the target is part of the assignment. Both sizes can use code for IDs, names, statuses, dates and relationships. A model call is useful when the task benefits from original correspondence. The production materializer currently asks the model for descriptive fields and evidence, then builds the typed records and native app seeds in Python. The 50-order check is a standalone experiment.

## Reproduce

From the checkout, replay the saved rows using the project environment. These two commands use the real provider and make no model requests.

```sh
uv run --locked --extra automationbench --extra generation examples/data_designer_spike.py replay examples/data_designer_rows/python-measured.json
uv run --locked --extra automationbench --extra generation examples/data_designer_spike.py replay examples/data_designer_rows/designer-measured.json
```

To regenerate the comparison, set `GENERATION_API_KEY` for your local server. Set `endpoint` to its OpenAI-compatible base URL. The probe uses `gpt-5.6-luna` and creates new output files on each run.

```sh
probe_dir=$(mktemp -d)
endpoint=http://127.0.0.1:18001/v1
uv init --bare --python 3.13 "$probe_dir"
uv add --project "$probe_dir" --python 3.13 'data-designer==1.1.0'
uv run --locked --extra generation examples/data_designer_spike.py python "$probe_dir/python.json" --endpoint "$endpoint"
DATA_DESIGNER_HOME="$probe_dir/settings" NEMO_TELEMETRY_ENABLED=false uv run --project "$probe_dir" --locked examples/data_designer_spike.py designer "$probe_dir/designer.json" --endpoint "$endpoint"
uv run --locked --extra automationbench --extra generation examples/data_designer_spike.py replay "$probe_dir/python.json"
uv run --locked --extra automationbench --extra generation examples/data_designer_spike.py replay "$probe_dir/designer.json"
```
