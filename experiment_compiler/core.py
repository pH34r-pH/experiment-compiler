"""Compile reviewed local files; verify bytes without executing package contents.

poc-v1 preserves the historical packaging envelope. Scientific semantics remain
in the supplied standards documents, not in this build recipe or in Python code.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import platform
import re
import shutil
import stat
import struct
import tempfile
import time
import unicodedata
import zipfile
import zlib
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from . import __version__
from .archive_policy import ArchiveMemberReader, PackageError as PackageError, PackageReadPolicy

MANIFEST = "experiment-package-manifest.json"
SHA256 = re.compile(r"[0-9a-f]{64}")
SHA1 = re.compile(r"[0-9a-f]{40}")
FAMILY_URL_PREFIX = "https://experiments.tyharbin.com/#family-"
FAMILY_ID = re.compile(re.escape(FAMILY_URL_PREFIX) + r"[a-z0-9]+(?:-[a-z0-9]+)*")
EPOCH = (1980, 1, 1, 0, 0, 0)
_LFS_POINTER_MAX_BYTES = 1024
_LFS_VERSION_LINES = {
    b"version https://git-lfs.github.com/spec/v1",
    b"version https://hawser.github.com/spec/v1",
    b"version http://git-media.io/v/2",
}
_LFS_EXTENSION_LINE = re.compile(rb"ext-[0-9]-[A-Za-z0-9_][A-Za-z0-9_.-]* sha256:[0-9a-f]{64}")
_UNSAFE_PATH_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
# Microsoft's naming rules list CON, PRN, AUX, NUL, COM0-COM9 and LPT0-LPT9 (and the superscript digits 1-3) as reserved.  COM0 and
# LPT0 are the contested part: some Windows builds still create files with those names, but the documented rule reserves them, and a
# package must extract everywhere, so they are refused.
_WINDOWS_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    prefix + digit for prefix in ("COM", "LPT") for digit in "0123456789¹²³"
}
# No mainstream file system stores a path component longer than this: ext4 and APFS allow 255 UTF-8 bytes, NTFS 255 UTF-16 units
# (never more than the UTF-8 byte count), so a longer name cannot be extracted anywhere.  Total path length depends on where the
# package is extracted (Windows without long-path support allows 260 characters in all) and is deliberately not limited here.
_MAX_PATH_COMPONENT_BYTES = 255


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: Any) -> bytes:
    """The compiler's own deterministic JSON encoding, which package digests and manifest equality depend on.

    It is ``json.dumps(value, sort_keys=True, indent=2, allow_nan=False)`` plus a trailing newline, encoded as UTF-8.  It is **not**
    RFC 8785 (JCS): non-ASCII is ``\\u``-escaped, keys sort by code point, floats use Python's repr (``1e+16``, ``-0.0``).  Do not
    compare its digests with JCS digests.  Changing it would change every package digest, so it is pinned by golden vectors in
    ``tests/test_canonical_json.py``.
    """
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _pairs(items: list[tuple[str, Any]]) -> dict:
    result: dict = {}
    for key, value in items:
        if key in result:
            raise PackageError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise PackageError(f"Non-finite JSON number: {value}")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise PackageError("Non-finite JSON number")
    return number


def json_value(data: bytes | bytearray) -> Any:
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_constant=_constant, parse_float=_finite_float)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise PackageError(f"Invalid JSON: {exc}") from exc


def bounded_read(path: Path, maximum: int | None = None) -> bytes:
    """Read a regular file, optionally under an explicit caller-owned resource budget.

    Experiment Compiler does not impose a format-level byte ceiling. Callers such
    as execution-log collection may supply an operational budget; compile/verify
    use no implicit maximum.
    """
    if path.is_symlink() or not path.is_file():
        raise PackageError(f"Expected regular file: {path}")
    with path.open("rb") as stream:
        if maximum is None:
            return stream.read()
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise PackageError(f"File exceeds caller resource budget of {maximum} bytes: {path.name}")
    return data


def sha256_file(path: Path) -> str:
    """Hash a regular file incrementally without imposing an artifact-size limit."""
    if path.is_symlink() or not path.is_file():
        raise PackageError(f"Expected regular file: {path}")
    with path.open("rb") as stream:
        digest, _ = _hash_stream(stream)
    return digest


def safe_path(value: Any) -> str:
    if (not isinstance(value, str) or not value or len(value) > 1024 or
            any(unicodedata.category(c) in _UNSAFE_PATH_CATEGORIES for c in value) or
            any(c in value for c in '\\:*?"<>|') or
            any(p in ("", ".", "..") or p.endswith((".", " ")) for p in value.split("/"))):
        raise PackageError(f"Unsafe or noncanonical relative path: {value!r}")
    if any(p.partition(".")[0].upper() in _WINDOWS_DEVICE_NAMES for p in value.split("/")):
        raise PackageError(f"Nonportable path: {value!r}")
    if any(len(p.encode("utf-8")) > _MAX_PATH_COMPONENT_BYTES for p in value.split("/")):
        raise PackageError(f"Nonportable path component (over {_MAX_PATH_COMPONENT_BYTES} bytes): {value[:80]!r}")
    return value


def unique_paths(names: list[str]) -> None:
    names_by_key: dict[str, str] = {}
    for name in names:
        safe_path(name)
        key = unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())
        if key in names_by_key:
            raise PackageError(f"Duplicate or case-colliding path, including canonical equivalents: {name!r}")
        names_by_key[key] = name
    for key, name in names_by_key.items():
        parts = key.split("/")
        if any("/".join(parts[:n]) in names_by_key for n in range(1, len(parts))):
            raise PackageError(f"File/directory path collision: {name!r}")


def _digest(value: Any) -> bool:
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def _size(value: Any) -> bool:
    return type(value) is int and value >= 0


def validate_header(header: Any) -> str:
    historical = {"schemaVersion", "packageType", "status", "source", "standards", "evidence"}
    compiled = historical | {"profile"}
    lifecycle = {"schemaVersion", "packageType", "profile", "source", "standards", "evidence"}
    if not isinstance(header, dict) or set(header) not in (historical, compiled, lifecycle):
        raise PackageError("Manifest header has unexpected or missing fields")
    if set(header) == historical:
        if type(header["schemaVersion"]) is not int or header["schemaVersion"] != 1:
            raise PackageError("Unsupported manifest schema version")
        if (header["packageType"] != "experiment-compiler-qualification-candidate" or
                header["status"] != "qualification-candidate"):
            raise PackageError("Unsupported poc-v1 manifest profile")
        profile = "poc-v1"
    elif set(header) == compiled:
        if type(header["schemaVersion"]) is not int or header["schemaVersion"] != 1:
            raise PackageError("Unsupported manifest schema version")
        if (header["profile"] != "compiled-experiment-v1" or
                header["packageType"] != "compiled-experiment" or
                header["status"] != "reproducible"):
            raise PackageError("Unsupported compiled experiment manifest profile")
        profile = "compiled-experiment-v1"
    else:
        if type(header["schemaVersion"]) is not int or header["schemaVersion"] != 2:
            raise PackageError("Unsupported lifecycle manifest schema version")
        if (header["profile"] != "compiled-experiment-lifecycle-v1" or
                header["packageType"] != "compiled-experiment"):
            raise PackageError("Unsupported lifecycle Compiled Experiment profile")
        profile = "compiled-experiment-lifecycle-v1"
    source = header["source"]
    if (not isinstance(source, dict) or set(source) != {"repository", "commit"} or
            not isinstance(source["repository"], str) or not source["repository"] or
            not isinstance(source["commit"], str) or not SHA1.fullmatch(source["commit"])):
        raise PackageError("Source must declare a repository and full commit SHA")
    if not isinstance(header["standards"], dict) or not isinstance(header["evidence"], dict):
        raise PackageError("Standards and evidence must be JSON objects")
    return profile


def _validate_related_articles(related_articles: Any) -> None:
    if not isinstance(related_articles, list):
        raise PackageError("relatedArticles must be a list")
    for article in related_articles:
        if (not isinstance(article, dict) or set(article) != {"title", "url", "sourceCommit"} or
                not isinstance(article["title"], str) or not article["title"].strip() or
                not isinstance(article["url"], str) or not isinstance(article["sourceCommit"], str) or
                not re.fullmatch(r"[0-9a-f]{40}", article["sourceCommit"])):
            raise PackageError("Related article requires a title, URL and exact source commit")
        # Match the raw URL: URL parsers can silently strip control characters.
        if not re.fullmatch(r"https://tyharbin\.com/articles/[a-z0-9-]+/", article["url"]):
            raise PackageError("Related article URL must be a canonical tyharbin.com article route")


def _validate_is_part_of(is_part_of: Any) -> None:
    if (not isinstance(is_part_of, dict) or set(is_part_of) != {"@id", "@type", "name"} or
            is_part_of.get("@type") != "CreativeWork" or
            not isinstance(is_part_of.get("name"), str) or not is_part_of["name"].strip()):
        raise PackageError("isPartOf must declare exactly @id, @type, and a nonblank name")
    identifier = is_part_of["@id"]
    if (not isinstance(identifier, str) or len(identifier) > 80 or
            FAMILY_ID.fullmatch(identifier) is None):
        raise PackageError("isPartOf @id must be a canonical bounded family URL")


def _validate_archival_release(archival_release: Any) -> None:
    required = {"repository", "releaseTag", "releaseUrl"}
    optional = {"doi", "zenodoRecordUrl"}
    if (not isinstance(archival_release, dict) or not required <= set(archival_release) or
            set(archival_release) - required - optional):
        raise PackageError("archivalRelease has unexpected or missing fields")
    if archival_release["repository"] != "pH34r-pH/compiled-experiments":
        raise PackageError("archivalRelease must reference pH34r-pH/compiled-experiments")
    tag = archival_release["releaseTag"]
    if (not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", tag) or
            "latest" in re.split(r"[-._]", tag.lower())):
        raise PackageError("archivalRelease releaseTag must be an immutable non-latest tag")
    expected_url = f"https://github.com/pH34r-pH/compiled-experiments/releases/tag/{tag}"
    if archival_release["releaseUrl"] != expected_url:
        raise PackageError("archivalRelease releaseUrl must match the exact GitHub release tag URL")
    _validate_archival_citations(archival_release)


def _validate_archival_citations(archival_release: dict) -> None:
    if "doi" in archival_release:
        doi = archival_release["doi"]
        if not isinstance(doi, str) or not re.fullmatch(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", doi):
            raise PackageError("archivalRelease doi must be a valid canonical DOI string")
    if "zenodoRecordUrl" in archival_release:
        record_url = archival_release["zenodoRecordUrl"]
        if not isinstance(record_url, str) or not re.fullmatch(r"https://zenodo\.org/records/[1-9][0-9]*", record_url):
            raise PackageError("archivalRelease zenodoRecordUrl must be a canonical Zenodo record URL")


def _validate_recipe_metadata(recipe: dict) -> None:
    _validate_related_articles(recipe.get("relatedArticles", []))
    if "isPartOf" in recipe:
        _validate_is_part_of(recipe["isPartOf"])
    if "archivalRelease" in recipe:
        _validate_archival_release(recipe["archivalRelease"])


def load_recipe(path: Path) -> dict:
    recipe = json_value(bounded_read(path))
    required = {"buildRecipeVersion", "id", "title", "profile", "manifest", "members"}
    optional = {"expectedPackage", "relatedArticles", "isPartOf", "archivalRelease"}
    if not isinstance(recipe, dict) or not required <= set(recipe) or set(recipe) - required - optional:
        raise PackageError("Recipe has unexpected or missing fields")
    if (type(recipe["buildRecipeVersion"]) is not int or recipe["buildRecipeVersion"] != 1 or
            recipe["profile"] not in {"poc-v1", "compiled-experiment-v1", "compiled-experiment-lifecycle-v1"}):
        raise PackageError("Unsupported recipe version/profile")
    if (not isinstance(recipe["id"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", recipe["id"]) or
            not isinstance(recipe["title"], str) or not recipe["title"]):
        raise PackageError("Recipe requires a portable ID and title")
    if validate_header(recipe["manifest"]) != recipe["profile"]:
        raise PackageError("Recipe profile differs from manifest profile")
    _validate_recipe_metadata(recipe)
    members = recipe["members"]
    if not isinstance(members, list) or not members:
        raise PackageError("Recipe requires a nonempty member list")
    for item in members:
        if (not isinstance(item, dict) or set(item) != {"source", "path", "sha256", "size"} or
                not _digest(item["sha256"]) or not _size(item["size"])):
            raise PackageError("Recipe member must pin source, path, SHA-256 and size")
        safe_path(item["source"])
    unique_paths([MANIFEST] + [item["path"] for item in members])
    _validate_expected_package(recipe.get("expectedPackage"))
    return recipe


def _validate_expected_package(expected: Any) -> None:
    """``expectedPackage`` pins a complete ZIP (``sha256`` + ``size``, a compatibility gate that depends on the DEFLATE
    implementation), a portable content identity (``manifestSha256``, the digest of the manifest member, which does not), or both."""
    if expected is None:
        return
    keys = set(expected) if isinstance(expected, dict) else set()
    if keys not in ({"sha256", "size"}, {"manifestSha256"}, {"sha256", "size", "manifestSha256"}):
        raise PackageError("Invalid expected package identity")
    if "sha256" in keys and (not _digest(expected["sha256"]) or type(expected["size"]) is not int or expected["size"] <= 0):
        raise PackageError("Invalid expected package identity")
    if "manifestSha256" in keys and not _digest(expected["manifestSha256"]):
        raise PackageError("Invalid expected package identity")


def _complete_pin(recipe: dict | None) -> dict | None:
    expected = recipe.get("expectedPackage") if recipe else None
    return expected if expected and "sha256" in expected else None


def _manifest_pin(expected_manifest_sha256: str | None, recipe: dict | None) -> str | None:
    """The manifest digest the caller and the recipe require (they must agree), or None."""
    expected = recipe.get("expectedPackage") if recipe else None
    pins = {pin for pin in (expected_manifest_sha256, expected.get("manifestSha256") if expected else None) if pin is not None}
    if any(not _digest(pin) for pin in pins):
        raise PackageError("Invalid manifest SHA-256 pin")
    if len(pins) > 1:
        raise PackageError("Conflicting manifest SHA-256 pins")
    return next(iter(pins), None)


def manifest_for(recipe: dict) -> dict:
    return {**recipe["manifest"], "members": [
        {key: item[key] for key in ("path", "sha256", "size")}
        for item in sorted(recipe["members"], key=lambda x: x["path"])]}


def _source(root: Path, relative: str) -> Path:
    path = root
    for part in safe_path(relative).split("/"):
        path = path / part
        if path.is_symlink():
            raise PackageError(f"Source symlinks are not permitted: {relative}")
    if not path.resolve().is_relative_to(root):
        raise PackageError("Source escapes recipe directory")
    return path


def _is_git_lfs_pointer(data: bytes | bytearray) -> bool:
    """Identify a Git LFS pointer so its small text is never mistaken for payload bytes."""
    lines = data.splitlines()
    if len(lines) < 3 or bytes(lines[0]) not in _LFS_VERSION_LINES:
        return False
    oid, size = lines[-2:]
    return (oid.startswith(b"oid sha256:") and len(oid) == len(b"oid sha256:") + 64 and
            size.startswith(b"size ") and size[5:].isdigit() and
            all(_LFS_EXTENSION_LINE.fullmatch(line) for line in lines[1:-2]))


def _require_identical(path: Path, data: bytes) -> None:
    if bounded_read(path) != data:
        raise PackageError(f"Output already exists with different bytes: {path}")


def _publish_without_hard_links(temporary: Path, path: Path, data: bytes, *, wait_seconds: float = 30.0) -> None:
    """Exclusive publish for a file system without hard links: a lock file serialises writers of one output path.

    ``exists()`` followed by ``os.replace`` alone would be a check-then-act race that can replace another writer's file.  The lock
    file is created exclusively; while we hold it, nobody else can publish this path.
    """
    lock = path.with_name(path.name + ".write-once.lock")
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            break
        except FileExistsError:
            if path.exists():  # another writer finished while we waited
                _require_identical(path, data)
                return
            if time.monotonic() >= deadline:
                raise PackageError(f"Timed out waiting for another writer of {path}; remove a stale {lock.name} if no compile is running") from None
            time.sleep(0.02)
    try:
        if path.exists() or path.is_symlink():
            _require_identical(path, data)
        else:
            os.replace(temporary, path)
    finally:
        lock.unlink(missing_ok=True)


def write_once(path: Path, data: bytes) -> None:
    """Idempotent for identical bytes; never overwrite a different existing file; never expose a partial file.

    The bytes are written and flushed to a temporary file in the destination directory and then published atomically and
    exclusively (a hard link, or a lock-serialised rename where hard links are unavailable), so a failed or interrupted write leaves
    no output at all and a retry succeeds.  A killed process can leave ``.write-once-*.tmp`` behind; it is safe to delete when no
    compile is running.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        _require_identical(path, data)
        return
    fd, temporary_name = tempfile.mkstemp(prefix=".write-once-", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.link(temporary, path)  # atomic, exclusive, never overwrites
        except FileExistsError:
            _require_identical(path, data)
        except OSError:  # no hard links on this file system
            _publish_without_hard_links(temporary, path, data)
    finally:
        temporary.unlink(missing_ok=True)


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, EPOCH)
    info.create_system = 3
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    return info


