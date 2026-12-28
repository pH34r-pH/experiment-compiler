"""Portable offline coverage and campaign accounting tests (no POSIX runner).

Synthesizes lifecycle attempt packages directly via ``compile_source_closure``
so finalization, campaign census, protocol amendments, and offline readback
run on both Windows and POSIX without executing workflows or claiming real
executions, signatures, rights, or deployments.
"""
from __future__ import annotations

import copy
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from experiment_compiler.assembly import compile_source_closure
from experiment_compiler.campaign_census import attempt_member
from experiment_compiler.core import (
    MANIFEST,
    PackageError,
    canonical,
    compile_package,
    json_value,
    sha256,
    verify_bytes,
)
from experiment_compiler.coverage import inspect_coverage
from experiment_compiler.finalization import finalize_package
from experiment_compiler.lineage import inspect_lineage
from experiment_compiler.revision import PROV

ROOT = Path(__file__).resolve().parents[1]
RO = "https://w3id.org/ro/crate/1.3"
PROCESS = "https://w3id.org/ro/wfrun/process/0.6"
RO_CONTEXT = "https://w3id.org/ro/crate/1.3/context"
RUN_CONTEXT = "https://w3id.org/ro/terms/workflow-run/context"
SCHEMA = "https://schema.org/"

OBLIGATIONS = (
    {"id": "primary-endpoint", "role": "primary", "applicability": "always"},
    {"id": "secondary-endpoint", "role": "secondary", "applicability": "always"},
    {"id": "calibration", "role": "diagnostic", "applicability": "always"},
)


def _add_part(root: dict, graph: list[dict], path: str, entry: dict) -> None:
    root["hasPart"].append({"@id": path})
    graph.append({"@id": path, **entry})


def _build_plan(directory: Path, name: str = "portable-plan",
                protocol_note: str = "") -> tuple[Path, str, str]:
    """Compile a synthetic plan ZIP with frozen obligations bound to protocol.md."""
    source = directory / name
    shutil.copytree(ROOT / "examples/linear-regression-plan-v1", source)
    recipe = json.loads((source / "experiment.json").read_text(encoding="utf-8"))
    protocol_path = source / "source/protocol.md"
    if protocol_note:
        protocol_bytes = protocol_path.read_bytes() + protocol_note.encode("utf-8")
        protocol_path.write_bytes(protocol_bytes)
        proto_member = next(item for item in recipe["members"] if item["path"] == "experiment/protocol.md")
        proto_member.update(sha256=sha256(protocol_bytes), size=len(protocol_bytes))
    else:
        protocol_bytes = protocol_path.read_bytes()
    frozen = {
        "schema": "compiled-experiment-obligations/v1",
        "protocol": {"path": "experiment/protocol.md", "sha256": sha256(protocol_bytes)},
        "obligations": list(OBLIGATIONS),
    }
    frozen_bytes = canonical(frozen)
    (source / "source/obligations.json").write_bytes(frozen_bytes)
    frozen_sha = sha256(frozen_bytes)
    recipe["members"].append({
        "path": "experiment/obligations.json",
        "source": "source/obligations.json",
        "sha256": frozen_sha,
        "size": len(frozen_bytes),
    })
    crate = json.loads((source / "ro-crate-metadata.json").read_text(encoding="utf-8"))
    root = next(node for node in crate["@graph"] if node["@id"] == "./")
    _add_part(root, crate["@graph"], "experiment/obligations.json",
              {"@type": "File", "name": "Frozen synthetic obligations", "encodingFormat": "application/json"})
    crate_bytes = canonical(crate)
    (source / "ro-crate-metadata.json").write_bytes(crate_bytes)
    crate_member = next(item for item in recipe["members"] if item["path"] == "ro-crate-metadata.json")
    crate_member.update(sha256=sha256(crate_bytes), size=len(crate_bytes))
    recipe.pop("expectedPackage", None)
    (source / "experiment.json").write_bytes(canonical(recipe))
    plan_path = directory / f"{name}.zip"
    built = compile_package(source / "experiment.json", plan_path)
    return plan_path, built["packageSha256"], frozen_sha


