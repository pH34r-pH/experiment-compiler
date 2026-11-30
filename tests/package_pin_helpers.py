"""Helpers shared by the package-pin tests: staging an example recipe with an optional ``expectedPackage``, and the command line."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def stage_example(directory: Path, example: str, **expected) -> Path:
    """Copy ``examples/<example>`` under ``directory``; when ``expected`` is given set the recipe's ``expectedPackage``; return the recipe path."""
    destination = directory / f"{example}-{len(list(directory.iterdir()))}"
    shutil.copytree(ROOT / "examples" / example, destination)
    path = destination / "experiment.json"
    if expected:
        recipe = json.loads(path.read_text(encoding="utf-8"))
        recipe["expectedPackage"] = expected
        path.write_text(json.dumps(recipe, indent=2), encoding="utf-8")
    return path


def run_cli(directory: Path, *args: str) -> subprocess.CompletedProcess:
    """Run ``python -m experiment_compiler`` against this checkout, with ``directory`` as the working directory."""
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    return subprocess.run([sys.executable, "-m", "experiment_compiler", *args], capture_output=True, text=True, env=env, cwd=directory)