def _validate_source_member(root: Path, item: dict) -> Path:
    source = _source(root, item["source"])
    try:
        size = source.stat().st_size
    except OSError as exc:
        raise PackageError(f"Expected regular file: {source}") from exc
    if source.is_symlink() or not source.is_file():
        raise PackageError(f"Expected regular file: {source}")
    if size != item["size"] or sha256_file(source) != item["sha256"]:
        raise PackageError(f"Source integrity mismatch: {item['source']}")
    if size <= _LFS_POINTER_MAX_BYTES and _is_git_lfs_pointer(bounded_read(source)):
        raise PackageError(f"Git LFS pointer is not the referenced payload: {item['source']}")
    if item["path"].endswith((".json", ".jsonld")):
        if not isinstance(json_value(bounded_read(source)), (dict, list)):
            raise PackageError("JSON members must have an object or array root")
    return source


def _legacy_compatibility_bytes(recipe: dict, root: Path) -> bytes:
    """Preserve byte-identical historical fixtures that already pin whole ZIP bytes."""
    files: dict[str, bytes] = {}
    for item in recipe["members"]:
        source = _validate_source_member(root, item)
        files[item["path"]] = bounded_read(source)
    files[MANIFEST] = canonical(manifest_for(recipe))
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(files.items()):
            archive.writestr(_zip_info(name), data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return target.getvalue()


def _write_streaming_zip(recipe: dict, root: Path, target: Path) -> None:
    sources = {
        item["path"]: _validate_source_member(root, item)
        for item in recipe["members"]
    }
    with zipfile.ZipFile(
        target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9, allowZip64=True
    ) as archive:
        for name, source in sorted(sources.items()):
            info = _zip_info(name)
            size = source.stat().st_size
            info.file_size = size
            with source.open("rb") as src, archive.open(
                info, "w", force_zip64=size >= zipfile.ZIP64_LIMIT
            ) as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
        archive.writestr(
            _zip_info(MANIFEST),
            canonical(manifest_for(recipe)),
            compress_type=zipfile.ZIP_DEFLATED,
            compresslevel=9,
        )


def _files_equal(left: Path, right: Path) -> bool:
    if left.stat().st_size != right.stat().st_size:
        return False
    with left.open("rb") as a, right.open("rb") as b:
        while True:
            a_chunk = a.read(1024 * 1024)
            b_chunk = b.read(1024 * 1024)
            if a_chunk != b_chunk:
                return False
            if not a_chunk:
                return True


def _publish_file_once(source: Path, output: Path, *, reuse_identical: bool = True) -> None:
    """Publish a completed package without overwriting different existing bytes."""
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() or output.is_symlink():
        if reuse_identical and output.is_file() and not output.is_symlink() and _files_equal(source, output):
            return
        raise PackageError(f"Output already exists with different bytes: {output}")
    created = False
    try:
        with source.open("rb") as src, output.open("xb") as dst:
            created = True
            shutil.copyfileobj(src, dst, length=1024 * 1024)
    except BaseException:
        if created:
            output.unlink(missing_ok=True)
        raise


def _pin_mismatch(recipe: dict) -> str:
    """Explain a complete-package pin mismatch: say whether the content identity still matches the manifest pin."""
    manifest_digest = sha256(canonical(manifest_for(recipe)))
    pinned = recipe["expectedPackage"].get("manifestSha256")
    if pinned is None:
        detail = f"this build's manifestSha256 is {manifest_digest}"
    elif pinned == manifest_digest:
        detail = (f"the manifestSha256 {manifest_digest} still matches the pin, so the content identity is intact and only the ZIP "
                  "encoding differs (a different DEFLATE implementation?)")
    else:
        detail = f"the manifestSha256 {manifest_digest} also differs from the pinned {pinned}: the content changed"
    return f"Built ZIP differs from pinned compatibility target; do not update the target blindly ({detail}; zlib {zlib.ZLIB_RUNTIME_VERSION})"


def compile_package(recipe_path: Path, output: Path) -> dict:
    recipe = load_recipe(recipe_path)
    root = recipe_path.parent.resolve()
    expected = recipe.get("expectedPackage")

    # Preserve the historical deterministic ZIP byte layout for ordinary small
    # packages. This threshold chooses an assembly implementation only; it is
    # not an artifact validity limit. Larger packages transparently stream.
    use_legacy_assembly = sum(item["size"] for item in recipe["members"]) <= 64 * 1024 * 1024
    if expected is not None or use_legacy_assembly:
        data = _legacy_compatibility_bytes(recipe, root)
        complete = _complete_pin(recipe)
        if complete is not None and (sha256(data), len(data)) != (complete["sha256"], complete["size"]):
            raise PackageError(_pin_mismatch(recipe))
        report = verify_bytes(data, recipe=recipe)
        write_once(output, data)
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=".experiment-compiler-", suffix=".zip", dir=output.parent
        )
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            _write_streaming_zip(recipe, root, temporary)
            report = verify_package(temporary, recipe=recipe)
            _publish_file_once(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)

    return {
        **report,
        "build": {
            "compilerVersion": __version__,
            "python": platform.python_version(),
            "zlib": zlib.ZLIB_RUNTIME_VERSION,
            "recipeSha256": sha256_file(recipe_path),
            "profile": recipe["profile"],
        },
    }