def _attempt_files(plan_bytes: bytes, plan_sha: str, spec: dict) -> tuple[dict[str, bytes], dict]:
    attempt_id = spec["attemptId"]
    status = spec["status"]
    prefix = f"evidence/attempts/{attempt_id}"
    plan_member = f"{prefix}/plan-package.zip"
    receipt_member = f"{prefix}/runner-receipt.json"
    with zipfile.ZipFile(io.BytesIO(plan_bytes)) as archive:
        files = {name: archive.read(name) for name in archive.namelist() if name != MANIFEST}
    outputs = []
    if spec.get("output") is not None:
        out_path = f"{prefix}/result.json"
        out_bytes = canonical(spec["output"])
        files[out_path] = out_bytes
        outputs.append({"@id": out_path, "sha256": sha256(out_bytes), "contentSize": len(out_bytes)})
    exit_code = 0 if status == "succeeded" else (124 if status == "timed-out" else 3)
    receipt = {
        "attemptId": attempt_id,
        "status": status,
        "exitCode": exit_code,
        "timedOut": status == "timed-out",
        "startedAt": spec["startedAt"],
        "endedAt": spec["endedAt"],
        "planPackageSha256": plan_sha,
        "planPackageArchive": {"@id": plan_member, "sha256": plan_sha, "contentSize": len(plan_bytes)},
        "outputs": outputs,
        "workflowRunCrateFiles": [],
        "synthetic": True,
    }
    receipt_bytes = canonical(receipt)
    files[plan_member] = plan_bytes
    files[receipt_member] = receipt_bytes
    crate = json_value(files["ro-crate-metadata.json"])
    crate["@context"] = [RO_CONTEXT, RUN_CONTEXT]
    graph = crate["@graph"]
    root = next(node for node in graph if node["@id"] == "./")
    root["conformsTo"] = [{"@id": RO}, {"@id": PROCESS}]
    root["datePublished"] = "2026-12-28"
    root[PROV + "wasDerivedFrom"] = {"@id": f"urn:sha256:{plan_sha}"}
    graph.append({"@id": PROCESS, "@type": ["CreativeWork", "Profile"], "version": "0.6"})
    _add_part(root, graph, plan_member, {"@type": "File", "encodingFormat": "application/zip",
                                         "sha256": plan_sha, "contentSize": len(plan_bytes)})
    _add_part(root, graph, receipt_member, {"@type": "File", "encodingFormat": "application/json",
                                            "sha256": sha256(receipt_bytes), "contentSize": len(receipt_bytes)})
    results = [{"@id": plan_member}, {"@id": receipt_member}]
    for out in outputs:
        _add_part(root, graph, out["@id"], {"@type": "File", "encodingFormat": "application/json",
                                            "sha256": out["sha256"], "contentSize": out["contentSize"]})
        results.append({"@id": out["@id"]})
    action_status = SCHEMA + ("CompletedActionStatus" if status == "succeeded" else "FailedActionStatus")
    graph.append({
        "@id": f"#attempt-{attempt_id}",
        "@type": "CreateAction",
        "actionStatus": action_status,
        "instrument": {"@id": "experiment/workflow.cwl"},
        "object": {"@id": "experiment/protocol.md"},
        "result": results,
    })
    files["ro-crate-metadata.json"] = canonical(crate)
    return files, receipt


