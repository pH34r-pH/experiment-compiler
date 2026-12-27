"""Disclosure admission and cross-record identity; scientific acceptance stays external."""
from __future__ import annotations

import re

from .core import PackageError


def _require(condition, reason):
    if not condition:
        raise PackageError(reason)


def _public_sources(value):
    if isinstance(value, dict):
        if "repository_id" in value:
            _require(value.get("visibility") == "public" and value.get("data_class") == "public",
                     "Private repository identities cannot enter public evidence packages")
        if "data_class" in value:
            _require(value["data_class"] == "public", "Private context cannot enter public packages")
        for item in value.values():
            _public_sources(item)
    elif isinstance(value, list):
        for item in value:
            _public_sources(item)


def _public_packet(packet):
    checks = {item["predicate_id"]: item for item in packet["checks"]}
    _require(len(checks) == len(packet["checks"]), "Duplicate repository observations")
    legacy = packet["evidence"]
    ids = [item["predicate_id"] for item in legacy.get("checks", [])]
    _require(len(ids) == len(set(ids)) and set(ids) == set(checks), "Legacy observations differ from typed evidence")
    for item in legacy.get("checks", []):
        expected = checks.get(item["predicate_id"])
        _require(expected is not None and item.get("command", []) == []
                 and item.get("detail", "") == "repository check " + expected["outcome"]
                 and item["state"] == expected["state"], "Raw commands/private diagnostic text are not public evidence")
    for key in ("verified", "unresolved", "regressions"):
        _require(set(legacy.get(key, [])) <= set(checks), "Legacy free text is not a predicate reference")
    _require(set(legacy["verified"]) == {key for key, item in checks.items() if item["state"] == "PASS"}
             and set(legacy["unresolved"]) == {key for key, item in checks.items() if item["state"] == "UNKNOWN"},
             "Legacy certification differs from typed evidence")
    _public_outcomes(packet, checks)


def _public_outcomes(packet, checks):
    known_reasons = {"candidate scope violation", "evaluator exceeded work-contract wall budget"}
    for item in checks.values():
        reason = item["predicate_id"] + ":" + item["outcome"]
        known_reasons.add(reason + (":" + item["diagnostic"] if item.get("diagnostic") else ""))
    _require(set(packet.get("invalid_reasons", [])) <= known_reasons, "Raw private invalidation text is not admitted")


def validate_disclosure(documents, audience):
    sealed = documents.get("repository-evaluator-sealed")
    if audience != "private-evaluator":
        _require(sealed is None, "Sealed evaluator definitions cannot enter worker/public packages")
        _public_sources(documents)
    public = documents.get("repository-evaluator-public")
    if public is not None:
        _require(all(check["requirement"]["classification"] == "PUBLIC" for check in public["public_checks"]),
                 "Public evaluator projection contains a sealed check")
    if audience == "worker":
        _require("repository-evidence" not in documents, "Worker package cannot carry evaluator outcome evidence")
    if "repository-evidence" in documents and audience != "private-evaluator":
        _public_packet(documents["repository-evidence"])
    context = documents.get("repository-context")
    if context is not None and audience != "private-evaluator":
        _require(context["selection"].get("admitted_data_classes", ["public"]) == ["public"],
                 "Public context admission includes private data classes")
    if audience != "private-evaluator":
        _private_commitments(documents)


def _private_commitments(documents):
    """Bare private-check digests leak low-entropy inputs; await upstream #245."""
    from .agent_profiles import projection_fingerprint, public_conformance_packet
    task = documents.get("repository-task")
    public = documents.get("repository-evaluator-public")
    packet = documents.get("repository-evidence")
    if task is not None:
        _require(task.get("sealed_evaluator") is None,
                 "Private evaluator commitments are not qualified for worker/public disclosure")
    if public is not None:
        _require(all(item["classification"] != "SEALED" for item in public["requirements"]),
                 "Private evaluator requirements await a qualified guarded upstream projection")
    if packet is not None:
        _require(projection_fingerprint(packet) == public_conformance_packet(),
                 "Only the exact already-public #243 conformance packet is disclosure-qualified")
    if "repository-candidate" in documents:
        _require(packet is not None and documents["repository-candidate"] == packet["candidate"],
                 "Transitive candidate commitments require qualified disclosure evidence")


def _matching(actual, expected, label):
    _require(actual == expected, "Stale or mismatched repository evidence " + label)


def _check_outcome(item):
    outcomes = {"pass": "PASS", "fail": "FAIL"}
    _require(item["state"] == outcomes.get(item["outcome"], "UNKNOWN"), "Outcome contradicts predicate state")
    for key in ("check_fingerprint", "stdout_digest", "stderr_digest"):
        _require(item[key] is None or re.fullmatch(r"sha256:[0-9a-f]{64}", item[key]),
                 "Raw trace payload is not a content fingerprint")