def _lifecycle_graph(crate: Any) -> tuple[list, dict[str, dict]]:
    if not isinstance(crate, dict) or not isinstance(crate.get("@graph"), list):
        raise PackageError("Lifecycle metadata requires an RO-Crate @graph array")
    graph = crate["@graph"]
    raw_context = crate.get("@context")
    if raw_context not in (
            ["https://w3id.org/ro/crate/1.3/context"],
            ["https://w3id.org/ro/crate/1.3/context", "https://w3id.org/ro/terms/workflow-run/context"]):
        raise PackageError("Lifecycle crate must use the RO-Crate 1.3 context, with Workflow Run context only as needed")
    nodes: dict[str, dict] = {}
    for node in graph:
        if not isinstance(node, dict) or not isinstance(node.get("@id"), str):
            raise PackageError("Every lifecycle graph entity must have a string @id")
        if node["@id"] in nodes:
            raise PackageError(f"Duplicate lifecycle graph @id: {node['@id']}")
        nodes[node["@id"]] = node
    return graph, nodes


def _lifecycle_root(nodes: dict[str, dict]) -> dict:
    root = nodes.get("./")
    if not isinstance(root, dict) or "Dataset" not in _types(root.get("@type")):
        raise PackageError("Lifecycle RO-Crate requires a root Dataset")
    descriptor = nodes.get("ro-crate-metadata.json")
    if (descriptor is None or "CreativeWork" not in _types(descriptor.get("@type")) or
            not isinstance(descriptor.get("about"), dict) or descriptor["about"].get("@id") != "./"):
        raise PackageError("Lifecycle crate requires an RO-Crate metadata descriptor about the root Dataset")
    if not any(ref.get("@id") == "https://w3id.org/ro/crate/1.3" for ref in _as_refs(descriptor.get("conformsTo"))):
        raise PackageError("Lifecycle metadata descriptor must declare RO-Crate 1.3")
    return root


