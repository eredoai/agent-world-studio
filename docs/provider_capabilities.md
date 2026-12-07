# Provider capabilities

A world selects one simulator. Each episode owns a fresh SQLite business database and an isolated native simulator session. The SQLite store and provider seeds use separate formats.

| Capability exercised by tests | AutomationBench | env0 |
|---|---|---|
| Native email and messaging fixtures, read, send, inspect, reset, isolated sessions | Gmail and Slack | Gmail and Slack |
| Gmail threaded reply as an approved named tool | Supported by the native reply operation | The adapter currently exposes list, get and send |
| Additional application selection | Atlas exercises HubSpot and Google Sheets catalog discovery | Gmail and Slack only |
| Startup state | In-process deep copy of the selected native seed | One local process and private Unix socket per app with a native snapshot |
| Application configuration | Empty settings | Empty settings |

Discovery describes selected app tools and parameters. Provider return schemas can be absent. Task planning admits operations for which the pinned simulator's return fields are exercised by the capability tests. Review the actual tool catalog of the world before approving its revision. Scenario execution checks the selected tool schemas again when opening a session.

Run the shared behavior tests with the pinned dependencies:

```sh
uv run --locked --extra generation --extra runtime --extra automationbench --extra env0 \
  pytest tests/providers tests/integration/test_task_plan_capabilities.py
```
