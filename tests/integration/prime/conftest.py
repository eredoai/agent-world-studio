import shutil
from pathlib import Path

import pytest


@pytest.fixture
def relocated_bundle(generated_bundle: Path, tmp_path: Path) -> Path:
    return shutil.copytree(generated_bundle, tmp_path / "relocated")