def _lifecycle_protocol(root: dict, nodes: dict[str, dict]) -> Any:
    main = root.get("mainEntity")
    if not isinstance(main, dict) or not isinstance(main.get("@id"), str):
        raise PackageError("Lifecycle root Dataset must identify its main protocol entity")
    protocol = nodes.get(main["@id"])
    if not isinstance(protocol, dict) or not _types(protocol.get("@type")) & {
            "CreativeWork", "ScholarlyArticle", "SoftwareSourceCode"}:
        raise PackageError("Lifecycle mainEntity must be a protocol CreativeWork")
    maturity = protocol.get("creativeWorkStatus")
    if not (isinstance(maturity, str) and maturity.strip()) and not (
            isinstance(maturity, dict) and isinstance(maturity.get("@id"), str)):
        raise PackageError("Protocol CreativeWork must declare Schema.org creativeWorkStatus")
    return maturity


def _measurement_node(value: dict, nodes: dict[str, dict]) -> dict:
    identifier = value.get("@id")
    measurement = nodes.get(identifier) if isinstance(identifier, str) else value
    if (not isinstance(measurement, dict) or "PropertyValue" not in _types(measurement.get("@type")) or
            not isinstance(measurement.get("propertyID"), str) or not measurement["propertyID"].strip() or
            not isinstance(measurement.get("measurementTechnique"), str) or
            not measurement["measurementTechnique"].strip() or "value" not in measurement):
        raise PackageError("Root Dataset variableMeasured must reference documented Schema.org PropertyValue records")
    return measurement


