# Limit model spending

Studio can share a private SQLite ledger across generation, control replays and Inspect evaluations. Use an endpoint that returns non-streaming Chat Completions with `usage.cost` in USD, `usage.prompt_tokens` and `usage.completion_tokens`. A local proxy that omits usage cannot supply measured costs. Custom generators and the Prime and Halo runners reject configured budgets.

## Before dispatch

Determine the maximum possible charge for one request, including the full input context, maximum completion, provider routing and fees. Use provider-side pricing and account restrictions to enforce that bound. The ledger limits what Studio dispatches. It cannot prevent a provider from charging more than the amount reserved for a request already sent.

Create a new ledger outside the input world, plans, bundles, checkpoints and shared artifacts. Run the following in `uv run --extra generation python` and enter the approved limits. Use a separate ledger per experiment. Keep the same file across retries and resumes.

```python
from decimal import Decimal
from pathlib import Path
from agent_world_studio.llm.budget import create_budget, spending_report

path = Path("experiment.sqlite").resolve()
create_budget(
    path,
    total_usd=Decimal(input("Total USD > ")),
    request_usd=Decimal(input("Maximum USD per HTTP call > ")),
    scenario_usd=Decimal(input("Maximum USD per scenario per phase > ")),
    max_requests=int(input("Maximum HTTP calls including retries > ")),
    max_tokens=int(input("Maximum completion tokens per call > ")),
)
print(path)
```

Set `budget_file` to this absolute path under each workflow table you want metered. For example, to meter only evaluation, add the following settings alongside the solver model and endpoint.

```toml
[evaluation]
backend = "inspect-ai"
budget_file = "/absolute/path/to/experiment.sqlite"
max_concurrency = 1
```

Set a distinct judge in `[evaluation.judge]`. The judge shares the solver's allowance. Set `generation.budget_file` to meter the built-in authoring client. A single ledger can cover both phases. Each phase counts all requests for the same scenario ID together, including retries. World, planning and background work draw from the total allowance. Set generation concurrency in the [workflow](workflows.md#generate-scenarios) and use `--checkpoint-dir` for recoverable scenario generation.

## Accounting and recovery

Each dispatch reserves the full per-request amount in a transaction and consumes one request slot. The client bounds the completion length. A measured response returns unused funds and records the charge rounded up to the nearest billionth of a dollar. Invalid drafts, repairs, semantic decisions and rejected candidates all consume their actual reported costs. A non-success HTTP error retains the whole reservation as unknown. Missing usage on success, transport interruption or a charge above the reservation stops further dispatch. A hard process exit leaves any outstanding reservations charged against the available allowance.

If a worker cannot reserve its next request, generation drains other active candidates and saves completed checkpoints. An interrupted evaluation keeps its prior grades. A blocked solver or judge attempt remains unscored. Resolve unconfirmed costs against the provider before allocating more funds. A new ledger starts a separate budget.

Inspect the ledger with `print(spending_report(path))`. Each stage reports measured, unknown and outstanding requests separately. For a run with complete billing, divide total measured generation spend including rejected work by accepted cases. Divide solver and judge spend including abandoned attempts by completed grades. Treat either ratio as unknown if billing is incomplete or its denominator is zero. The ledger stores counts, model names, scenario IDs, timings and charges. It excludes API keys, prompts, tool payloads and completions.
