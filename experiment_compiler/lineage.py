"""Read package relationships offline without inferring publication or science."""
from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from pathlib import Path

from .core import (
    MANIFEST, SHA256, PackageError, _as_refs, _complete_pin, _parse_recipe, _types, _verify_file_stream,
    bounded_read, json_value, sha256, verify_bytes,
)
from .coverage import _inspect_verified_coverage
from .publication import publication_attempts
from .revision import PROV, _read_parent_attempt

CRATE = "ro-crate-metadata.json"
CLOSURE = "dependency-closure.json"
DECISION = "evidence/scientific-decision.md"
REVIEW = "evidence/publication-review.md"
PARENT = re.compile(r"evidence/finalization/([0-9a-f]{64})/parent-attempt-package\.zip")
LIFECYCLE = "compiled-experiment-lifecycle-v1"


def _object(archive: zipfile.ZipFile, path: str) -> dict:
    if path not in archive.NameToInfo:
        raise PackageError(f"Missing lineage record: {path}")
    value = json_value(archive.read(path))
    if not isinstance(value, dict):
        raise PackageError(f"Expected an object at {path}")
    return value


def _reference(node: dict, key: str) -> str:
    ref = node.get(key)
    if not isinstance(ref, dict) or not isinstance(ref.get("@id"), str) or not ref["@id"]:
        raise PackageError(f"Expected a single {key} reference on {node.get('@id')}")
    return ref["@id"]


def _inventory(archive: zipfile.ZipFile) -> dict:
    return {row["path"]: (row["sha256"], row["size"]) for row in _object(archive, MANIFEST)["members"]}


def _retained(outer: zipfile.ZipFile, inner: zipfile.ZipFile) -> None:
    """The runner and finalizer update the graph and carry earlier data unchanged."""
    after = _inventory(outer)
    for path, identity in _inventory(inner).items():
        if path != CRATE and after.get(path) != identity:
            raise PackageError(f"Child package changed or dropped an inherited member: {path}")


def _study(archive: zipfile.ZipFile, root: dict) -> dict:
    identifier = root.get("identifier")
    closure = _object(archive, CLOSURE).get("experimentId") if CLOSURE in archive.NameToInfo else None
    for value in (identifier, closure):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise PackageError("Invalid experiment identifier in retained metadata")
    # A plan revision can have a new closure ID while retaining the study ID.
    return {"status": "verified" if identifier or closure else "missing",
            "id": identifier or closure, "closureId": closure}


def _nested_identity(data: bytes, expected: str, source: dict) -> dict:
    report = verify_bytes(data, expected_sha256=expected)
    if report["profile"] != LIFECYCLE or report["source"] != source:
        raise PackageError("Embedded package has a different source or profile")
    return {key: report[key] for key in ("packageSha256", "packageSizeBytes", "manifestSha256")}


def _check_attempt(data: bytes, attempt_id: str, study: dict, source: dict, outer: zipfile.ZipFile) -> tuple[dict, dict]:
    crate, receipt, raw = _read_parent_attempt(data, attempt_id)
    nodes = {node["@id"]: node for node in crate["@graph"]}
    selected = "#attempt-" + attempt_id
    actions = {node["@id"]: node for node in _object(outer, CRATE)["@graph"]}
    if actions.get(selected) != nodes[selected]:
        raise PackageError("Selected action differs from the parent attempt")
    with zipfile.ZipFile(io.BytesIO(data)) as attempt:
        publication_attempts(crate["@graph"], set(attempt.namelist()))
        if _study(attempt, nodes["./"]) != study:
            raise PackageError("Selected attempt identifies a different study")
        _retained(outer, attempt)
        plan_data = attempt.read(receipt["planPackageArchive"]["@id"])
        plan = _nested_identity(plan_data, receipt["planPackageSha256"], source)
        with zipfile.ZipFile(io.BytesIO(plan_data)) as embedded:
            graph = _object(embedded, CRATE)["@graph"]
            root = next(node for node in graph if node["@id"] == "./")
            if _study(embedded, root) != study or publication_attempts(graph, set(embedded.namelist())):
                raise PackageError("Embedded plan is executed or identifies a different study")
            _retained(attempt, embedded)
    outputs = [{"path": row["@id"], "sha256": row["sha256"], "size": row["contentSize"]}
               for row in receipt.get("outputs", [])]
    if len({row["path"] for row in outputs}) != len(outputs):
        raise PackageError("Selected attempt lists duplicate outputs")
    return ({"status": "verified", "id": attempt_id, "receiptSha256": sha256(raw),
             "executionStatus": receipt["status"], "outputs": outputs},
            {"status": "verified", **plan})


def _finalization(nodes: dict, archive: zipfile.ZipFile) -> tuple[str, str, bytes]:
    root = nodes["./"]
    path = _reference(root, PROV + "wasDerivedFrom")
    parents = [name for name in archive.namelist() if PARENT.fullmatch(name)]
    if parents != [path]:
        raise PackageError("Finalization must retain exactly the selected attempt package")
    parts = {ref.get("@id") for ref in _as_refs(root.get("hasPart"))}
    for member in (path, DECISION, REVIEW):
        if (member not in parts or member not in archive.NameToInfo
                or "File" not in _types(nodes.get(member, {}).get("@type"))):
            raise PackageError(f"Finalization lacks a retained File: {member}")
    action = _reference(nodes[DECISION], "about")
    if (not action.startswith("#attempt-") or _reference(nodes[REVIEW], "about") != action
            or _reference(nodes[REVIEW], "itemReviewed") != path
            or any(_reference(nodes[name], PROV + "wasDerivedFrom") != path for name in (REVIEW, DECISION))):
        raise PackageError("Decision and review must identify the same selected parent and action")
    data = archive.read(path)
    digest = path.split("/")[2]
    if (nodes[path].get("sha256"), nodes[path].get("contentSize")) != (digest, len(data)):
        raise PackageError("Selected parent annotation differs from its digest-addressed member")
    return path, action.removeprefix("#attempt-"), data


