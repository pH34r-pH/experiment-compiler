"""Derive display metadata from authoritative Compiled Experiment artifacts.

This module stores no experiment-specific facts. It projects reviewed recipe
and packaged scientific artifacts into display-friendly JSON so sites and
publishers do not maintain duplicate metadata.
"""
from __future__ import annotations

import re
import tempfile
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .core import (
    PackageError,
    _as_refs,
    _source,
    _types,
    _validate_archival_release,
    _validate_related_articles,
    _verified_build,
    bounded_read,
    json_value,
    load_recipe,
    validate_lifecycle_crate,
)
from .publication import publication_attempts

_PROV = "https://www.w3.org/ns/prov#"


MemberReader = Callable[[str], bytes]


@contextmanager
def _projection_reader(recipe: dict, root: Path, package_path: Path | None = None) -> Iterator[MemberReader]:
    """Keep a pinned projection on the same bytes that passed verification."""
    sources = {item["path"]: item["source"] for item in recipe["members"]}

    def source_name(name: str) -> str:
        if name not in sources:
            raise PackageError(f"{recipe['profile']} lacks required member: {name}")
        return sources[name]

    if recipe.get("expectedPackage") is None:
        # Only a prospective lifecycle description may omit the full closure.
        yield lambda name: bounded_read(_source(root, source_name(name)))
        return
    if package_path is not None:
        from .core import verify_package
        verify_package(package_path, expected_sha256=recipe["expectedPackage"]["sha256"])
        with zipfile.ZipFile(package_path) as archive:
            def read(name: str) -> bytes:
                source_name(name)
                return archive.read(name)

            yield read
        return
    with tempfile.TemporaryDirectory(prefix="compiled-experiment-catalog-") as temporary, \
            _verified_build(recipe, root, Path(temporary)) as (package, _), zipfile.ZipFile(package) as archive:
        def read(name: str) -> bytes:
            source_name(name)
            return archive.read(name)

        yield read


def _json_member(read: MemberReader, package_path: str) -> dict | list:
    value = json_value(read(package_path))
    if not isinstance(value, (dict, list)):
        raise PackageError(f"Expected JSON object/array: {package_path}")
    return value


def _object_member(read: MemberReader, package_path: str) -> dict:
    value = _json_member(read, package_path)
    if not isinstance(value, dict):
        raise PackageError(f"Expected JSON object: {package_path}")
    return value


def _text_member(read: MemberReader, package_path: str) -> str:
    try:
        return read(package_path).decode("utf-8")
    except UnicodeError as exc:
        raise PackageError(f"Expected UTF-8 text: {package_path}") from exc


