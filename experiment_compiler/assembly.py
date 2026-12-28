"""Shared deterministic source-closure assembly for lifecycle artifacts."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from .core import (
    MANIFEST,
    _publish_new_file,
    canonical,
    compile_package,
    sha256,
    unique_paths,
)


def compile_source_closure(temporary: Path, output: Path, source_directory: Path,
                           files: dict[str, bytes], recipe: dict,
                           package_name: str) -> dict:
    """Compile a source closure and publish it with a new, exclusive package."""
    unique_paths([MANIFEST, "experiment.json", *files])
    stage = temporary / "source"
    stage.mkdir()
    members = []
    for package_path, data in sorted(files.items()):
        target = stage.joinpath(*package_path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        members.append({
            "path": package_path,
            "source": package_path,
            "sha256": sha256(data),
            "size": len(data),
        })

    compiled_recipe = {
        key: value for key, value in recipe.items()
        if key not in {"members", "expectedPackage"}
    }
    compiled_recipe["members"] = members
    recipe_path = stage / "experiment.json"
    recipe_path.write_bytes(canonical(compiled_recipe))

    temporary_package = temporary / package_name
    result = compile_package(recipe_path, temporary_package)
    compiled_recipe["expectedPackage"] = {
        "sha256": result["packageSha256"],
        "size": result["packageSizeBytes"],
    }
    recipe_path.write_bytes(canonical(compiled_recipe))

    if source_directory.exists():
        raise FileExistsError(f"Source directory already exists: {source_directory}")
    source_directory.parent.mkdir(parents=True, exist_ok=True)
    source_staging = Path(tempfile.mkdtemp(prefix=".compiled-experiment-source-", dir=source_directory.parent))
    source_published = False
    try:
        shutil.copytree(stage, source_staging, dirs_exist_ok=True)
        os.replace(source_staging, source_directory)
        source_published = True
        _publish_new_file(temporary_package, output)
    except BaseException:
        if source_published:
            shutil.rmtree(source_directory, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(source_staging, ignore_errors=True)
    return result