def _sandbox_bindings(packet):
    from .agent_profiles import projection_fingerprint

    for check in packet["checks"]:
        _check_outcome(check)
        execution = check["sandbox_execution"]
        command = check["classification"] in {"PUBLIC", "SEALED"}
        completed = check["outcome"] in {"pass", "fail"}
        if not command:
            _require(all(check[key] is None for key in ("sandbox_execution", "sandbox_receipt", "stdout_digest",
                                                        "stderr_digest", "exit_code")), "Unexpected sandbox fields")
        if execution is None:
            _require(not (command and completed), "Completed command lacks sandbox execution")
            continue
        _matching(check["sandbox_receipt"], {
            "reference": "urn:long-haul:sandbox:" + execution["container_id"],
            "digest": projection_fingerprint(execution),
        }, "sandbox receipt")
        _matching(execution["environment_fingerprint"], packet["evaluator_environment"]["digest"],
                  "sandbox environment")
        for field in ("stdout_digest", "stderr_digest", "exit_code"):
            _matching(check[field], execution[field], "sandbox " + field)
        _matching(execution["outcome"], "completed" if completed else check["outcome"], "sandbox outcome")
        if packet["sandbox_implementation"]["reference"] == "urn:long-haul:docker-gvisor-v1":
            _matching(execution["provenance"], "runtime-observation", "sandbox provenance")


def _evaluator_bindings(public, sealed, packet):
    from .agent_profiles import projection_fingerprint

    if sealed is not None and public is not None:
        projection = {key: sealed[key] for key in ("profile", "evaluator_id", "evaluator_version", "task")}
        projection["requirements"] = [check["requirement"] for check in sealed["checks"]]
        projection["public_checks"] = [check for check in sealed["checks"]
                                       if check["requirement"]["classification"] == "PUBLIC"]
        _matching(public, projection, "public evaluator projection")
    if packet is None:
        return
    if sealed is not None:
        environment = projection_fingerprint(sealed["environment"])
        evaluator = packet["evidence"]["evaluator"]
        _matching((evaluator["evaluator_id"], evaluator["version"], evaluator["runtime"],
                   packet["evaluator_environment"]["digest"], packet["sandbox_implementation"], packet["task"]),
                  (sealed["evaluator_id"], sealed["evaluator_version"], environment,
                   environment, sealed["sandbox"], sealed["task"]), "evaluator identity")
    elif public is not None:
        evaluator = packet["evidence"]["evaluator"]
        _matching((evaluator["evaluator_id"], evaluator["version"], packet["task"]),
                  (public["evaluator_id"], public["evaluator_version"], public["task"]), "evaluator identity")


def _observation_bindings(packet, sealed, public):
    evidence = packet["evidence"]
    observed = {item["predicate_id"]: item for item in packet["checks"]}
    states = {key: item["state"] for key, item in observed.items()}
    summary = {item["predicate_id"]: item["state"] for item in evidence["checks"]}
    _matching((len(packet["checks"]), len(evidence["checks"]), summary),
              (len(states), len(states), states), "predicate observations")
    for field, state in (("verified", "PASS"), ("unresolved", "UNKNOWN")):
        _matching(set(evidence[field]), {key for key, value in states.items() if value == state},
                  "observations and " + field)
    if sealed is not None or public is not None:
        _profile_observations(observed, sealed, public, packet["validity"])


def _profile_observations(observed, sealed, public, validity):
    from .agent_profiles import projection_fingerprint

    checks = sealed["checks"] if sealed is not None else public["public_checks"]
    if validity == "valid":
        requirements = [check["requirement"] for check in checks] if sealed is not None else public["requirements"]
        declared = {item["predicate_id"]: item["classification"] for item in requirements}
        _matching((len(requirements), declared),
                  (len(observed), {key: item["classification"] for key, item in observed.items()}),
                  "profile observations")
    for check in checks:
        actual = observed.get(check["requirement"]["predicate_id"])
        _require(actual is not None, "Evaluator check lacks a retained observation")
        _matching((actual["check_fingerprint"], actual["classification"]),
                  (projection_fingerprint(check), check["requirement"]["classification"]), "check identity")


def validate_bindings(documents):
    from .agent_profiles import projection_fingerprint
    task = documents.get("repository-task")
    context = documents.get("repository-context")
    public = documents.get("repository-evaluator-public")
    sealed = documents.get("repository-evaluator-sealed")
    candidate = documents.get("repository-candidate")
    packet = documents.get("repository-evidence")
    _evaluator_bindings(public, sealed, packet)
    if task is not None:
        for document, field in ((context, "context_manifest"), (public, "public_evaluation"), (sealed, "sealed_evaluator")):
            if document is not None:
                _require(task.get(field) is not None, "Missing evaluator/context reference for retained record")
                _matching(task[field]["digest"], projection_fingerprint(document), field)
        if context is not None:
            _matching((task["source"], task["task"], task["environment"]),
                      (context["source"], context["selection"]["task"], context["selection"]["environment"]), "context binding")
    if packet is not None:
        _sandbox_bindings(packet)
        _matching(packet["evidence"]["candidate"]["fingerprint"], projection_fingerprint(packet["candidate"]), "candidate fingerprint")
        _matching(packet["evidence"]["candidate"]["reference"], "git:" + packet["candidate"]["source"]["commit"], "candidate commit")
        _matching(packet["contract_fingerprint"], packet["candidate"]["contract_fingerprint"], "contract")
        if candidate is not None:
            _matching(packet["candidate"], candidate, "candidate record")
        if task is not None:
            _matching((packet["task"], packet["context_manifest"], packet["candidate"]["base"]),
                      (task["task"], task["context_manifest"], task["source"]), "task/context/source")
            _matching(packet["evaluator_profile"], task["sealed_evaluator"], "sealed evaluator reference")
        for document, field in ((sealed, "evaluator_profile"), (context, "context_manifest")):
            if document is not None:
                _matching(packet[field]["digest"], projection_fingerprint(document), field)
        _observation_bindings(packet, sealed, public)
