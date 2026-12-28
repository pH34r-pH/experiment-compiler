"""Stream the original sorted, level-nine ZIP encoding, independent of pins."""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path
from typing import BinaryIO

EPOCH = (1980, 1, 1, 0, 0, 0)
LEVEL = 9


def _member(name: str, size: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, EPOCH)
    info.create_system = 3
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    info.file_size = size
    # ZipFile.open with a supplied ZipInfo ignores the archive's compresslevel.
    # Python 3.13 made this per-member setting public.
    if sys.version_info >= (3, 13):
        info.compress_level = LEVEL
    else:
        # Validated on Python 3.11.4 through 3.12; ZipInfo has no public per-member setting there.
        info._compresslevel = LEVEL
    return info


def write_zip(target: BinaryIO, sources: dict[str, Path], manifest_name: str, manifest: bytes) -> None:
    """Write to a seekable target so zipfile patches headers in place.

    Every size is known before opening the member. Use zipfile's size-based
    ZIP64 selection, just as when writing the same member with writestr.
    """
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=LEVEL,
                         allowZip64=True) as archive:
        for name in sorted([*sources, manifest_name]):
            if name == manifest_name:
                archive.writestr(_member(name, len(manifest)), manifest, compresslevel=LEVEL)
                continue
            source = sources[name]
            with source.open("rb") as src, archive.open(_member(name, source.stat().st_size), "w") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
