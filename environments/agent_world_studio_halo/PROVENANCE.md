# Native Halo evaluation

This adapter installs the White Circle Halo 1.3.0 distribution pinned to commit `f655b42ed2d5d052d27e7cd87b4c679e002b0fc6`. Its locked CPU dependencies include the native CLI, environment registry, dataset loader and OpenAI client. Halo runs under CPython 3.12. Each attempt launches the published collection’s CPython 3.13 Studio worker for its seeded simulators and shared grader. Both interpreters must be installed. [Upstream revision](https://github.com/whitecircle/halo/tree/f655b42ed2d5d052d27e7cd87b4c679e002b0fc6)

Halo's distribution wheel includes the CLI and evaluation modules. Its `halo run` command discovers scripts under `--root`. The adapter supplies `scripts/environments/eval_env.py` for this lookup, registers the `studio` environment, and projects each selected scenario into one local JSONL dataset for the generic evaluator. It saves the native trajectory and tool schema under `results/<run>/halo/<scenario>/trajectory.jsonl`. The recipient launcher invokes the same CLI command. [Upstream CLI](https://github.com/whitecircle/halo/blob/f655b42ed2d5d052d27e7cd87b4c679e002b0fc6/halo/cli.py)

Two modules in `agent_world_studio_halo/` derive from this revision. They carry the accompanying Halo License and Apache License.

- `eval_contract.py` defers imports of training configuration classes and weight synchronization code until a training YAML is loaded. Upstream imports Triton kernels at module load time. A Studio evaluation uses a standalone rollout configuration. [Upstream eval_contract.py](https://github.com/whitecircle/halo/blob/f655b42ed2d5d052d27e7cd87b4c679e002b0fc6/halo/entrypoints/eval_contract.py)
- `generic_env_eval.py` imports that CPU-compatible contract, closes the model client after the rollout, and applies the selected episode timeout. It uses upstream Halo's environment registry, column loader, rollout collector, report and trajectory format. The adapter selects local-only dataset loading and forwards per-response token counts and pricing to the Studio recorder. [Upstream generic_env_eval.py](https://github.com/whitecircle/halo/blob/f655b42ed2d5d052d27e7cd87b4c679e002b0fc6/halo/entrypoints/generic_env_eval.py)

The standalone Sales Bench prototype carries a separate CPython 3.13 port of Halo's rollout modules. Published collections use the pinned CPython 3.12 installation above.