def _measurement_evidence(measurement: dict) -> None:
    amount = measurement["value"]
    if isinstance(amount, bool) or not isinstance(amount, (str, int, float)):
        raise PackageError("Resource PropertyValue must use a number or explicit text such as unknown")
    technique = measurement["measurementTechnique"].strip().casefold()
    if isinstance(amount, str) and amount.strip().casefold() == "unknown":
        if "unitText" in measurement:
            raise PackageError("Unknown resource PropertyValue must not invent a unit or zero quantity")
        return
    if not (isinstance(measurement.get("unitText"), str) and measurement["unitText"].strip()):
        raise PackageError("Numeric resource PropertyValue must declare Schema.org unitText")
    if amount == 0 and any(term in technique for term in ("unknown", "unmeasured", "not measured")):
        raise PackageError("Unknown resource PropertyValue must not be encoded as zero")
    evidence = measurement.get("valueReference")
    if not ((isinstance(evidence, str) and evidence.strip()) or
            (isinstance(evidence, dict) and isinstance(evidence.get("@id"), str))):
        raise PackageError("Numeric resource PropertyValue must link its evidence or estimate basis")


def _resource_measurements(root: dict, nodes: dict[str, dict]) -> list[dict]:
    result = []
    for value in _as_refs(root.get("variableMeasured")):
        measurement = _measurement_node(value, nodes)
        _measurement_evidence(measurement)
        result.append({
            "propertyID": measurement["propertyID"],
            "value": measurement["value"],
            "unitText": measurement.get("unitText"),
            "measurementTechnique": measurement["measurementTechnique"],
            "evidence": measurement.get("valueReference"),
        })
    return result


