"""Evaluate Studio's validated company bundle with Halo's native environment runner."""

import os
from pathlib import Path

# The dataset is a local projection of a validated Studio bundle.
os.environ["HF_DATASETS_OFFLINE"] = "1"


if __name__ == "__main__":
    from agent_world_studio_halo.native import main

    main(Path(__file__).resolve().parents[2])