def _build_attempt(directory: Path, plan_path: Path, plan_sha: str, spec: dict) -> dict:
    plan_bytes = plan_path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(plan_bytes)) as archive:
        parent_manifest = json_value(archive.read(MANIFEST))
    files, receipt = _attempt_files(plan_bytes, plan_sha, spec)
    stage = directory / "stage" / f"{plan_sha[:8]}-{spec['attemptId']}"
    stage.mkdir(parents=True, exist_ok=True)
    built_path = stage / "attempt.zip"
    source_dir = stage / "attempt.source"
    recipe = {
        "buildRecipeVersion": 1,
        "id": f"synthetic-{spec['attemptId']}",
        "title": f"Synthetic portable attempt {spec['attemptId']}",
        "profile": "compiled-experiment-lifecycle-v1",
        "manifest": {key: value for key, value in parent_manifest.items() if key != "members"},
    }
    report = compile_source_closure(stage, built_path, source_dir, files, recipe, "inner.zip")
    digest = report["packageSha256"]
    target = directory / f"{digest}.zip"
    if not target.exists():
        shutil.copyfile(built_path, target)
    return {"path": target, "sha256": digest, "receipt": receipt}


class PortableCoverageAccountingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.decision = self.dir / "decision.md"
        self.review = self.dir / "review.md"
        self.decision.write_text("Synthetic mixed/inconclusive source decision.\n", encoding="utf-8")
        self.review.write_text("Synthetic fixture review; no publication approval.\n", encoding="utf-8")

    def _finalize(self, parent: dict, coverage: dict, name: str, summary: str) -> tuple[dict, Path]:
        cov_path = self.dir / f"{name}.json"
        cov_path.write_bytes(canonical(coverage))
        out = self.dir / f"{name}.zip"
        report = finalize_package(
            parent["path"], out, expected_sha256=parent["sha256"],
            attempt_id=parent["receipt"]["attemptId"], experiment_id=name,
            title=f"Synthetic {name}", decision_path=self.decision,
            decision_summary=summary, review_path=self.review,
            review_summary="Synthetic offline test only.", reviewer_name="Fixture",
            coverage_path=cov_path,
        )
        return report, out

    def _validate_ro_profile(self, final_zip: Path) -> None:
        source_dir = final_zip.with_name(final_zip.stem + ".source")
        checked = subprocess.run(
            [sys.executable, str(ROOT / "scripts/validate_current_ro_profiles.py"), str(source_dir)],
            capture_output=True, text=True,
        )
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def _campaign_attempts(self, plan: Path, plan_sha: str) -> dict[str, dict]:
        return {
            "fail": _build_attempt(self.dir, plan, plan_sha, {
                "attemptId": "att-root-fail", "status": "failed",
                "startedAt": "2026-12-28T10:01:00+00:00", "endedAt": "2026-12-28T10:01:10+00:00",
            }),
            "timeout": _build_attempt(self.dir, plan, plan_sha, {
                "attemptId": "att-timeout-partial", "status": "timed-out",
                "startedAt": "2026-12-28T10:02:00+00:00", "endedAt": "2026-12-28T10:02:30+00:00",
                "output": {"partial": True, "synthetic": True},
            }),
            "selected": _build_attempt(self.dir, plan, plan_sha, {
                "attemptId": "att-selected", "status": "succeeded",
                "startedAt": "2026-12-28T10:03:00+00:00", "endedAt": "2026-12-28T10:03:20+00:00",
                "output": {"primary": "failed", "secondary": "passed", "conclusion": "mixed"},
            }),
            "excluded": _build_attempt(self.dir, plan, plan_sha, {
                "attemptId": "att-excluded", "status": "succeeded",
                "startedAt": "2026-12-28T10:03:10+00:00", "endedAt": "2026-12-28T10:03:25+00:00",
                "output": {"diagnostic": "observed"},
            }),
        }

    def _campaign_census(self, plan_sha: str, attempts: dict[str, dict]) -> dict:
        inventory = {
            "campaignId": "synthetic-portable-campaign",
            "planSha256": plan_sha,
            "cutoff": "2026-12-28T10:05:00+00:00",
            "scope": "complete",
            "issued": [
                {"attemptId": "att-root-fail", "replicateId": "rep-a",
                 "issuedAt": "2026-12-28T10:00:50+00:00", "retryOf": None},
                {"attemptId": "att-timeout-partial", "replicateId": "rep-a",
                 "issuedAt": "2026-12-28T10:01:50+00:00", "retryOf": "att-root-fail"},
                {"attemptId": "att-selected", "replicateId": "rep-a",
                 "issuedAt": "2026-12-28T10:02:50+00:00", "retryOf": "att-timeout-partial"},
                {"attemptId": "att-excluded", "replicateId": "rep-b",
                 "issuedAt": "2026-12-28T10:03:05+00:00", "retryOf": None},
                {"attemptId": "att-interrupted", "replicateId": "rep-c",
                 "issuedAt": "2026-12-28T10:03:05+00:00", "retryOf": None},
            ],
        }
        outcomes = [
            {"attemptId": "att-root-fail", "status": "failed", "packageSha256": attempts["fail"]["sha256"],
             "reason": "Synthetic infrastructure failure retained as a failed package."},
            {"attemptId": "att-timeout-partial", "status": "failed", "packageSha256": attempts["timeout"]["sha256"],
             "reason": "Synthetic timeout with partial output; not a completed measurement."},
            {"attemptId": "att-selected", "status": "included", "packageSha256": attempts["selected"]["sha256"],
             "reason": None},
            {"attemptId": "att-excluded", "status": "measured-excluded", "packageSha256": attempts["excluded"]["sha256"],
             "reason": "Synthetic calibration diagnostic outside primary analysis."},
            {"attemptId": "att-interrupted", "status": "interrupted", "packageSha256": None,
             "reason": "Synthetic incomplete attempt with no terminal package."},
        ]
        return {"inventory": inventory, "inventorySha256": sha256(canonical(inventory)), "outcomes": outcomes}

    def _campaign_bundle(self) -> tuple[dict, dict, dict]:
        plan, plan_sha, frozen_sha = _build_plan(self.dir)
        attempts = self._campaign_attempts(plan, plan_sha)
        sel_out = attempts["selected"]["receipt"]["outputs"][0]
        exc_out = attempts["excluded"]["receipt"]["outputs"][0]
        prospective = {
            "id": "calibration-gate", "predecessorSha256": frozen_sha,
            "recordedAt": "2026-12-28T10:00:00+00:00",
            "reason": "Define diagnostic applicability before any attempt is issued.",
            "observedOutputs": [],
            "changes": [{"id": "calibration", "action": "revise", "role": "diagnostic",
                         "applicability": "Synthetic diagnostic run outside primary denominator."}],
        }
        post_obs = {
            "id": "exploratory-secondary", "predecessorSha256": sha256(canonical(prospective)),
            "recordedAt": "2026-12-28T10:04:00+00:00",
            "reason": "Record exploratory secondary reading after mixed primary result.",
            "observedOutputs": [{"attemptId": "att-selected", "outputPath": sel_out["@id"],
                                 "outputSha256": sel_out["sha256"]}],
            "changes": [{"id": "primary-endpoint", "action": "revise", "role": "secondary",
                         "applicability": "Post-observation exploratory reading only."}],
        }
        coverage = {
            "schema": "compiled-experiment-coverage/v3",
            "planSha256": plan_sha,
            "selectedAttemptId": "att-selected",
            "frozen": {"path": "experiment/obligations.json", "sha256": frozen_sha},
            "resolutions": [
                {"id": "primary-endpoint", "status": "observed", "attemptId": "att-selected",
                 "outputPath": sel_out["@id"], "outputSha256": sel_out["sha256"],
                 "finding": "Synthetic primary failed."},
                {"id": "secondary-endpoint", "status": "observed", "attemptId": "att-selected",
                 "outputPath": sel_out["@id"], "outputSha256": sel_out["sha256"],
                 "finding": "Synthetic secondary passed; overall source finding is mixed/inconclusive."},
                {"id": "calibration", "status": "amended", "amendmentId": "calibration-gate"},
            ],
            "campaign": self._campaign_census(plan_sha, attempts),
            "amendments": [prospective, post_obs],
            "amendedResolutions": [
                {"amendmentId": "calibration-gate", "resolution": {
                    "id": "calibration", "status": "observed", "attemptId": "att-excluded",
                    "outputPath": exc_out["@id"], "outputSha256": exc_out["sha256"],
                    "finding": "Synthetic diagnostic observed separately.",
                }},
                {"amendmentId": "exploratory-secondary", "resolution": {
                    "id": "primary-endpoint", "status": "pending",
                    "reason": "Needs independent follow-up beyond synthetic fixture.",
                }},
            ],
            "interpretation": {
                "comparator": "Synthetic reference fixture",
                "unitOfAnalysis": "Synthetic replicate",
                "uncertaintyMethod": "None (synthetic offline fixture)",
                "limits": ["Mixed/inconclusive primary/secondary alongside incomplete and failed attempts."],
                "endpoints": [
                    {"obligationId": "primary-endpoint", "amendmentId": None, "role": "primary"},
                    {"obligationId": "primary-endpoint", "amendmentId": "exploratory-secondary", "role": "secondary"},
                ],
                "supersedes": None,
            },
        }
        other_plan, other_sha, _ = _build_plan(
            self.dir, name="other-plan", protocol_note="\nDifferent synthetic plan.\n")
        other_fail = _build_attempt(self.dir, other_plan, other_sha, {
            "attemptId": "att-root-fail", "status": "failed",
            "startedAt": "2026-12-28T10:01:00+00:00", "endedAt": "2026-12-28T10:01:10+00:00",
        })
        return attempts, coverage, {"otherFail": other_fail}

    def test_mixed_completed_outcome_vs_incomplete_selected_attempt(self) -> None:
        plan, plan_sha, frozen_sha = _build_plan(self.dir)
        succeeded = _build_attempt(self.dir, plan, plan_sha, {
            "attemptId": "att-ok", "status": "succeeded",
            "startedAt": "2026-12-28T10:01:00+00:00", "endedAt": "2026-12-28T10:01:10+00:00",
            "output": {"primary": "failed", "secondary": "passed", "conclusion": "mixed"},
        })
        failed = _build_attempt(self.dir, plan, plan_sha, {
            "attemptId": "att-incomplete", "status": "failed",
            "startedAt": "2026-12-28T10:02:00+00:00", "endedAt": "2026-12-28T10:02:10+00:00",
        })
        out = succeeded["receipt"]["outputs"][0]
        mixed_cov = {
            "schema": "compiled-experiment-coverage/v1",
            "planSha256": plan_sha, "selectedAttemptId": "att-ok",
            "frozen": {"path": "experiment/obligations.json", "sha256": frozen_sha},
            "resolutions": [
                {"id": "primary-endpoint", "status": "observed", "attemptId": "att-ok",
                 "outputPath": out["@id"], "outputSha256": out["sha256"], "finding": "Synthetic primary failed."},
                {"id": "secondary-endpoint", "status": "observed", "attemptId": "att-ok",
                 "outputPath": out["@id"], "outputSha256": out["sha256"], "finding": "Synthetic secondary passed."},
                {"id": "calibration", "status": "omitted", "reason": "Synthetic calibration omitted."},
            ],
        }
        mixed_report, mixed_zip = self._finalize(
            succeeded, mixed_cov, "mixed-completed", "Mixed/inconclusive despite completed execution.")
        self._validate_ro_profile(mixed_zip)
        mixed_cov_out = inspect_coverage(mixed_zip.read_bytes(), expected_sha256=mixed_report["packageSha256"])
        self.assertEqual(mixed_cov_out, mixed_report["coverage"])
        self.assertTrue(mixed_cov_out["sourceAccountedFor"])
        self.assertFalse(mixed_cov_out["sourceReportedObservedAsPlanned"])
        mixed_lineage = inspect_lineage(mixed_zip, expected_sha256=mixed_report["packageSha256"])
        self.assertEqual(mixed_lineage["relationships"]["attempt"]["executionStatus"], "succeeded")

        incomplete_cov = {
            "schema": "compiled-experiment-coverage/v1",
            "planSha256": plan_sha, "selectedAttemptId": "att-incomplete",
            "frozen": {"path": "experiment/obligations.json", "sha256": frozen_sha},
            "resolutions": [
                {"id": "primary-endpoint", "status": "pending", "reason": "Execution failed before output."},
                {"id": "secondary-endpoint", "status": "omitted", "reason": "Skipped after failure."},
            ],
        }
        inc_report, inc_zip = self._finalize(
            failed, incomplete_cov, "incomplete-selected", "Incomplete attempt; no scientific outcome.")
        self._validate_ro_profile(inc_zip)
        self.assertFalse(inc_report["coverage"]["sourceAccountedFor"])
        self.assertFalse(inc_report["coverage"]["sourceReportedObservedAsPlanned"])
        self.assertEqual(inc_report["coverage"]["obligations"][2]["status"], "unreported")
        inc_lineage = inspect_lineage(inc_zip, expected_sha256=inc_report["packageSha256"])
        self.assertEqual(inc_lineage["relationships"]["attempt"]["executionStatus"], "failed")

        bad_inventory = {
            "campaignId": "reject-failed-selected", "planSha256": plan_sha,
            "cutoff": "2026-12-28T10:05:00+00:00", "scope": "complete",
            "issued": [{"attemptId": "att-incomplete", "replicateId": "rep-a",
                        "issuedAt": "2026-12-28T10:01:50+00:00", "retryOf": None}],
        }
        bad_campaign = {
            **incomplete_cov, "schema": "compiled-experiment-coverage/v2",
            "campaign": {"inventory": bad_inventory, "inventorySha256": sha256(canonical(bad_inventory)),
                         "outcomes": [{"attemptId": "att-incomplete", "status": "included",
                                       "packageSha256": failed["sha256"], "reason": None}]},
        }
        with self.assertRaisesRegex(PackageError, "successful execution with retained outputs"):
            self._finalize(failed, bad_campaign, "reject-failed-v2", "Must fail.")
        self.assertFalse((self.dir / "reject-failed-v2.zip").exists())

    def test_retained_failed_and_timed_out_packages_in_amended_campaign_census(self) -> None:
        attempts, coverage, _ = self._campaign_bundle()
        report, final_zip = self._finalize(
            attempts["selected"], coverage, "portable-campaign-v3",
            "Mixed/inconclusive selected outcome alongside retained failed, timed-out, and interrupted attempts.")
        self._validate_ro_profile(final_zip)
        final_bytes = final_zip.read_bytes()
        self.assertEqual(verify_bytes(final_bytes)["scope"], "package-integrity-only")
        readout = inspect_coverage(final_bytes, expected_sha256=report["packageSha256"])
        self.assertEqual(readout, report["coverage"])
        self.assertTrue(readout["sourceAccountedFor"])
        self.assertFalse(readout["sourceReportedObservedAsPlanned"])
        census = readout["campaign"]
        self.assertEqual((census["campaignDenominator"], census["recordedReplicates"],
                          census["recordedRetries"]), (5, 3, 2))
        self.assertEqual([row["status"] for row in census["attempts"]],
                         ["failed", "failed", "included", "measured-excluded", "interrupted"])
        self.assertEqual([row["timing"] for row in readout["amendments"]],
                         ["prospective", "post-observation"])
        self.assertEqual(readout["amendments"][1]["availableAttemptIds"], ["att-excluded", "att-selected"])
        with zipfile.ZipFile(final_zip) as archive:
            for key in ("fail", "timeout", "excluded"):
                digest = attempts[key]["sha256"]
                self.assertEqual(sha256(archive.read(attempt_member(digest))), digest)
        lineage = inspect_lineage(final_zip, expected_sha256=report["packageSha256"])
        self.assertEqual(lineage["relationships"]["coverage"]["outcomeCounts"],
                         {"failed": 2, "included": 1, "measured-excluded": 1, "interrupted": 1})
        cli = subprocess.run(
            [sys.executable, "-m", "experiment_compiler", "inspect-coverage",
             str(final_zip), "--expected-sha256", report["packageSha256"]],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(cli.stdout), readout)

    def test_failed_and_timed_out_packages_cannot_masquerade_as_measured_evidence(self) -> None:
        attempts, coverage, extra = self._campaign_bundle()
        timeout_out = attempts["timeout"]["receipt"]["outputs"][0]
        cases = (
            ("cite-timeout-observed", "verified measured campaign attempt"),
            ("cite-timeout-amendment", "exact evidence available"),
            ("succeeded-as-failed", "conflicts with retained execution"),
            ("timeout-as-excluded", "successful execution with retained outputs"),
            ("interrupted-with-zip", "Only measured or terminal failed"),
            ("wrong-plan-failed", "belongs to a different plan"),
        )
        for name, expected in cases:
            with self.subTest(case=name):
                bad = copy.deepcopy(coverage)
                if name == "cite-timeout-observed":
                    bad["resolutions"][0].update(
                        attemptId="att-timeout-partial",
                        outputPath=timeout_out["@id"], outputSha256=timeout_out["sha256"],
                    )
                elif name == "cite-timeout-amendment":
                    bad["amendments"][1]["observedOutputs"] = [{
                        "attemptId": "att-timeout-partial",
                        "outputPath": timeout_out["@id"], "outputSha256": timeout_out["sha256"],
                    }]
                elif name == "succeeded-as-failed":
                    bad["campaign"]["outcomes"][3]["status"] = "failed"
                elif name == "timeout-as-excluded":
                    bad["campaign"]["outcomes"][1]["status"] = "measured-excluded"
                elif name == "interrupted-with-zip":
                    bad["campaign"]["outcomes"][4]["packageSha256"] = attempts["fail"]["sha256"]
                elif name == "wrong-plan-failed":
                    bad["campaign"]["outcomes"][0]["packageSha256"] = extra["otherFail"]["sha256"]
                with self.assertRaisesRegex(PackageError, expected):
                    self._finalize(attempts["selected"], bad, name, "Rejected case.")
                self.assertFalse((self.dir / f"{name}.zip").exists())

    def test_tampered_retained_failed_attempt_fails_coverage_and_lineage(self) -> None:
        attempts, coverage, _ = self._campaign_bundle()
        report, final_zip = self._finalize(
            attempts["selected"], coverage, "tamper-source", "Baseline valid v3 package.")
        digest = attempts["fail"]["sha256"]
        member = attempt_member(digest)
        with zipfile.ZipFile(final_zip) as archive:
            files = {name: archive.read(name) for name in archive.namelist() if name != MANIFEST}
            parent_manifest = json_value(archive.read(MANIFEST))
        crate = json_value(files["ro-crate-metadata.json"])
        node = next(item for item in crate["@graph"] if item["@id"] == member)
        node["sha256"] = "0" * 64
        files["ro-crate-metadata.json"] = canonical(crate)
        stage = self.dir / "tampered"
        stage.mkdir()
        tampered = stage / "tampered.zip"
        recipe = {
            "buildRecipeVersion": 1, "id": "tampered-campaign",
            "title": "Synthetic tampered campaign",
            "profile": "compiled-experiment-lifecycle-v1",
            "manifest": {key: value for key, value in parent_manifest.items() if key != "members"},
        }
        rebuilt = compile_source_closure(stage, tampered, stage / "tampered.source", files, recipe, "inner.zip")
        with self.assertRaisesRegex(PackageError, "exact File entity"):
            inspect_coverage(tampered.read_bytes(), expected_sha256=rebuilt["packageSha256"])
        edges = inspect_lineage(tampered, expected_sha256=rebuilt["packageSha256"])["relationships"]
        self.assertEqual(edges["coverage"]["status"], "conflicting")
        self.assertEqual(edges["attempt"]["status"], "verified")
        self.assertNotEqual(rebuilt["packageSha256"], report["packageSha256"])


if __name__ == "__main__":
    unittest.main()