def _execution_action_nodes(graph: list) -> list[dict]:
    actions = [
        node for node in graph
        if isinstance(node, dict)
        and "CreateAction" in _types(node.get("@type"))
        and node.get("actionStatus") != "https://schema.org/PotentialActionStatus"
    ]
    ids = [node.get("@id") for node in actions]
    if any(not isinstance(value, str) or not value for value in ids) or len(ids) != len(set(ids)):
        raise PackageError("Each execution CreateAction must have a unique @id")
    return actions


def _validate_execution_action(action: dict, nodes: dict[str, dict]) -> None:
    allowed = {
        "https://schema.org/ActiveActionStatus",
        "https://schema.org/CompletedActionStatus",
        "https://schema.org/FailedActionStatus",
    }
    status = action.get("actionStatus")
    if not isinstance(status, str) or status not in allowed:
        raise PackageError("Every CreateAction must carry an explicit Schema.org actionStatus")
    instrument = action.get("instrument")
    if not isinstance(instrument, dict) or not isinstance(instrument.get("@id"), str):
        raise PackageError("Every execution CreateAction must identify its instrument")
    instrument_node = nodes.get(instrument["@id"])
    if instrument_node is None or not ({"SoftwareApplication", "SoftwareSourceCode"} &
                                       _types(instrument_node.get("@type"))):
        raise PackageError("CreateAction instrument must resolve to described executable software")


def _validate_run_profile(root: dict, nodes: dict[str, dict], actions: list[dict]) -> bool:
    run_profile = "https://w3id.org/ro/wfrun/process/0.6"
    declares_run = any(ref.get("@id") == run_profile for ref in _as_refs(root.get("conformsTo")))
    if actions and not declares_run:
        raise PackageError("Execution actions require Process Run Crate 0.6 provenance")
    if declares_run and not actions:
        raise PackageError("Prospective-only crate cannot claim Process Run Crate 0.6 conformance")
    if declares_run:
        profile_node = nodes.get(run_profile)
        if (profile_node is None or profile_node.get("version") != "0.6" or
                "Profile" not in _types(profile_node.get("@type"))):
            raise PackageError("Process Run Crate 0.6 conformance requires its described profile entity")
    return declares_run


def _execution_actions(graph: list, nodes: dict[str, dict], root: dict) -> tuple[list[dict], bool]:
    actions = _execution_action_nodes(graph)
    for action in actions:
        _validate_execution_action(action, nodes)
    return actions, _validate_run_profile(root, nodes, actions)


def _validate_lifecycle_members(graph: list, root: dict) -> None:
    members = {
        node.get("@id")
        for node in graph
        if isinstance(node, dict) and "File" in _types(node.get("@type"))
    }
    for part in _as_refs(root.get("hasPart")):
        identifier = part.get("@id")
        if isinstance(identifier, str) and not identifier.startswith(("#", "http://", "https://")):
            if identifier not in members:
                raise PackageError(f"RO-Crate root hasPart does not resolve to a described File: {identifier}")


def _potential_action_count(graph: list, nodes: dict[str, dict]) -> int:
    potential = []
    for node in graph:
        if not isinstance(node, dict):
            continue
        for ref in _as_refs(node.get("potentialAction")):
            identifier = ref.get("@id")
            action = nodes.get(identifier) if isinstance(identifier, str) else None
            if action is None:
                raise PackageError("potentialAction references a missing graph node")
            if action.get("actionStatus") != "https://schema.org/PotentialActionStatus":
                raise PackageError("Unexecuted potentialAction must use PotentialActionStatus")
            potential.append(action.get("@id"))
    return len(potential)


def validate_lifecycle_crate(crate: Any) -> dict:
    """Validate lifecycle facts without interpreting scientific results."""
    graph, nodes = _lifecycle_graph(crate)
    root = _lifecycle_root(nodes)
    maturity = _lifecycle_protocol(root, nodes)
    resource_measurements = _resource_measurements(root, nodes)
    actions, declares_run = _execution_actions(graph, nodes, root)
    _validate_lifecycle_members(graph, root)
    potential_action_count = _potential_action_count(graph, nodes)
    return {
        "creativeWorkStatus": maturity,
        "attemptCount": len(actions),
        "processRunCrate": declares_run,
        "potentialActionCount": potential_action_count,
        "resourceMeasurements": resource_measurements,
    }


