"""Shared source path containment checks for recipe-owned files."""
from __future__ import annotations

from pathlib import Path

from .archive_policy import PackageError


def resolve_source_path(root: Path, relative: str) -> Path:
    """Resolve a canonical recipe-relative path, rejecting symlinks and escapes."""
    from .core import safe_path

    resolved_root = root.resolve()
    path = resolved_root
    for part in safe_path(relative).split("/"):
        path = path / part
        if path.is_symlink():
            raise PackageError(f"Source symlinks are not permitted: {relative}")
    if not path.resolve().is_relative_to(resolved_root):
        raise PackageError("Source escapes recipe directory")
    return path