def _ancestry(archive: zipfile.ZipFile, nodes: dict, study: dict, report: dict) -> tuple[dict, dict]:
    if report["role"] == "finalization":
        path, attempt_id, data = _finalization(nodes, archive)
        identity = _nested_identity(data, nodes[path]["sha256"], report["source"])
        identity["path"] = path
    else:
        receipts = [name for name in archive.namelist() if name.endswith("/runner-receipt.json")]
        if len(receipts) != 1:
            raise PackageError("Expected one attempt receipt")
        attempt_id = _object(archive, receipts[0]).get("attemptId")
        if not isinstance(attempt_id, str) or not attempt_id:
            raise PackageError("Invalid attempt identifier")
        identity = {key: report[key] for key in ("packageSha256", "packageSizeBytes", "manifestSha256")}
        stream = archive.fp
        if stream is None:
            raise PackageError("Attempt package is closed")
        stream.seek(0)
        data = stream.read()
    attempt, plan = _check_attempt(data, attempt_id, study, report["source"], archive)
    return {**attempt, **identity}, plan


def _revision(archive: zipfile.ZipFile, nodes: dict) -> dict:
    key = PROV + "wasRevisionOf"
    if key not in nodes["./"]:
        return {"status": "missing"}
    path = _reference(nodes["./"], key)
    if path not in archive.NameToInfo:
        return {"status": "missing", "reference": path}
    data = archive.read(path)
    node = nodes.get(path, {})
    if node.get("sha256") != sha256(data) or str(node.get("contentSize")) != str(len(data)):
        raise PackageError("Revision annotation differs from its retained parent")
    prior = verify_bytes(data, expected_sha256=node["sha256"])
    if prior["profile"] != LIFECYCLE:
        raise PackageError("Revision parent is not a lifecycle package")
    return {"status": "superseded", "reference": path, "packageSha256": prior["packageSha256"]}


def _coverage(archive: zipfile.ZipFile) -> dict:
    record = _inspect_verified_coverage(archive)
    if record.get("status") == "unassessed":
        return {"status": "missing", "record": record}
    result = {"status": "verified", "record": record}
    if "campaign" in record:
        result["outcomeCounts"] = dict(Counter(row["status"] for row in record["campaign"]["attempts"]))
    return result


def _relationship(check, *args) -> dict:
    try:
        return check(*args)
    except (PackageError, KeyError, TypeError, AttributeError) as exc:
        return {"status": "conflicting", "reason": str(exc)}


def _publication(archive: zipfile.ZipFile, graph: list[dict]) -> dict:
    attempts = publication_attempts(graph, set(archive.namelist()))
    return {"status": "verified", "attempts": attempts}


def _relationships(archive: zipfile.ZipFile, report: dict) -> dict:
    outside = {"status": "outside-this-check"}
    result = {"scientificAcceptance": outside, "release": outside, "replay": outside}
    if report["profile"] != LIFECYCLE:
        report["role"] = "legacy"
        return {**result, "study": _relationship(_study, archive, {}), "localPublication": outside,
                "attempt": outside, "plan": outside, "coverage": outside, "revision": outside}
    graph = _object(archive, CRATE)["@graph"]
    nodes = {node["@id"]: node for node in graph}
    names = archive.namelist()
    study = _relationship(_study, archive, nodes["./"])
    result.update(study=study, localPublication=_relationship(_publication, archive, graph),
                  revision=_relationship(_revision, archive, nodes), coverage=_relationship(_coverage, archive))
    if DECISION in names or REVIEW in names or any(PARENT.fullmatch(name) for name in names):
        report["role"] = "finalization"
    elif any(name.endswith("/runner-receipt.json") for name in names):
        report["role"] = "attempt"
    else:
        report["role"] = "plan" if not report["lifecycle"]["attemptCount"] else "execution"
        return {**result, "attempt": {"status": "missing"}, "plan": {"status": "missing"}}
    try:
        attempt, plan = _ancestry(archive, nodes, study, report)
    except (PackageError, KeyError, TypeError, AttributeError) as exc:
        attempt = {"status": "conflicting", "reason": str(exc)}
        plan = {"status": "missing"}
    return {**result, "attempt": attempt, "plan": plan}


def inspect_lineage(package: Path, *, expected_sha256: str, recipe_path: Path | None = None) -> dict:
    """Check one exact ZIP and report individual relationships, including conflicts."""
    if not isinstance(expected_sha256, str) or not SHA256.fullmatch(expected_sha256):
        raise PackageError("Lineage requires an exact package SHA-256")
    recipe = None
    recipe_link = {"status": "missing"}
    if recipe_path is not None:
        raw = bounded_read(recipe_path)
        recipe = _parse_recipe(raw)
        if _complete_pin(recipe) is None:
            raise PackageError("Lineage requires a complete recipe pin")
        recipe_link = {"status": "verified", "id": recipe["id"], "sha256": sha256(raw)}
    if package.is_symlink() or not package.is_file():
        raise PackageError(f"Expected regular package file: {package}")
    with package.open("rb") as stream:
        report = _verify_file_stream(stream, expected_sha256=expected_sha256, recipe=recipe)
        report.update(scope="offline-package-lineage", status="inspected")
        with zipfile.ZipFile(stream) as archive:
            report["relationships"] = {"recipe": recipe_link, **_relationships(archive, report)}
    return report
