"""AL-004 and AL-005. Check archive relationships without running the study."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import test_protocol_coverage
import test_revision
from experiment_compiler.core import (
    PackageError, canonical, compile_package, json_value, load_recipe, sha256, sha256_file,
)
from experiment_compiler.finalization import finalize_package
from experiment_compiler.lineage import inspect_lineage
from experiment_compiler.revision import PROV, revise_package

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
STUDY = "muon-unit-hypersphere-depth3-multiseed-v1"
FINAL = EXAMPLES / (STUDY + "-final-87409154")
DIGEST = "28d2d6c6dba2ff2370b9536c4428f40dd23de4ea42a26c98f3e8225b4dd9a8c4"
ATTEMPT = "0fb8db51740f3f48e2bbcf20b4cbb0cbbe6ac9dc2b931439ba71617c3fb94b89"
PLAN = "fec4f9d2270a40deebe580e376dfbf23ddb799059b4b67cadef211fa4d9c833a"
PODMAN = EXAMPLES / "linear-regression-podman-lifecycle-v1"
REVISION = PROV + "wasRevisionOf"
DERIVED = PROV + "wasDerivedFrom"


class LineageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_selected_attempt_and_plan_are_exact(self):
        command = [sys.executable, "-m", "experiment_compiler", "inspect-lineage", str(FINAL / "final.zip"),
                   "--expected-sha256", DIGEST, "--recipe", str(FINAL / "experiment.json")]
        report = json.loads(subprocess.check_output(command, cwd=ROOT))
        self.assertEqual((report["scope"], report["role"]), ("offline-package-lineage", "finalization"))
        self.assertEqual(report["scientificReproduction"], "not-run")
        edges = report["relationships"]
        self.assertEqual(edges["recipe"]["id"], FINAL.name)
        self.assertEqual(edges["study"]["id"], STUDY)
        self.assertEqual(edges["localPublication"]["status"], "verified")
        self.assertEqual((edges["attempt"]["id"], edges["attempt"]["packageSha256"]), ("87409154e60d", ATTEMPT))
        self.assertEqual(edges["attempt"]["outputs"], [{
            "path": "evidence/attempts/87409154e60d/pilot-result.json",
            "sha256": "f0f50040638411905a6501b968feb6c939d9d5a7d460d017374fad27479be137", "size": 405169,
        }])
        self.assertEqual(edges["plan"]["packageSha256"], PLAN)
        self.assertEqual(edges["revision"], {"status": "missing"})
        self.assertEqual(edges["coverage"]["record"]["campaignAttemptInventory"], "unassessed")
        for edge in ("scientificAcceptance", "release", "replay"):
            self.assertEqual(edges[edge]["status"], "outside-this-check")
        with zipfile.ZipFile(FINAL / "final.zip") as archive:
            parent = self.root / "attempt.zip"
            parent.write_bytes(archive.read(edges["attempt"]["path"]))
        direct = inspect_lineage(parent, expected_sha256=ATTEMPT)
        self.assertEqual(direct["role"], "attempt")
        self.assertEqual(direct["relationships"]["plan"], edges["plan"])
        self.assertEqual(direct["relationships"]["recipe"]["status"], "missing")

    def test_query_refuses_wrong_zip_and_unpinned_recipe(self):
        package = FINAL / "final.zip"
        with self.assertRaisesRegex(PackageError, "exact package SHA-256"):
            inspect_lineage(package, expected_sha256=None)
        with self.assertRaisesRegex(PackageError, "SHA-256 mismatch"):
            inspect_lineage(package, expected_sha256="0" * 64)
        with self.assertRaisesRegex(PackageError, "complete recipe pin"):
            inspect_lineage(package, expected_sha256=DIGEST,
                            recipe_path=EXAMPLES / "linear-regression-plan-v1/experiment.json")

    def test_rehashing_a_broken_parent_action_or_output_does_not_verify_the_edge(self):
        recipe = load_recipe(FINAL / "experiment.json")
        recipe.pop("expectedPackage")
        for field, member in (
            ("sha256", "ro-crate-metadata.json"),
            ("about", "ro-crate-metadata.json"),
            ("output", "evidence/attempts/87409154e60d/pilot-result.json"),
        ):
            with self.subTest(field=field):
                stage = self.root / field
                for item in recipe["members"]:
                    target = stage / item["source"]
                    target.parent.mkdir(exist_ok=True, parents=True)
                    shutil.copyfile(FINAL / item["source"], target)
                    if item["path"] == member:
                        value = json_value(target.read_bytes())
                        if field == "output":
                            value = {"changed": True}
                        else:
                            nodes = {node["@id"]: node for node in value["@graph"]}
                            if field == "sha256":
                                nodes[f"evidence/finalization/{ATTEMPT}/parent-attempt-package.zip"][field] = "0" * 64
                            else:
                                nodes["evidence/publication-review.md"][field] = {"@id": "#different"}
                        target.write_bytes(canonical(value))
                    item.update(sha256=sha256_file(target), size=target.stat().st_size)
                path = stage / "experiment.json"
                path.write_bytes(canonical(recipe))
                output = stage / "changed.zip"
                digest = compile_package(path, output)["packageSha256"]
                edges = inspect_lineage(output, expected_sha256=digest)["relationships"]
                self.assertEqual(edges["attempt"]["status"], "conflicting")
                self.assertEqual(edges["plan"]["status"], "missing")

    def test_revision_and_legacy_packages_do_not_acquire_attempts(self):
        for example, role in (("linear-regression-podman-lifecycle-v1", "plan"), ("linear-regression-v1", "legacy")):
            recipe = EXAMPLES / example / "experiment.json"
            path = self.root / f"{role}.zip"
            digest = compile_package(recipe, path)["packageSha256"]
            result = inspect_lineage(path, expected_sha256=digest, recipe_path=recipe)
            self.assertEqual(result["role"], role)
            edges = result["relationships"]
            self.assertNotEqual(edges["attempt"]["status"], "verified")
            if role == "plan":
                self.assertEqual(edges["revision"]["status"], "superseded")
                self.assertNotEqual(edges["study"]["closureId"], edges["study"]["id"])

    def _edited(self, source, edit):
        """Recompile a disposable closure so each adverse graph passes byte verification."""
        recipe = load_recipe(source / "experiment.json")
        recipe.pop("expectedPackage", None)
        files = {row["path"]: (source / row["source"]).read_bytes() for row in recipe["members"]}
        crate = json_value(files["ro-crate-metadata.json"])
        nodes = {node["@id"]: node for node in crate["@graph"]}
        edit(nodes, files)
        crate["@graph"] = list(nodes.values())
        files["ro-crate-metadata.json"] = canonical(crate)
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            path = Path(tmp) / "experiment.json"
            recipe["members"] = []
            for name, data in files.items():
                test_revision._store_catalog_member(path, recipe, name, data)
            path.write_bytes(canonical(recipe))
            package = Path(tmp) / "edited.zip"
            digest = compile_package(path, package)["packageSha256"]
            return inspect_lineage(package, expected_sha256=digest)["relationships"]

    def test_muon_cannot_acquire_an_unresolved_or_foreign_revision(self):
        parent = next(PODMAN.rglob("parent-plan-package.zip"))
        path = parent.relative_to(PODMAN).as_posix()
        for retained in (False, True):
            def edit(nodes, files, include=retained):
                nodes["./"][REVISION] = {"@id": path}
                if include:
                    files[path] = parent.read_bytes()
                    nodes[path] = {"@id": path, "@type": "File", "sha256": sha256_file(parent),
                                   "contentSize": len(files[path])}
                    nodes["./"]["hasPart"].append({"@id": path})

            with self.subTest(retained=retained):
                edges = self._edited(FINAL, edit)
                self.assertEqual(edges["revision"]["status"], "conflicting")
                for edge in ("attempt", "plan", "localPublication"):
                    self.assertEqual(edges[edge]["status"], "verified", edges[edge])

    def test_plan_revision_checks_same_study_and_prior_runner(self):
        def edit(nodes, files, case):
            root = nodes["./"]
            path = root[REVISION]["@id"]
            runner = nodes["experiment/runner.json"]
            previous = nodes[runner[REVISION]["@id"]]
            if case == "study":
                root["identifier"] = "different-study"
            elif case == "size":
                nodes[path]["contentSize"] += 1
            elif case == "protocol":
                files[root["mainEntity"]["@id"]] += b"changed"
            elif case == "previous":
                previous["sha256"] = "a" * 64
            elif case == "derivation":
                previous[DERIVED] = {"@id": "experiment/runner.json"}
            elif case == "unlisted":
                root["hasPart"].remove({"@id": path})
            elif case == "orphan":
                del root[REVISION]
            elif case == "protocol-claim":
                nodes[root["mainEntity"]["@id"]][REVISION] = runner[REVISION]
            else:
                renamed = (path.replace(path.split("/")[2], "a" * 64) if case == "path"
                           else path.replace("parent-plan", "parent-attempt"))
                root["hasPart"].remove({"@id": path})
                root["hasPart"].append({"@id": renamed})
                root[REVISION] = previous[DERIVED] = {"@id": renamed}
                nodes[renamed] = {**nodes.pop(path), "@id": renamed}
                files[renamed] = files.pop(path)

        for case in ("study", "size", "protocol", "previous", "derivation", "unlisted", "orphan",
                     "protocol-claim", "path", "kind"):
            with self.subTest(case=case):
                edges = self._edited(PODMAN, lambda nodes, files, c=case: edit(nodes, files, c))
                self.assertEqual(edges["revision"]["status"], "conflicting")

    def test_attempt_revision_is_preserved_by_the_runner_and_finalizer(self):
        fixture = test_revision.RevisionTests()
        parent, _, _, selected = fixture._attempt(self.root)
        revised = self.root / "revised.zip"
        digest = sha256_file(parent)
        revise_package(parent, fixture._revision_recipe(self.root), revised,
                       expected_sha256=digest, attempt_id=selected)
        work = self.root / "second"
        work.mkdir()
        attempt, _, _, selected = fixture._attempt(work, revised.with_suffix(".source") / "experiment.json")
        final = self.root / "final.zip"
        note = self.root / "note.md"
        note.write_bytes(b"Synthetic revision fixture.\n")
        finalize_package(attempt, final, expected_sha256=sha256_file(attempt), attempt_id=selected,
                         experiment_id="revision-final", title="Synthetic revision", decision_path=note,
                         review_path=note, decision_summary="Synthetic", review_summary="Fixture", reviewer_name="Fixture")
        for package in (revised, attempt, final):
            with self.subTest(package=package.name):
                result = inspect_lineage(package, expected_sha256=sha256_file(package))
                self.assertEqual(result["relationships"]["revision"], {
                    "status": "superseded", "reference": f"evidence/revisions/{digest}/parent-attempt-package.zip",
                    "packageSha256": digest})

        def erase(nodes, files):
            root = nodes["./"]
            root.pop(REVISION)
            protocol = nodes[root["mainEntity"]["@id"]]
            protocol.pop(REVISION)
            protocol.pop(DERIVED)

        def replace_protocol(nodes, files):
            protocol = nodes[nodes["./"]["mainEntity"]["@id"]]
            prior = nodes.pop(protocol[REVISION]["@id"])
            data = files[protocol["@id"]]
            urn = "urn:sha256:" + sha256(data)
            protocol[REVISION] = {"@id": urn}
            nodes[urn] = {**prior, "@id": urn, "sha256": sha256(data), "contentSize": len(data)}

        for package, edit in ((final, erase), (attempt, erase), (revised, replace_protocol)):
            with self.subTest(package=package):
                edges = self._edited(package.with_suffix(".source"), edit)
                self.assertEqual(edges["revision"]["status"], "conflicting")

    def test_campaign_keeps_the_partial_denominator(self):
        fixture = test_protocol_coverage.ProtocolCoverageTests()
        attempt, attempt_id, coverage, _ = fixture.campaign_fixture(self.root)
        campaign = coverage["campaign"]
        campaign["inventory"]["scope"] = "partial"
        del campaign["inventory"]["issued"][0]
        campaign["inventorySha256"] = sha256(canonical(campaign["inventory"]))
        del campaign["outcomes"][0]
        campaign["outcomes"].pop()
        _, output, _ = fixture.finalize(self.root, attempt, attempt_id, coverage, "partial-campaign")
        edges = inspect_lineage(output, expected_sha256=sha256_file(output))["relationships"]
        self.assertEqual(edges["attempt"]["status"], "verified", edges["attempt"])
        result = edges["coverage"]
        self.assertEqual(result["status"], "verified", result)
        self.assertIsNone(result["record"]["campaign"]["campaignDenominator"])
        self.assertEqual(result["outcomeCounts"], {"included": 1, "measured-excluded": 1, "unreported": 1})