def _markdown_section(text: str, title: str) -> str | None:
    pattern = re.compile(
        rf"^##[ \t]+{re.escape(title)}[ \t]*\n(?P<body>.*?)(?=^##[ \t]+|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    if not match:
        return None
    body = match.group("body").strip()
    return body or None


def _attach_optional_publication_metadata(descriptor: dict, recipe: dict) -> None:
    if "isPartOf" in recipe:
        descriptor["isPartOf"] = recipe["isPartOf"]
    if "archivalRelease" in recipe:
        descriptor["archivalRelease"] = recipe["archivalRelease"]


def describe_recipe(recipe_path: Path, package_path: Path | None = None) -> dict:
    """Project a verified package, or an explicitly unpinned lifecycle preview."""
    recipe = load_recipe(recipe_path)
    expected = recipe.get("expectedPackage")
    if recipe["profile"] == "compiled-experiment-v1":
        if expected is None or "sha256" not in expected:
            raise PackageError("Publishable compiled-experiment-v1 recipe must pin expectedPackage (the complete ZIP: sha256 and size)")
        project = _describe_legacy_recipe
    elif recipe["profile"] == "compiled-experiment-lifecycle-v1":
        if expected is not None and "sha256" not in expected:
            raise PackageError("Catalog projection needs the complete expectedPackage pin (sha256 and size), not only manifestSha256")
        project = _describe_lifecycle_recipe
    else:
        raise PackageError("describe requires a Compiled Experiment profile")
    with _projection_reader(recipe, recipe_path.parent.resolve(), package_path) as read:
        return project(recipe, read)


def _describe_legacy_recipe(recipe: dict, read: MemberReader) -> dict:
    readme = _text_member(read, "experiment/README.md")
    protocol = _text_member(read, "experiment/protocol.md")
    environment = _json_member(read, "experiment/environment.json")
    acceptance = _json_member(read, "experiment/acceptance.json")
    result = _json_member(read, "evidence/expected-result.json")
    resources = _json_member(read, "evidence/resource-requirements.json")
    closure = _object_member(read, "dependency-closure.json")

    entrypoint = next(
        (
            item["path"]
            for item in closure.get("classifications", {}).get("embedded", [])
            if item.get("item") == "one-command reproduction entrypoint"
        ),
        None,
    )

    descriptor = {
        "schemaVersion": 1,
        "id": recipe["id"],
        "title": recipe["title"],
        "profile": recipe["profile"],
        "hypothesis": _markdown_section(readme, "Hypothesis"),
        "question": _markdown_section(protocol, "Question"),
        "method": _markdown_section(protocol, "Model and training"),
        "acceptance": acceptance,
        "result": result,
        "environment": environment,
        "resources": resources,
        "contents": closure.get("classifications", {}),
        "reproduction": {
            "entrypoint": entrypoint,
            "networkRequired": closure.get("runtimeNetworkRequired"),
        },
        "source": recipe["manifest"]["source"],
        "standards": recipe["manifest"]["standards"],
        "package": recipe["expectedPackage"],
        "backlinks": recipe.get("relatedArticles", []),
    }
    _attach_optional_publication_metadata(descriptor, recipe)
    return descriptor


def _describe_lifecycle_recipe(recipe: dict, read: MemberReader) -> dict:
    """Project lifecycle from the source-owned RO-Crate graph, without inference."""
    metadata = _object_member(read, "ro-crate-metadata.json")
    lifecycle = validate_lifecycle_crate(metadata)
    graph = metadata["@graph"]
    root = next(node for node in graph if isinstance(node, dict) and node.get("@id") == "./")
    main_id = root["mainEntity"]["@id"]
    protocol = _text_member(read, main_id)
    readme = _text_member(read, "experiment/README.md")
    closure = None
    if any(item["path"] == "dependency-closure.json" for item in recipe["members"]):
        closure = _object_member(read, "dependency-closure.json")
    entities = {node["@id"]: node for node in graph if isinstance(node, dict) and isinstance(node.get("@id"), str)}
    # Keep execution status separate from source-owned scientific interpretation.
    # A result reference must identify retained bytes, not an unavailable URL.
    attempts = publication_attempts(graph, {item["path"] for item in recipe["members"]})
    interpretations = []
    for node in graph:
        if (not isinstance(node, dict) or "File" not in _types(node.get("@type")) or
                "CreativeWork" not in _types(node.get("@type")) or
                node.get("name") != "Scientific decision and interpretation"):
            continue
        summary = node.get("abstract")
        about = node.get("about")
        about_ids = [item.get("@id") for item in (about if isinstance(about, list) else [about])
                     if isinstance(item, dict)]
        about_attempts = [identifier for identifier in about_ids
                    if identifier in entities and "CreateAction" in _types(entities[identifier].get("@type"))]
        if isinstance(summary, str) and summary.strip() and len(about_attempts) == 1:
            interpretations.append({"record": node["@id"], "summary": summary,
                                    "aboutAttempt": about_attempts[0]})
    descriptor = {
        "schemaVersion": 1,
        "id": recipe["id"],
        "title": recipe["title"],
        "profile": recipe["profile"],
        "hypothesis": _markdown_section(readme, "Hypothesis"),
        "question": _markdown_section(protocol, "Question"),
        "method": _markdown_section(protocol, "Method"),
        "protocol": {"record": main_id, "text": protocol},
        "lifecycle": lifecycle,
        "executionAttempts": attempts,
        "contents": None if closure is None else closure.get("classifications"),
        "unavailablePrerequisites": None if closure is None else closure.get("classifications", {}).get("unavailable"),
        "scientificInterpretation": interpretations or None,
        "source": recipe["manifest"]["source"],
        "standards": recipe["manifest"]["standards"],
        "package": None if recipe.get("expectedPackage") is None else recipe["expectedPackage"],
        "backlinks": recipe.get("relatedArticles", []),
    }
    _attach_optional_publication_metadata(descriptor, recipe)
    identifier = root.get("identifier")
    if isinstance(identifier, str) and identifier.strip():
        descriptor["experimentIdentifier"] = identifier
    lineage = _lifecycle_lineage(root, entities, recipe["members"])
    if lineage:
        descriptor["lineage"] = lineage
    return descriptor


def _lineage_package(reference: str, members: dict, nodes: dict) -> dict | None:
    member = members.get(reference)
    if member is None or not reference.endswith(".zip"):
        return None
    node = nodes.get(reference, {})
    digest, size = member["sha256"], member["size"]
    if node.get("sha256", digest) != digest or str(node.get("contentSize", size)) != str(size):
        raise PackageError("Catalog lineage disagrees with the packaged parent identity")
    return {"sha256": digest, "size": size}


def _lifecycle_lineage(root: dict, nodes: dict, members: list[dict]) -> list[dict]:
    packages = {member["path"]: member for member in members if member["path"].endswith(".zip")}
    by_digest = {member["sha256"]: member for member in packages.values()}
    lineage = []
    for relation in (_PROV + "wasRevisionOf", _PROV + "wasDerivedFrom"):
        for item in _as_refs(root.get(relation)):
            reference = item.get("@id")
            if not isinstance(reference, str) or not reference:
                raise PackageError("Catalog lineage must identify its parent by reference")
            record = {"relation": relation, "reference": reference}
            package = _lineage_package(reference, packages, nodes)
            if reference.startswith("urn:sha256:"):
                member = by_digest.get(reference.removeprefix("urn:sha256:"))
                if member is not None:
                    package = {"sha256": member["sha256"], "size": member["size"]}
            if package is not None:
                record["package"] = package
            lineage.append(record)
    return lineage


def discover_recipes(root: Path) -> list[Path]:
    """Discover compiled-experiment-v1 recipes by convention, with no registry file."""
    root = root.resolve()
    recipes: list[Path] = []
    ids: set[str] = set()
    for path in sorted(root.rglob("experiment.json")):
        recipe = load_recipe(path)
        if recipe["profile"] not in {"compiled-experiment-v1", "compiled-experiment-lifecycle-v1"}:
            continue
        if recipe["id"] in ids:
            raise PackageError(f"Duplicate compiled experiment id: {recipe['id']}")
        ids.add(recipe["id"])
        recipes.append(path)
    if not recipes:
        raise PackageError(f"No compiled-experiment-v1 recipes found under: {root}")
    return recipes


def describe_catalog(root: Path) -> dict:
    """Derive a deterministic public catalog from all discovered compiled experiments."""
    experiments = [describe_recipe(path) for path in discover_recipes(root)]
    family_names: dict[str, str] = {}
    for experiment in experiments:
        family = experiment.get("isPartOf")
        if family is None:
            continue
        identifier, name = family["@id"], family["name"]
        prior_name = family_names.setdefault(identifier, name)
        if prior_name != name:
            raise PackageError(f"Conflicting names for declared catalog family: {identifier}")
    return {
        "schemaVersion": 2,
        "experiments": experiments,
    }


def resolve_article_reference(catalog: dict, reference: dict, *, article: dict | None = None) -> dict:
    """Resolve a v1 exact article reference against a v2 public projection.

    Optional article assertions require the source-owned backlink to round-trip;
    sourceCommit is article provenance, never scientific qualification.
    """
    if not isinstance(catalog, dict):
        raise PackageError("Public projection must be an object")
    if type(catalog.get("schemaVersion")) is not int or catalog["schemaVersion"] != 2:
        raise PackageError("Unsupported public projection version")
    if catalog.get("project") != {"name": "Experiment Compiler",
                                  "repository": "https://github.com/pH34r-pH/experiment-compiler"}:
        raise PackageError("Public projection authority mismatch")
    _validate_article_reference(reference)
    record = _exact_projection_record(catalog, reference["ref"])
    expected = reference.get("expected", {})
    actual = _projected_identity(record)
    if any(actual[key] != value for key, value in expected.items()):
        raise PackageError("Expected experiment identity mismatch")
    backlinks = record.get("backlinks")
    _validate_related_articles(backlinks)
    if "archivalRelease" in record:
        _validate_archival_release(record["archivalRelease"])
    if article is not None:
        _validate_related_articles([article])
        if not any(item["url"] == article["url"] and
                   item["sourceCommit"] == article["sourceCommit"] for item in backlinks):
            raise PackageError("Canonical article relationship missing or mismatched")
    return record


def _validate_article_reference(reference: dict) -> None:
    if not isinstance(reference, dict) or not {"ref"} <= reference.keys() or reference.keys() - {"ref", "expected"}:
        raise PackageError("Article reference requires an exact ref")
    identifier = reference["ref"]
    if not isinstance(identifier, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", identifier) or "latest" in identifier.split("-"):
        raise PackageError("Article reference must be immutable and exact")
    _validate_expected_identity(reference.get("expected", {}))


def _validate_expected_identity(expected: dict) -> None:
    if not isinstance(expected, dict) or expected.keys() - {"sha256", "profile", "source"}:
        raise PackageError("Malformed expected identity assertions")
    if "sha256" in expected and (not isinstance(expected["sha256"], str) or
                                 not re.fullmatch(r"[0-9a-f]{64}", expected["sha256"])):
        raise PackageError("Expected digest must be SHA-256")
    if "profile" in expected and expected["profile"] not in ("compiled-experiment-v1", "compiled-experiment-lifecycle-v1"):
        raise PackageError("Unknown expected profile")
    if "source" in expected:
        _validate_expected_source(expected["source"])


def _validate_expected_source(source: dict) -> None:
    if (not isinstance(source, dict) or set(source) != {"repository", "commit"} or
            not isinstance(source["repository"], str) or
            not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", source["repository"]) or
            not isinstance(source["commit"], str) or
            not re.fullmatch(r"[0-9a-f]{40}", source["commit"])):
        raise PackageError("Expected source requires repository and exact commit")


def _exact_projection_record(catalog: dict, identifier: str) -> dict:
    records = catalog.get("experiments")
    if not isinstance(records, list):
        raise PackageError("Projection experiments must be a list")
    indexed = {}
    for record in records:
        key = record.get("id") if isinstance(record, dict) else None
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", key):
            raise PackageError("Malformed projection identity")
        if key in indexed:
            raise PackageError("Duplicate projection identity")
        indexed[key] = record
    record = indexed.get(identifier)
    if record is None:
        raise PackageError("Unknown exact experiment identity")
    if record.get("detailUrl") != f"/experiments/{identifier}/":
        raise PackageError("Experiment detail identity mismatch")
    return record


def _projected_identity(record: dict) -> dict:
    package = record.get("package")
    if not isinstance(package, dict):
        raise PackageError("Missing or invalid package identity")
    actual = {"sha256": package.get("sha256"), "profile": record.get("profile"),
              "source": record.get("source")}
    _validate_expected_identity(actual)
    if type(package.get("size")) is not int or package["size"] < 1:
        raise PackageError("Missing or invalid package size")
    return actual
