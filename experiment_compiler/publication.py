"""Join a validated lifecycle graph to the public package's member inventory."""
from __future__ import annotations

from .core import PackageError, _execution_action_nodes, _types


def _require_file(identifier: object, entities: dict, members: set[str], label: str) -> str:
    if (not isinstance(identifier, str) or identifier not in members
            or "File" not in _types(entities.get(identifier, {}).get("@type"))):
        raise PackageError(f"Catalog {label} must resolve to a packaged File: {identifier}")
    return identifier


def _references(value: object, label: str) -> list[str]:
    result = []
    for item in value if isinstance(value, list) else [value]:
        identifier = item.get("@id") if isinstance(item, dict) else None
        if not isinstance(identifier, str) or not identifier.strip():
            raise PackageError(f"Catalog {label} requires a nonempty reference")
        result.append(identifier)
    return result


def publication_attempts(graph: list[dict], members: set[str]) -> list[dict]:
    """Apply the local publication profile, independently of byte integrity.

    The caller validates the lifecycle graph first. Root fragments describe
    graph entities and HTTP(S) references describe external resources. Neither
    counts as retained evidence for an action or a scientific decision.
    """
    entities = {node["@id"]: node for node in graph}
    root = entities["./"]
    _require_file(root["mainEntity"]["@id"], entities, members, "protocol")
    for identifier in _references(root.get("hasPart", []), "hasPart"):
        if not identifier.startswith(("#", "http://", "https://")):
            _require_file(identifier, entities, members, "local hasPart")
    for node in graph:
        if (node.get("name") == "Scientific decision and interpretation"
                and {"CreativeWork", "File"} <= _types(node.get("@type"))):
            _require_file(node["@id"], entities, members, "scientific decision")
    attempts = []
    for action in _execution_action_nodes(graph):
        results = _references(action.get("result", []), "execution result")
        for identifier in results:
            _require_file(identifier, entities, members, "execution result")
        if len(set(results)) != len(results):
            raise PackageError("Catalog execution result references must be unique")
        attempts.append({"id": action["@id"], "actionStatus": action["actionStatus"], "result": results})
    return attempts