def _types(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {item for item in value if isinstance(item, str)}
    return set()


def _as_refs(value: Any) -> list[dict]:
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _hash_stream(stream: BinaryIO) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def _validate_zip_inventory(infos: list[zipfile.ZipInfo]) -> None:
    if len(infos) < 2:
        raise PackageError("Invalid ZIP member count")
    unique_paths([item.orig_filename for item in infos])
    if any(
        item.filename != item.orig_filename
        or item.is_dir()
        or item.flag_bits & 1
        or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
        or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        for item in infos
    ):
        raise PackageError("Unsupported ZIP member")


def _manifest_inventory(manifest: dict, names: set[str]) -> tuple[str, list[dict]]:
    if not isinstance(manifest, dict) or "members" not in manifest:
        raise PackageError("Missing manifest member inventory")
    profile = validate_header({key: value for key, value in manifest.items() if key != "members"})
    members = manifest["members"]
    if not isinstance(members, list) or not members:
        raise PackageError("Manifest member list must be nonempty")
    for item in members:
        if (
            not isinstance(item, dict)
            or set(item) != {"path", "sha256", "size"}
            or not _digest(item["sha256"])
            or not _size(item["size"])
        ):
            raise PackageError("Malformed manifest member")

    declared_names = [MANIFEST] + [item["path"] for item in members]
    unique_paths(declared_names)
    if set(declared_names) != names:
        raise PackageError("ZIP inventory differs from manifest (missing or unlisted file)")
    return profile, members


def _verify_members(reader: ArchiveMemberReader, by_name: dict[str, zipfile.ZipInfo],
                    members: list[dict], retained_json: set[str]) -> dict[str, Any]:
    documents = {}
    for item in members:
        path = item["path"]
        info = by_name[path]
        if info.file_size != item["size"]:
            raise PackageError(f"Member size mismatch: {path}")
        json_extension = path.endswith((".json", ".jsonld"))
        needs_json = json_extension or path in retained_json
        check_pointer = info.file_size <= _LFS_POINTER_MAX_BYTES
        digest, _, data = reader.read(info, capture=needs_json or check_pointer)
        if digest != item["sha256"]:
            raise PackageError(f"Member integrity mismatch: {path}")
        if check_pointer and _is_git_lfs_pointer(data):
            raise PackageError(f"Git LFS pointer is not the referenced payload: {path}")
        if needs_json:
            document = json_value(data)
            if json_extension and not isinstance(document, (dict, list)):
                raise PackageError("JSON members must have an object or array root")
            if path in retained_json:
                documents[path] = document
            del document, data
    return documents


def _verification_basis(package_sha256: str, package_size: int,
                        expected_sha256: str | None, recipe: dict | None) -> str:
    if expected_sha256 is not None and (not _digest(expected_sha256) or package_sha256 != expected_sha256):
        raise PackageError("Package SHA-256 mismatch")
    expected = _complete_pin(recipe)
    if expected and (package_sha256, package_size) != (expected["sha256"], expected["size"]):
        raise PackageError("Package differs from recipe compatibility target")
    if expected or expected_sha256:
        return "complete-package-sha256"
    return "reviewed-recipe" if recipe else "internal-consistency"


_LOCAL_HEADER = struct.Struct("<4s5H3L2H")  # signature, version, flags, method, time, date, crc, compressed, size, name length, extra length
_CENTRAL_HEADER = struct.Struct("<4s6H3L5H2L")
_END_RECORD = struct.Struct("<4s4H2LH")


def _validate_canonical_layout(archive: zipfile.ZipFile) -> None:
    """Refuse an archive in which any byte is not a member or the directory.

    A ZIP may carry bytes that no member accounts for: an archive comment (up to 64 KiB), data before the first member (a
    self-extracting stub), gaps between members, data after the directory.  Member-level verification cannot see them, so an
    unpinned ``verify`` accepts them.  This check requires the layout the compiler itself writes: members back to back from
    offset 0 with no data descriptors, then the central directory, then an end record with no comment, then end of file.
    ZIP64 archives are refused here (the compiler writes plain ZIP below 4 GiB).
    """
    if archive.comment:
        raise PackageError("Archive carries a comment")
    stream = archive.fp
    if stream is None:  # a ZipFile that was closed
        raise PackageError("Archive is not open")
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    cursor = 0
    for info in sorted(archive.infolist(), key=lambda item: item.header_offset):
        if info.header_offset != cursor:
            raise PackageError(f"Archive has bytes no member accounts for at offset {cursor}")
        stream.seek(info.header_offset)
        raw = stream.read(_LOCAL_HEADER.size)
        if len(raw) != _LOCAL_HEADER.size:
            raise PackageError("Truncated member header")
        signature, _, flags, _, _, _, _, compressed, _, name_length, extra_length = _LOCAL_HEADER.unpack(raw)
        if signature != b"PK\x03\x04":
            raise PackageError(f"Bad member header at offset {info.header_offset}")
        if flags & 0x08:
            raise PackageError("Member uses a data descriptor, which is not canonical layout")
        cursor = info.header_offset + _LOCAL_HEADER.size + name_length + extra_length + compressed
    if cursor != archive.start_dir:
        raise PackageError(f"Archive has bytes no member accounts for at offset {cursor}")
    stream.seek(archive.start_dir)
    for _ in archive.infolist():
        raw = stream.read(_CENTRAL_HEADER.size)
        if len(raw) != _CENTRAL_HEADER.size or raw[:4] != b"PK\x01\x02":
            raise PackageError("Malformed central directory")
        name_length, extra_length, comment_length = struct.unpack("<3H", raw[28:34])
        stream.seek(name_length + extra_length + comment_length, os.SEEK_CUR)
    directory_end = stream.tell()
    stream.seek(directory_end)
    end = stream.read(_END_RECORD.size)
    if len(end) != _END_RECORD.size or end[:4] != b"PK\x05\x06":
        raise PackageError("Archive is ZIP64 or has bytes after the central directory")
    if directory_end + _END_RECORD.size != size:
        raise PackageError("Archive has bytes after its end record")


class _Pins(NamedTuple):
    """The identities a caller pinned: the whole ZIP (hidden bytes included, but DEFLATE-implementation dependent) and the manifest member."""

    sha256: str | None = None
    manifest_sha256: str | None = None


def _verify_archive(archive: zipfile.ZipFile, *, package_sha256: str, package_size: int,
                    pins: _Pins = _Pins(), recipe: dict | None = None,
                    policy: PackageReadPolicy | None = None, canonical_layout: bool = False) -> dict:
    basis = _verification_basis(package_sha256, package_size, pins.sha256, recipe)
    manifest_pin = _manifest_pin(pins.manifest_sha256, recipe)
    reader = ArchiveMemberReader(archive, policy)
    infos = archive.infolist()
    _validate_zip_inventory(infos)
    if canonical_layout:
        _validate_canonical_layout(archive)
    by_name = {item.filename: item for item in infos}
    manifest_digest, _, manifest_raw = reader.read(by_name[MANIFEST], capture=True)
    if manifest_pin is not None:
        if manifest_digest != manifest_pin:
            raise PackageError("Package manifest SHA-256 mismatch")
        if basis != "complete-package-sha256":
            basis = "manifest-sha256"  # a content identity that does not depend on how the ZIP was DEFLATE-encoded
    manifest = json_value(manifest_raw)
    del manifest_raw
    names = set(by_name)
    profile, members = _manifest_inventory(manifest, names)

    from .agent_profiles import agent_record_paths, validate_agent_profiles
    retained_json = agent_record_paths(manifest, names)
    metadata_path = "ro-crate-metadata.json"
    if profile == "compiled-experiment-lifecycle-v1":
        if metadata_path not in names:
            raise PackageError(f"Lifecycle profile requires {metadata_path}")
        retained_json.add(metadata_path)

    documents = _verify_members(reader, by_name, members, retained_json)
    lifecycle_projection = None
    if profile == "compiled-experiment-lifecycle-v1":
        lifecycle_projection = validate_lifecycle_crate(documents[metadata_path])
    if recipe and (profile != recipe["profile"] or canonical(manifest) != canonical(manifest_for(recipe))):
        raise PackageError("Package manifest differs from reviewed recipe")
    agent_projection = validate_agent_profiles(manifest, documents)

    return {
        "schemaVersion": 1,
        "status": "integrity-verified",
        "scope": "package-integrity-only",
        "scientificReproduction": "not-run",
        "profile": profile,
        "packageSha256": package_sha256,
        "packageSizeBytes": package_size,
        "memberCount": len(infos),
        "manifestSha256": manifest_digest,
        "source": manifest["source"],
        "verificationBasis": basis,
        "matchedReviewedRecipe": bool(recipe),
        "matchedExpectedPackage": basis == "complete-package-sha256",
        **({"lifecycle": lifecycle_projection} if lifecycle_projection is not None else {}),
        **({"repositoryAgent": agent_projection} if agent_projection is not None else {}),
    }


def verify_package(package: Path, *, expected_sha256: str | None = None,
                   recipe: dict | None = None, policy: PackageReadPolicy | None = None,
                   expected_manifest_sha256: str | None = None, canonical_layout: bool = False) -> dict:
    """Verify from disk, with optional caller-owned archive budgets.

    ``expected_sha256`` pins the complete ZIP (hidden bytes included, but it depends on the DEFLATE implementation);
    ``expected_manifest_sha256`` pins the manifest member, a content identity that survives re-encoding.
    ``canonical_layout=True`` additionally refuses any byte no member accounts for (see ``_validate_canonical_layout``).
    """
    if package.is_symlink() or not package.is_file():
        raise PackageError(f"Expected regular package file: {package}")
    with package.open("rb") as stream:
        return _verify_file_stream(stream, expected_sha256=expected_sha256, recipe=recipe, policy=policy,
                                   expected_manifest_sha256=expected_manifest_sha256, canonical_layout=canonical_layout)


def _verify_file_stream(stream: BinaryIO, *, expected_sha256: str | None = None,
                        recipe: dict | None = None, policy: PackageReadPolicy | None = None,
                        expected_manifest_sha256: str | None = None, canonical_layout: bool = False) -> dict:
    stream.seek(0)
    package_sha, package_size = _hash_stream(stream)
    stream.seek(0)
    try:
        with zipfile.ZipFile(stream) as archive:
            return _verify_archive(archive, package_sha256=package_sha, package_size=package_size,
                                   pins=_Pins(expected_sha256, expected_manifest_sha256), recipe=recipe, policy=policy,
                                   canonical_layout=canonical_layout)
    except (zipfile.BadZipFile, KeyError, RuntimeError, NotImplementedError, EOFError, zlib.error) as exc:
        raise PackageError(f"Invalid package: {exc}") from exc


def verify_bytes(data: bytes, *, expected_sha256: str | None = None, recipe: dict | None = None,
                 policy: PackageReadPolicy | None = None, expected_manifest_sha256: str | None = None,
                 canonical_layout: bool = False) -> dict:
    """Compatibility API for callers that already hold package bytes in memory."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _verify_archive(
                archive,
                package_sha256=sha256(data),
                package_size=len(data),
                pins=_Pins(expected_sha256, expected_manifest_sha256),
                recipe=recipe,
                policy=policy,
                canonical_layout=canonical_layout,
            )
    except (zipfile.BadZipFile, KeyError, RuntimeError, NotImplementedError, EOFError, zlib.error) as exc:
        raise PackageError(f"Invalid package: {exc}") from exc

