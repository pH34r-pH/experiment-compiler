"""Lifecycle RO-Crate and Process Run Crate validation."""
from __future__ import annotations

from typing import Any

from .archive_policy import PackageError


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


