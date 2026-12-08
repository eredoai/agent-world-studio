# Provider integration and portability

AutomationBench runs in process. The adapter derives parameter schemas from the registered actions of the pinned revision, selects native state fields, and commits a copy of the working state only after a successful action. The adapter excludes external model actions. The hand-authored fixture and provider tests exercise seeding, inspection, selected-app restrictions, reads, writes, failure handling and reset. [Adapter](../src/agent_world_studio/app_providers/automationbench.py) · [Fixture](../tests/fixtures/automationbench_seed.json) · [Tests](../tests/providers/test_automationbench.py)

env0 runs its Gmail and Slack apps over private Unix sockets in per-session temporary directories. The application launcher redirects env0's snapshot directory to the session-owned directory and uses each app's reset/state administration endpoints. Cleanup stops the owned processes. Public tool calls use the advertised operations. [Launcher](../src/agent_world_studio/app_providers/env0_server.py) · [Fixture](../tests/fixtures/env0_seed.json) · [Shared portability tests](../tests/providers/test_provider_portability.py)

| Package | Revision verified in the installed Git distribution | License in the pinned upstream source |
|---|---|---|
| AutomationBench 1.0.6 | `4a8e1061254004d9dac807054eed33fad7d1ff14` | [MIT](https://github.com/zapier/AutomationBench/blob/4a8e1061254004d9dac807054eed33fad7d1ff14/LICENSE) |
| env0 mock-gmail and mock-slack 0.1.0 | `a292cc5aae29b12a0779da895616175485a526af` | [GNU AGPL v3](https://github.com/benchflow-ai/env0/blob/a292cc5aae29b12a0779da895616175485a526af/LICENSE) |

## W8 evidence

The Stage 03 review run used the same logistics business seed as W7 and mapped the overlapping email and messaging categories to env0. The runtime checkpoint published revision `44a6b475d8403d5321bcda30dcd4bd876abcaf691444d2f2f330df68d65bd731` under `outputs/stage-03-review/worlds/atlas_env0/`. The saved report records the unavailable preferred categories. The shared portability tests opened two sessions from native Gmail/Slack fixtures, mutated the first, checked the second, reset to baseline, and checked cleanup.

```sh
uv run --locked --extra generation --extra env0 agws generate-world \
  --config configs/examples/logistics.env0.toml --output outputs/worlds/new_atlas_env0
uv run --locked --extra generation --extra automationbench --extra env0 --extra runtime \
  pytest tests/providers tests/integration/test_world_runtime.py tests/integration/test_world_services.py
```

The provider extras pin upstream Git revisions. When an installer records the Git commit, Studio checks it before loading the adapter. For a wheel installed from a file or an offline package index, Studio can also recognize the reference build by hashing the simulator's installed module files, package metadata and console entry points. This lets an offline worker run the same simulator after the installer discards the Git origin. A different recorded commit or a modified wheel fails verification. [Provider pins](../src/agent_world_studio/app_providers/revisions.py) · [Capability matrix](provider_capabilities.md)
