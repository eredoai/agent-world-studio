# First-provider world validation

The current single-file YAML workflow generated two domains using `gpt-5.6-luna` and AutomationBench at `4a8e1061254004d9dac807054eed33fad7d1ff14`. Both runtime reports passed after the saved catalog was checked in a fresh session.

| Domain | Entry point | World revision | Local artifact under `outputs/stage-03-review/worlds/` |
|---|---|---|---|
| Atlas Logistics | `agws generate-world` | `eb1375385754b2a26529b5dc74aece98a6bc3ed484ffb4b431004e0ab41f5b23` | `atlas_logistics_cli/` |
| Harbor Retail | Python `generate_world` | `2800067554784f71cac338d15c1b691b8ed231e7e3b6bba459bf176ec660390c` | `harbor_retail_sdk/` |

The original local service on port 8000 closed model requests without a response. The live review used a separate instance of the same local server on port 18001 with its configured Codex executable available. Saved diagnostic artifacts for the initial failure are in `outputs/stage-03-review/worlds/atlas_logistics/`. Supply a reachable base URL in the generation settings to repeat the run.

```sh
uv run --locked --extra generation --extra automationbench agws generate-world \
  --world configs/examples/logistics.yaml --output outputs/worlds/new_atlas
uv run --locked --extra generation --extra automationbench python -c \
  'import asyncio; from agent_world_studio import generate_world; print(asyncio.run(generate_world(config="configs/examples/retail.yaml", output_dir="outputs/worlds/new_retail")))'
```

Downstream live planning used a separately reviewed Atlas test copy at revision `de28882f23bb139e572f8e567a2aea38556640cf0d6e9bf5c5880abec8b8bc17`. Review approval is bound to that exact catalog. See the [portability report](provider_integration.md) for W8.

The release check also installed a non-editable copy with only the AutomationBench and runtime extras in a separate environment. From outside the checkout, with the generation credential removed, it loaded each world and called its generated customer search tool on a fresh database. Both returned an empty record list and a null pagination cursor. The process never imported the generation model client.
