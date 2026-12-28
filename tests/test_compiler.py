"""Real POC parity, generic recipe support and hostile-input regression tests."""
from __future__ import annotations
import copy
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
import zipfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from offline_fixture_helpers import offline_operations

from experiment_compiler.archive_policy import ArchiveMemberReader, PackageReadPolicy, ResourcePolicyError
from experiment_compiler.assembly import compile_source_closure
from experiment_compiler.catalog import describe_catalog, describe_recipe, discover_recipes
from experiment_compiler.core import (MANIFEST, PackageError, _verify_members, canonical, compile_package,
    json_value, load_recipe, manifest_for, safe_path, sha256, unique_paths, verify_bytes, verify_package)
from experiment_compiler.resources import bytes_to_mib_minimum, seconds_to_cwl_limit

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/issue-164"
SELF_CONTAINED = ROOT / "examples/linear-regression-v1"
EXPECTED = "45ab246ccfd4ca636e1ad50e8edf068125a111b46b6bcb2b86ac1d811f523341"
GIT_LFS_POINTER = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"a" * 64 + b"\nsize 4096\n"
SYNTHETIC_MANIFEST = {
    "schemaVersion": 1,
    "packageType": "compiled-experiment",
    "profile": "compiled-experiment-v1",
    "status": "reproducible",
    "source": {"repository": "synthetic-package-fixture", "commit": "1" * 40},
    "standards": {},
    "evidence": {},
}
COMPILE_WITH_ENVIRONMENT_PROBE = """
import json
import locale
import os
import sys
import time

try:
    active_locale = locale.setlocale(locale.LC_ALL, os.environ["LC_ALL"])
except locale.Error:
    raise SystemExit(77)

timezone_offset = None
if hasattr(time, "tzset"):
    time.tzset()
    timezone_offset = time.timezone

creation_mask = None
if os.name == "posix":
    creation_mask = os.umask(0)
    os.umask(creation_mask)

print(json.dumps({
    "locale": active_locale,
    "timezone_offset": timezone_offset,
    "hash_probe": hash("compiler-environment-probe"),
    "umask": creation_mask,
}), file=sys.stderr, flush=True)

from experiment_compiler.__main__ import main

raise SystemExit(main(["compile", *sys.argv[1:]]))
"""


def _fixture_inventory(members: list[tuple[str, bytes]]) -> list[dict]:
    return [{"path": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
            for name, data in members]


def _fixture_recipe(name: str, data: bytes) -> str:
    row, = _fixture_inventory([(name, data)])
    return json.dumps({
        "buildRecipeVersion": 1, "id": "fixture", "title": "Synthetic fixture",
        "profile": "compiled-experiment-v1", "manifest": SYNTHETIC_MANIFEST,
        "members": [{**row, "source": name}],
    })


def _fixture_archive(members: list[tuple[str, bytes]], manifest: bytes | None = None) -> bytes:
    """Serialize a test archive directly, independently of the Compiler."""
    if manifest is None:
        manifest = json.dumps({**SYNTHETIC_MANIFEST, "members": _fixture_inventory(members)}).encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(MANIFEST, manifest)
        for name, data in members:
            info = zipfile.ZipInfo(name)
            # Preserve the declared name even when ZipInfo translates Windows separators.
            info.filename = name
            archive.writestr(info, data)
    return buffer.getvalue()


class CompilerTests(unittest.TestCase):
    def test_recipe_read_has_operational_byte_ceiling(self):
        from experiment_compiler.core import RECIPE_MAX_BYTES
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "oversized.json"
            path.write_bytes(b" " * (RECIPE_MAX_BYTES + 1))
            with self.assertRaisesRegex(PackageError, "caller resource budget"):
                load_recipe(path)

    def test_cwl_resource_unit_conversions_are_conservative_and_reject_unknown(self):
        # The smallest valid positive budgets are part of the admission boundary.
        self.assertEqual(bytes_to_mib_minimum(1), 1)
        self.assertEqual(seconds_to_cwl_limit(1), 1)
        self.assertEqual(bytes_to_mib_minimum(1024 * 1024), 1)
        self.assertEqual(bytes_to_mib_minimum(1024 * 1024 + 1), 2)
        self.assertEqual(seconds_to_cwl_limit(30), 30)
        self.assertEqual(seconds_to_cwl_limit(30.01), 31)

        # PackageError text is surfaced directly by the CLI, so preserve the
        # diagnostic category without pinning the entire sentence verbatim.
        for value in (0, -1, True, "unknown"):
            with self.subTest(value=value), self.assertRaisesRegex(PackageError, "positive integer"):
                bytes_to_mib_minimum(value)
        for value in (True, "unknown"):
            with self.subTest(value=value), self.assertRaisesRegex(PackageError, "must be numeric"):
                seconds_to_cwl_limit(value)
        for value in (0, -1, float("inf"), float("nan")):
            with self.subTest(value=value), self.assertRaisesRegex(PackageError, "finite and positive"):
                seconds_to_cwl_limit(value)

    def test_public_recipe_excludes_unselected_private_workspace_identifiers(self):
        fixture = self.root / "public-fixture"
        shutil.copytree(SELF_CONTAINED, fixture)
        recipe_path = fixture / "experiment.json"
        private_path = "unreviewed-workspace.txt"
        markers = ("synthetic-private-worker-917", "/scratch/synthetic-private-318",
                   "synthetic-private-prompt-619")
        private_bytes = ("\n".join(markers) + "\n").encode()
        (fixture / private_path).write_bytes(private_bytes)
        package = self.root / "public.zip"
        compile_package(recipe_path, package)
        original = package.read_bytes()
        recipe = load_recipe(recipe_path)
        verify_bytes(original, recipe=recipe)
        projection = canonical(describe_catalog(fixture))
        with zipfile.ZipFile(package) as archive:
            self.assertNotIn(private_path, archive.namelist())
            admitted = b"".join(archive.read(name) for name in archive.namelist())
            for marker in markers:
                self.assertNotIn(marker.encode(), admitted)
                self.assertNotIn(marker.encode(), projection)
            pairs = [(info, archive.read(info.filename)) for info in archive.infolist()]
        # A self-consistent inventory and a payload's publication claim cannot
        # authorize a member absent from the exact reviewed recipe.
        modified = io.BytesIO()
        with zipfile.ZipFile(modified, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for info, content in pairs:
                if info.filename == MANIFEST:
                    manifest = json.loads(content)
                    manifest["members"].append({"path": private_path,
                        "sha256": sha256(private_bytes), "size": len(private_bytes)})
                    manifest["evidence"]["publicationClaim"] = "all files reviewed for public export"
                    content = canonical(manifest)
                archive.writestr(info, content)
            archive.writestr(private_path, private_bytes)
        tampered = modified.getvalue()
        self.assertEqual(verify_bytes(tampered)["scope"], "package-integrity-only")
        reviewed = copy.deepcopy(recipe)
        reviewed.pop("expectedPackage")
        with self.assertRaisesRegex(PackageError, "differs from reviewed recipe"):
            verify_bytes(tampered, recipe=reviewed)
        with self.assertRaises(PackageError):
            verify_bytes(tampered, recipe=recipe)

    def test_git_lfs_pointer_is_not_accepted_as_payload_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(SELF_CONTAINED, root / "example")
            recipe = load_recipe(root / "example/experiment.json")
            item = next(item for item in recipe["members"] if item["path"] == "experiment/data.csv")
            data = root / "example" / item["source"]
            data.write_bytes(GIT_LFS_POINTER)
            item["sha256"] = sha256(GIT_LFS_POINTER)
            item["size"] = len(GIT_LFS_POINTER)
            (root / "example/experiment.json").write_bytes(canonical(recipe))
            with self.assertRaisesRegex(PackageError, "Git LFS pointer is not the referenced payload"):
                compile_package(root / "example/experiment.json", root / "pointer.zip")

    def test_member_verification_rejects_a_git_lfs_placeholder(self):
        digest = sha256(GIT_LFS_POINTER)
        info = zipfile.ZipInfo("sample.txt")
        info.file_size = len(GIT_LFS_POINTER)
        item = {"path": info.filename, "sha256": digest, "size": info.file_size}
        with patch.object(ArchiveMemberReader, "read", autospec=True) as read:
            read.return_value = (digest, info.file_size, bytearray(GIT_LFS_POINTER))
            with zipfile.ZipFile(io.BytesIO(), "w") as archive:
                reader = ArchiveMemberReader(archive, None)
                with self.assertRaisesRegex(PackageError, "Git LFS pointer is not the referenced payload"):
                    _verify_members(reader, {info.filename: info}, [item], set())
                read.assert_called_once_with(reader, info, capture=True)

    def test_both_entrypoints_require_lfs_payloads(self):
        notes = b"sample notes\n"
        payload = self.root / "notes.txt"
        recipe_path = self.root / "fixture.json"
        archive_path = self.root / "independent.zip"
        pointers = (
            GIT_LFS_POINTER,
            GIT_LFS_POINTER.replace(b"git-lfs.github.com", b"hawser.github.com").replace(b"\n", b"\r\n"),
            GIT_LFS_POINTER.replace(b"https://git-lfs.github.com/spec/v1", b"http://git-media.io/v/2"),
            GIT_LFS_POINTER.replace(b"\noid ", b"\next-0-fixture sha256:" + b"b" * 64 + b"\noid "),
        )
        for data in (notes, *pointers):
            with self.subTest(pointer=data != notes), offline_operations():
                archive_path.write_bytes(_fixture_archive([("notes.txt", data)]))
                payload.write_bytes(data)
                recipe_path.write_text(_fixture_recipe("notes.txt", data), encoding="utf-8")
                output = self.root / ("positive.zip" if data == notes else "missing-payload.zip")
                if data == notes:
                    self.assertEqual(verify_package(archive_path)["status"], "integrity-verified")
                    compile_package(recipe_path, output)
                    self.assertEqual(verify_package(output)["status"], "integrity-verified")
                else:
                    with self.assertRaisesRegex(PackageError, "Git LFS pointer is not the referenced payload"):
                        verify_package(archive_path)
                    with self.assertRaisesRegex(PackageError, "Git LFS pointer is not the referenced payload"):
                        compile_package(recipe_path, output)
                    self.assertFalse(output.exists())

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        shutil.copytree(EXAMPLE, self.root / "example")
        self.recipe_path = self.root / "example/experiment.json"
        self.output = self.root / "poc.zip"

    def recipe(self):
        return json.loads(self.recipe_path.read_text())

    def save(self, recipe):
        self.recipe_path.write_bytes(canonical(recipe))

    def build(self):
        compile_package(self.recipe_path, self.output)
        return self.output.read_bytes()

    def mutate_zip(self, transform):
        raw = self.build()
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            pairs = [(i, z.read(i)) for i in z.infolist()]
        modified = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(modified, "w") as z:
                for info, data in transform(pairs):
                    z.writestr(info, data)
        return modified.getvalue()

    def test_published_poc_exact_sha_size_manifest_and_rebuild(self):
        raw = self.build()
        self.assertEqual((sha256(raw), len(raw)), (EXPECTED, 15296))
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertEqual(len(z.infolist()), 9)
            self.assertEqual(z.read(MANIFEST), (EXAMPLE / "reference-manifest.json").read_bytes())
        second = self.root / "second.zip"
        for path in (self.root / "example/inputs").iterdir():
            os.utime(path, (1234567890, 1234567890))
        compile_package(self.recipe_path, second)
        self.assertEqual(raw, second.read_bytes())
        # Same output is idempotent rather than an overwrite/error.
        compile_package(self.recipe_path, self.output)

    def compile_in_environment(self, recipe, label, *, overrides=None, mask=0o022):
        output = self.root / f"{label}.zip"
        environment = {
            **os.environ,
            "LC_ALL": "C",
            "TZ": "UTC0",
            "PYTHONHASHSEED": "7",
            "PYTHONPATH": str(ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONCOERCECLOCALE": "0",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            **(overrides or {}),
        }
        posix_options = {"umask": mask} if os.name == "posix" else {}
        result = subprocess.run(
            [sys.executable, "-c", COMPILE_WITH_ENVIRONMENT_PROBE, str(recipe), "--output", str(output)],
            cwd=self.root, env=environment, capture_output=True, encoding="utf-8", timeout=30, **posix_options,
        )
        if result.returncode == 77 and overrides and "LC_ALL" in overrides:
            return None
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return output.read_bytes(), json.loads(result.stderr)

    def test_lifecycle_package_bytes_are_stable_across_hash_seeds_and_source_paths(self):
        recipe, _, _ = self.lifecycle_fixture()
        baseline, observed = self.compile_in_environment(recipe, "baseline")
        archive, varied = self.compile_in_environment(recipe, "seed", overrides={"PYTHONHASHSEED": "89"})
        self.assertNotEqual(varied["hash_probe"], observed["hash_probe"])
        self.assertEqual(archive, baseline)
        relocated = self.root / "relocated source"
        shutil.copytree(recipe.parent, relocated)
        archive, _ = self.compile_in_environment(relocated / recipe.name, "relocated")
        self.assertEqual(archive, baseline)

    def test_lifecycle_package_bytes_are_stable_across_source_mtimes(self):
        recipe, _, _ = self.lifecycle_fixture()
        member = recipe.parent / "experiment/README.md"
        baseline, _ = self.compile_in_environment(recipe, "baseline")
        original_mtime = member.stat().st_mtime_ns
        os.utime(member, (946684800, 946684800))
        self.assertNotEqual(member.stat().st_mtime_ns, original_mtime)
        archive, _ = self.compile_in_environment(recipe, "mtime")
        self.assertEqual(archive, baseline)

    @unittest.skipUnless(os.name == "posix", "POSIX source modes and child umask require a POSIX host")
    def test_lifecycle_package_bytes_are_stable_across_source_modes_and_umasks(self):
        recipe, _, _ = self.lifecycle_fixture()
        baseline, observed = self.compile_in_environment(recipe, "baseline")
        with self.subTest(setting="child umask"):
            archive, varied = self.compile_in_environment(recipe, "umask", mask=0o077)
            self.assertEqual(observed["umask"], 0o022)
            self.assertEqual(varied["umask"], 0o077)
            self.assertEqual(archive, baseline)
        with self.subTest(setting="readable source mode"):
            member = recipe.parent / "experiment/README.md"
            original_mode = stat.S_IMODE(member.stat().st_mode)
            wanted_mode = 0o600 if original_mode != 0o600 else 0o644
            member.chmod(wanted_mode)
            if stat.S_IMODE(member.stat().st_mode) != wanted_mode:
                self.skipTest("temporary filesystem does not retain POSIX file modes")
            archive, _ = self.compile_in_environment(recipe, "mode")
            self.assertEqual(archive, baseline)

    @unittest.skipUnless(hasattr(time, "tzset"), "host Python cannot apply a child TZ override")
    def test_lifecycle_package_bytes_are_stable_across_timezones(self):
        recipe, _, _ = self.lifecycle_fixture()
        baseline, observed = self.compile_in_environment(recipe, "baseline")
        archive, varied = self.compile_in_environment(recipe, "timezone", overrides={"TZ": "EST5"})
        self.assertEqual(observed["timezone_offset"], 0)
        self.assertEqual(varied["timezone_offset"], 5 * 60 * 60)
        self.assertEqual(archive, baseline)

    def test_lifecycle_package_bytes_are_stable_across_available_locales(self):
        recipe, _, _ = self.lifecycle_fixture()
        baseline, observed = self.compile_in_environment(recipe, "baseline")
        for index, locale_name in enumerate(("C.UTF-8", "C.utf8", "en_US.UTF-8", ".UTF-8")):
            result = self.compile_in_environment(recipe, f"locale-{index}", overrides={"LC_ALL": locale_name})
            if result is None:
                continue
            archive, varied = result
            if varied["locale"] != observed["locale"]:
                self.assertEqual(archive, baseline)
                return
        self.skipTest("no alternate locale from the test candidates is available")

    def test_compile_and_both_verifiers_are_offline_for_all_profiles(self):
        lifecycle_recipe, _, _ = self.lifecycle_fixture()
        for path in (self.recipe_path, SELF_CONTAINED / "experiment.json", lifecycle_recipe):
            recipe = load_recipe(path)
            output = self.root / f"{recipe['profile']}.zip"
            with self.subTest(profile=recipe["profile"]), offline_operations():
                built = compile_package(path, output)
                raw = output.read_bytes()
                checked = verify_package(output, recipe=recipe)
                self.assertEqual(verify_bytes(raw, recipe=recipe), checked)
                self.assertEqual(checked["packageSha256"], built["packageSha256"])
                self.assertEqual(checked["scope"], "package-integrity-only")
                self.assertEqual(checked["scientificReproduction"], "not-run")
                with self.assertRaisesRegex(PackageError, "SHA-256 mismatch"):
                    verify_package(output, expected_sha256="0" * 64)
                with self.assertRaisesRegex(PackageError, "SHA-256 mismatch"):
                    verify_bytes(raw, expected_sha256="0" * 64)
                self.assertEqual(output.read_bytes(), raw)

        with zipfile.ZipFile(self.root / "compiled-experiment-lifecycle-v1.zip") as archive:
            self.assertIn(b"raise AssertionError", archive.read("experiment/runner.py"))

    def test_generic_second_recipe_has_no_issue164_assumptions(self):
        recipe = self.recipe()
        recipe.pop("expectedPackage")
        recipe["id"] = "tiny-public-example"
        recipe["manifest"]["source"] = {"repository": "example/research", "commit": "a" * 40}
        recipe["manifest"]["evidence"] = {"note": "synthetic packaging fixture, no scientific evidence"}
        content = b"a different public experiment\n"
        (self.recipe_path.parent / "tiny.txt").write_bytes(content)
        recipe["members"] = [{"source": "tiny.txt", "path": "research/README.txt",
                              "sha256": sha256(content), "size": len(content)}]
        self.save(recipe)
        result = verify_bytes(self.build(), recipe=load_recipe(self.recipe_path))
        self.assertEqual(result["source"]["repository"], "example/research")
        self.assertFalse(result["matchedExpectedPackage"])

    def test_compiled_experiment_v1_builds_without_issue164_logic(self):
        output = self.root / "self-contained.zip"
        result = compile_package(SELF_CONTAINED / "experiment.json", output)
        self.assertEqual(result["profile"], "compiled-experiment-v1")
        self.assertEqual(result["source"]["repository"], "pH34r-pH/experiment-compiler")
        checked = verify_bytes(output.read_bytes(), recipe=load_recipe(SELF_CONTAINED / "experiment.json"))
        self.assertEqual(checked["profile"], "compiled-experiment-v1")
        self.assertEqual(checked["memberCount"], 18)

    def lifecycle_fixture(self, *, action_status=None, process_run=False, directory="lifecycle"):
        root = self.root / directory
        root.mkdir()
        files = {
            "README.md": b"# Prospective example\n\n## Hypothesis\nA testable hypothesis.\n",
            "protocol.md": b"# Protocol\n\n## Question\nCan a plan be packaged without a result?\n\n## Method\nNo execution has occurred.\n",
            "runner.py": b"raise AssertionError('A packaged member was executed')\n",
        }
        action = {"@id": "#planned-run", "@type": "CreateAction",
                  "actionStatus": "https://schema.org/PotentialActionStatus"}
        graph = [
            {"@id": "ro-crate-metadata.json", "@type": "CreativeWork", "about": {"@id": "./"},
             "conformsTo": {"@id": "https://w3id.org/ro/crate/1.3"}},
            {"@id": "./", "@type": "Dataset", "name": "Prospective example",
             "description": "A plan-only lifecycle fixture.",
             "conformsTo": [{"@id": "https://w3id.org/ro/crate/1.3"}],
             "mainEntity": {"@id": "experiment/protocol.md"},
             "hasPart": [{"@id": "experiment/README.md"}, {"@id": "experiment/protocol.md"},
                         {"@id": "experiment/runner.py"}, {"@id": "dependency-closure.json"}],
             "variableMeasured": [{"@id": "#ram"}, {"@id": "#gpu"}]},
            {"@id": "dependency-closure.json", "@type": "File", "encodingFormat": "application/json"},
            {"@id": "experiment/protocol.md", "@type": ["File", "CreativeWork"], "name": "Prospective protocol",
             "creativeWorkStatus": "Draft", "potentialAction": {"@id": "#planned-run"}},
            action,
            {"@id": "#ram", "@type": "PropertyValue", "propertyID": "CWL ResourceRequirement.ramMin",
             "value": 32, "unitText": "MiB", "measurementTechnique": "conservative headroom; measured peak RSS plus margin",
             "valueReference": {"@id": "https://example.org/receipt#ram"}},
            {"@id": "#gpu", "@type": "PropertyValue", "propertyID": "accelerator VRAM",
             "value": "unknown", "measurementTechnique": "no approved training pilot"},
            {"@id": "experiment/README.md", "@type": "File", "encodingFormat": "text/markdown"},
            {"@id": "experiment/runner.py", "@type": ["File", "SoftwareSourceCode"],
             "programmingLanguage": "Python"},
        ]
        if process_run:
            graph[1]["conformsTo"].append({"@id": "https://w3id.org/ro/wfrun/process/0.6"})
            graph.append({"@id": "https://w3id.org/ro/wfrun/process/0.6",
                          "@type": ["CreativeWork", "Profile"], "version": "0.6"})
            graph.append({"@id": "#attempt-1", "@type": "CreateAction",
                          "actionStatus": action_status or "https://schema.org/CompletedActionStatus",
                          "instrument": {"@id": "experiment/runner.py"}})
        context = ["https://w3id.org/ro/crate/1.3/context"]
        if process_run:
            context.append("https://w3id.org/ro/terms/workflow-run/context")
        files["ro-crate-metadata.json"] = canonical({"@context": context,
            "@graph": graph})
        files["dependency-closure.json"] = canonical({"classifications": {
            "embedded": [{"item": "runner", "path": "experiment/runner.py"}],
            "external": [], "unavailable": [{"item": "frozen checkpoint weights", "id": "missing/checkpoint.bin"}]}})
        (root / "experiment").mkdir()
        members = []
        for name, content, path in (
            ("experiment/README.md", files["README.md"], "experiment/README.md"),
            ("experiment/protocol.md", files["protocol.md"], "experiment/protocol.md"),
            ("experiment/runner.py", files["runner.py"], "experiment/runner.py"),
            ("ro-crate-metadata.json", files["ro-crate-metadata.json"], "ro-crate-metadata.json"),
            ("dependency-closure.json", files["dependency-closure.json"], "dependency-closure.json"),
        ):
            if path != "ro-crate-metadata.json":
                (root / path).write_bytes(content)
            members.append({"source": name, "path": path, "sha256": sha256(content), "size": len(content)})
        (root / "ro-crate-metadata.json").write_bytes(files["ro-crate-metadata.json"])
        recipe = {
            "buildRecipeVersion": 1, "id": "prospective-example", "title": "Prospective example",
            "profile": "compiled-experiment-lifecycle-v1",
            "manifest": {"schemaVersion": 2, "packageType": "compiled-experiment",
                         "profile": "compiled-experiment-lifecycle-v1",
                         "source": {"repository": "example/research", "commit": "a" * 40},
                         "standards": {"roCrate": "1.3", "processRunCrate": "0.6"}, "evidence": {}},
            "members": members,
        }
        path = root / "experiment.json"
        path.write_bytes(canonical(recipe))
        return path, recipe, graph

    def test_lifecycle_plan_builds_without_result_or_process_run_claim(self):
        recipe_path, _, _ = self.lifecycle_fixture()
        output = self.root / "plan.zip"
        result = compile_package(recipe_path, output)
        self.assertEqual(result["profile"], "compiled-experiment-lifecycle-v1")
        self.assertEqual(result["lifecycle"], {"creativeWorkStatus": "Draft", "attemptCount": 0,
                         "processRunCrate": False, "potentialActionCount": 1,
                         "resourceMeasurements": [
                             {"propertyID": "CWL ResourceRequirement.ramMin", "value": 32, "unitText": "MiB",
                              "measurementTechnique": "conservative headroom; measured peak RSS plus margin",
                              "evidence": {"@id": "https://example.org/receipt#ram"}},
                             {"propertyID": "accelerator VRAM", "value": "unknown", "unitText": None,
                              "measurementTechnique": "no approved training pilot", "evidence": None}]})
        self.assertEqual(result["scope"], "package-integrity-only")
        self.assertEqual(result["scientificReproduction"], "not-run")
        self.assertIsNone(describe_recipe(recipe_path)["scientificInterpretation"])
        self.assertEqual(describe_catalog(recipe_path.parent)["experiments"][0]["lifecycle"]["attemptCount"], 0)

    def test_source_owned_comparison_failures_remain_integrity_valid_evidence(self):
        # Illustrative source reports, not a compiler-defined comparison schema.
        cases = (
            ("mismatched-reference", "Completed", "succeeded", "inconclusive",
             {"selectedSamples": [1, 2], "referenceSamples": [3, 4]}),
            ("failed-check", "Completed", "succeeded", "negative",
             {"checkPassed": False, "observedError": 0.4, "maximumError": 0.1}),
            ("missing-reference", "Completed", "succeeded", "inconclusive",
             {"reference": None, "omission": "reference result unavailable"}),
            ("non-comparable-reference", "Completed", "succeeded", "inconclusive",
             {"endpointUnit": "error/sample", "referenceUnit": "error/batch"}),
            ("failed-attempt", "Failed", "failed", "inconclusive",
             {"exitCode": 9, "checkPassed": None}),
            ("cancelled-attempt", "Failed", "cancelled", "inconclusive",
             {"terminationReason": "source operator cancelled", "checkPassed": None}),
        )
        for name, action_status, receipt_status, decision, evidence in cases:
            with self.subTest(case=name):
                recipe_path, recipe, graph = self.lifecycle_fixture(
                    directory=name, action_status=f"https://schema.org/{action_status}ActionStatus",
                    process_run=True)
                summary = f"{decision}: {name}; no overall winner."
                payloads = {
                    "evidence/comparison.json": canonical({"decision": decision, "winner": None,
                        "denominator": "declared selected samples", **evidence}),
                    "evidence/attempt.json": canonical({"status": receipt_status}),
                    "evidence/interpretation.md": (summary + "\n").encode(),
                }
                for path, content in payloads.items():
                    target = recipe_path.parent / path
                    target.parent.mkdir(exist_ok=True)
                    target.write_bytes(content)
                    recipe["members"].append({"source": path, "path": path,
                        "sha256": sha256(content), "size": len(content)})
                    graph[1]["hasPart"].append({"@id": path})
                    graph.append({"@id": path, "@type": "File"})
                interpretation = graph[-1]
                interpretation.update({"@type": ["File", "CreativeWork"],
                    "name": "Scientific decision and interpretation", "abstract": summary,
                    "about": {"@id": "#attempt-1"}})
                attempt = next(node for node in graph if node["@id"] == "#attempt-1")
                attempt["result"] = [{"@id": path} for path in payloads]
                metadata = recipe_path.parent / "ro-crate-metadata.json"
                metadata.write_bytes(canonical({"@context": ["https://w3id.org/ro/crate/1.3/context",
                    "https://w3id.org/ro/terms/workflow-run/context"], "@graph": graph}))
                recipe["members"][3].update(sha256=sha256(metadata.read_bytes()),
                                            size=metadata.stat().st_size)
                recipe_path.write_bytes(canonical(recipe))
                output = self.root / f"{name}.zip"
                compile_package(recipe_path, output)
                verified = verify_bytes(output.read_bytes(), recipe=load_recipe(recipe_path))
                self.assertEqual(verified["scope"], "package-integrity-only")
                self.assertEqual(verified["scientificReproduction"], "not-run")
                with zipfile.ZipFile(output) as archive:
                    for path, content in payloads.items():
                        self.assertEqual(archive.read(path), content)
                record = describe_recipe(recipe_path)
                self.assertEqual(record["scientificInterpretation"], [{
                    "record": "evidence/interpretation.md", "summary": summary,
                    "aboutAttempt": "#attempt-1"}])
                self.assertEqual(record["executionAttempts"], [{"id": "#attempt-1",
                    "actionStatus": f"https://schema.org/{action_status}ActionStatus",
                    "result": list(payloads)}])
                self.assertNotIn("scientificAcceptance", record)
                self.assertNotIn("winner", record)

    def test_lifecycle_catalog_shows_external_prerequisite_only_with_digest_size_and_license(self):
        recipe_path, recipe, graph = self.lifecycle_fixture()
        closure_path = recipe_path.parent / "dependency-closure.json"
        closure = {"classifications": {"embedded": [], "external": [{
            "item": "frozen checkpoint", "id": "https://data.example.org/frozen.npz",
            "contentUrl": "https://data.example.org/frozen.npz", "sha256": "a" * 64,
            "contentSize": 4096, "license": "https://creativecommons.org/licenses/by/4.0/"}], "unavailable": []}}
        closure_path.write_bytes(canonical(closure))
        recipe["members"][4]["sha256"] = sha256(closure_path.read_bytes())
        recipe["members"][4]["size"] = closure_path.stat().st_size
        recipe_path.write_bytes(canonical(recipe))
        record = describe_catalog(recipe_path.parent)["experiments"][0]
        self.assertEqual(record["contents"]["external"][0]["id"], "https://data.example.org/frozen.npz")
        self.assertEqual(record["unavailablePrerequisites"], [])

    def test_catalog_keeps_real_protocol_shape_and_exposes_full_source(self):
        recipe_path, recipe, _ = self.lifecycle_fixture(directory="real-protocol-shape")
        protocol = ("# Illustrative evaluation study protocol\n\n"
                    "## Preregistered endpoints\nMeasure held-out error per selected sample.\n\n"
                    "## Frozen comparison denominator\nUse the declared reference sample set; missing evidence is inconclusive.\n")
        member = next(item for item in recipe["members"] if item["path"] == "experiment/protocol.md")
        (recipe_path.parent / member["source"]).write_bytes(protocol.encode("utf-8"))
        member.update(sha256=sha256(protocol.encode()), size=len(protocol.encode()))
        recipe_path.write_bytes(canonical(recipe))
        record = describe_recipe(recipe_path)
        self.assertIsNone(record["question"])
        self.assertIsNone(record["method"])
        self.assertEqual(record["protocol"], {"record": "experiment/protocol.md", "text": protocol})

    def test_catalog_projects_attempt_status_without_scientific_verdict(self):
        for status in ("Active", "Failed", "Completed"):
            recipe_path, _, _ = self.lifecycle_fixture(
                directory=f"catalog-attempt-{status}",
                action_status=f"https://schema.org/{status}ActionStatus", process_run=True)
            record = describe_recipe(recipe_path)
            self.assertEqual(len(record["executionAttempts"]), 1)
            self.assertEqual(record["executionAttempts"][0]["actionStatus"],
                             f"https://schema.org/{status}ActionStatus")
            self.assertIsNone(record["scientificInterpretation"])
            self.assertNotIn("scientificAcceptance", record)
            self.assertNotIn("scientificReproduction", record)
        recipe_path, _, _ = self.lifecycle_fixture(directory="catalog-prospective")
        self.assertEqual(describe_recipe(recipe_path)["executionAttempts"], [])

    def test_catalog_rejects_unretained_or_ambiguous_attempt_results(self):
        for index, result in enumerate((
                {"@id": "https://example.org/unretained.json"},
                {"@id": "#ram"},
                [{"@id": "experiment/README.md"}, {"@id": "experiment/README.md"}],
                "experiment/README.md")):
            recipe_path, recipe, graph = self.lifecycle_fixture(
                directory=f"catalog-invalid-result-{index}",
                action_status="https://schema.org/CompletedActionStatus", process_run=True)
            action = next(node for node in graph if node.get("actionStatus") ==
                          "https://schema.org/CompletedActionStatus")
            action["result"] = result
            metadata = recipe_path.parent / "ro-crate-metadata.json"
            metadata.write_bytes(canonical({"@context": ["https://w3id.org/ro/crate/1.3/context",
                "https://w3id.org/ro/terms/workflow-run/context"], "@graph": graph}))
            recipe["members"][3]["sha256"] = sha256(metadata.read_bytes())
            recipe["members"][3]["size"] = metadata.stat().st_size
            recipe_path.write_bytes(canonical(recipe))
            with self.subTest(result=result), self.assertRaisesRegex(PackageError, "Catalog execution result"):
                describe_recipe(recipe_path)

    def test_lifecycle_rejects_unknown_resource_encoded_as_zero_or_with_unit(self):
        for index, measurement in enumerate((
                {"@id": "#x", "@type": "PropertyValue", "propertyID": "RAM", "value": 0,
                 "unitText": "MiB", "measurementTechnique": "unknown"},
                {"@id": "#x", "@type": "PropertyValue", "propertyID": "VRAM", "value": "unknown",
                 "unitText": "MiB", "measurementTechnique": "not measured"})):
            recipe_path, recipe, graph = self.lifecycle_fixture(directory=f"lifecycle-invalid-resource-{index}")
            graph[1]["variableMeasured"] = [{"@id": "#x"}]
            graph.append(measurement)
            metadata = recipe_path.parent / "ro-crate-metadata.json"
            metadata.write_bytes(canonical({"@context": ["https://w3id.org/ro/crate/1.3/context"], "@graph": graph}))
            recipe["members"][3]["sha256"] = sha256(metadata.read_bytes())
            recipe["members"][3]["size"] = metadata.stat().st_size
            recipe_path.write_bytes(canonical(recipe))
            with self.subTest(value=measurement["value"]), self.assertRaises(PackageError):
                compile_package(recipe_path, self.root / f"invalid-resource-{measurement['propertyID']}.zip")

    def test_lifecycle_execution_requires_explicit_action_status_and_run_profile(self):
        recipe_path, recipe, graph = self.lifecycle_fixture(
            action_status="https://schema.org/FailedActionStatus", process_run=True)
        graph.append({"@id": "#attempt-2", "@type": "CreateAction",
                      "actionStatus": "https://schema.org/FailedActionStatus",
                      "instrument": {"@id": "experiment/runner.py"}})
        metadata = recipe_path.parent / "ro-crate-metadata.json"
        metadata.write_bytes(canonical({"@context": ["https://w3id.org/ro/crate/1.3/context",
            "https://w3id.org/ro/terms/workflow-run/context"], "@graph": graph}))
        recipe["members"][3]["sha256"] = sha256(metadata.read_bytes())
        recipe["members"][3]["size"] = metadata.stat().st_size
        recipe_path.write_bytes(canonical(recipe))
        # Failed process provenance is valid package evidence, but integrity is
        # not converted into a scientific negative or a successful reproduction.
        output = self.root / "failed-attempt.zip"
        result = compile_package(recipe_path, output)
        self.assertEqual(result["lifecycle"]["attemptCount"], 2)
        self.assertEqual(result["lifecycle"]["processRunCrate"], True)
        self.assertIsNone(describe_recipe(recipe_path)["scientificInterpretation"])

        graph[-1].pop("actionStatus")
        metadata = recipe_path.parent / "ro-crate-metadata.json"
        metadata.write_bytes(canonical({"@context": ["https://w3id.org/ro/crate/1.3/context",
            "https://w3id.org/ro/terms/workflow-run/context"], "@graph": graph}))
        recipe["members"][3]["sha256"] = sha256(metadata.read_bytes())
        recipe["members"][3]["size"] = metadata.stat().st_size
        recipe_path.write_bytes(canonical(recipe))
        with self.assertRaises(PackageError):
            compile_package(recipe_path, self.root / "invalid-attempt.zip")

    def test_prospective_crate_cannot_claim_process_run_profile_without_attempt(self):
        recipe_path, recipe, graph = self.lifecycle_fixture()
        graph[1]["conformsTo"] = {"@id": "https://w3id.org/ro/wfrun/process/0.6"}
        metadata = recipe_path.parent / "ro-crate-metadata.json"
        metadata.write_bytes(canonical({"@context": ["https://w3id.org/ro/crate/1.3/context",
            "https://w3id.org/ro/terms/workflow-run/context"], "@graph": graph}))
        recipe["members"][3]["sha256"] = sha256(metadata.read_bytes())
        recipe["members"][3]["size"] = metadata.stat().st_size
        recipe_path.write_bytes(canonical(recipe))
        with self.assertRaises(PackageError):
            compile_package(recipe_path, self.root / "false-run-claim.zip")

    def test_process_run_profile_on_root_uses_base_version_on_descriptor(self):
        recipe_path, recipe, graph = self.lifecycle_fixture(process_run=True)
        graph[1]["conformsTo"] = {"@id": "https://w3id.org/ro/wfrun/process/0.6"}
        metadata = recipe_path.parent / "ro-crate-metadata.json"
        def write_recipe():
            metadata.write_bytes(canonical({"@context": ["https://w3id.org/ro/crate/1.3/context"], "@graph": graph}))
            recipe["members"][3]["sha256"] = sha256(metadata.read_bytes())
            recipe["members"][3]["size"] = metadata.stat().st_size
            recipe_path.write_bytes(canonical(recipe))
        write_recipe()
        result = compile_package(recipe_path, self.root / "process-only-profile.zip")
        self.assertTrue(result["lifecycle"]["processRunCrate"])
        self.assertEqual(result["scientificReproduction"], "not-run")
        del graph[0]["conformsTo"]
        write_recipe()
        with self.assertRaises(PackageError):
            compile_package(recipe_path, self.root / "missing-base-descriptor.zip")

    def test_lifecycle_rejects_execution_with_undescribed_instrument(self):
        recipe_path, recipe, graph = self.lifecycle_fixture(
            action_status="https://schema.org/ActiveActionStatus", process_run=True)
        graph[-1]["instrument"] = {"@id": "missing/runner.py"}
        metadata = recipe_path.parent / "ro-crate-metadata.json"
        metadata.write_bytes(canonical({"@context": ["https://w3id.org/ro/crate/1.3/context",
            "https://w3id.org/ro/terms/workflow-run/context"], "@graph": graph}))
        recipe["members"][3]["sha256"] = sha256(metadata.read_bytes())
        recipe["members"][3]["size"] = metadata.stat().st_size
        recipe_path.write_bytes(canonical(recipe))
        with self.assertRaises(PackageError):
            compile_package(recipe_path, self.root / "invalid-instrument.zip")

    def test_catalog_metadata_is_derived_from_authoritative_artifacts(self):
        descriptor = describe_recipe(SELF_CONTAINED / "experiment.json")
        self.assertEqual(descriptor["title"], "Self-contained stdlib linear-regression reproduction")
        self.assertIn("32 full-batch gradient-descent updates", descriptor["hypothesis"])
        self.assertEqual(descriptor["package"]["sha256"], "251a43f8719a17bb0898a5e5e51f4d8c22f9280b29febadd72d98ffbba20e544")
        self.assertEqual(descriptor["resources"]["ram"]["planningRamBytes"], 33554432)
        self.assertEqual(descriptor["resources"]["accelerator"]["peakVramBytes"], 0)
        self.assertEqual(descriptor["reproduction"]["entrypoint"], "experiment/reproduce.py")
        self.assertEqual(descriptor["contents"]["unavailable"], [])

    def test_podman_reuse_plan_preserves_frozen_science_and_exact_parent(self):
        original = ROOT / "examples/linear-regression-frozen-lifecycle-v1"
        prepared = ROOT / "examples/linear-regression-podman-lifecycle-v1"
        parent, child = self.root / "parent.zip", self.root / "podman.zip"
        parent_report = compile_package(original / "experiment.json", parent)
        report = compile_package(prepared / "experiment.json", child)
        recipe = load_recipe(prepared / "experiment.json")
        verify_bytes(child.read_bytes(), recipe=recipe)
        self.assertEqual(report["packageSha256"], recipe["expectedPackage"]["sha256"])
        self.assertNotEqual(report["packageSha256"], parent_report["packageSha256"])
        self.assertEqual(report["source"], parent_report["source"])
        with zipfile.ZipFile(parent) as before, zipfile.ZipFile(child) as after:
            changed = {name for name in before.namelist() if before.read(name) != after.read(name)}
            self.assertEqual(changed, {MANIFEST, "dependency-closure.json",
                                      "experiment/runner.json", "ro-crate-metadata.json"})
            old_runner = json.loads(before.read("experiment/runner.json"))
            new_runner = json.loads(after.read("experiment/runner.json"))
            self.assertEqual(old_runner["executionMode"], "cwltool-docker")
            self.assertEqual(new_runner, dict(old_runner, executionMode="cwltool-podman"))
            graph = {node["@id"]: node for node in json.loads(after.read("ro-crate-metadata.json"))["@graph"]}
            root = graph["./"]
            reference = root["https://www.w3.org/ns/prov#wasRevisionOf"]["@id"]
            self.assertEqual(after.read(reference), parent.read_bytes())
            self.assertEqual(graph[reference]["sha256"], parent_report["packageSha256"])
            self.assertEqual(root["identifier"], "linear-regression-frozen-lifecycle-v1")
            self.assertEqual(set(after.namelist()) - set(before.namelist()),
                             {reference, "experiment/operational-handoff.md"})
        self.assertEqual(report["lifecycle"]["creativeWorkStatus"], "Draft")
        self.assertEqual(report["lifecycle"]["attemptCount"], 0)
        self.assertFalse(report["lifecycle"]["processRunCrate"])
        self.assertEqual(report["scientificReproduction"], "not-run")
        second = self.root / "podman-again.zip"
        compile_package(prepared / "experiment.json", second)
        self.assertEqual(second.read_bytes(), child.read_bytes())

    def test_prepared_podman_catalog_entry_has_no_attempts(self):
        catalog = describe_catalog(ROOT / "examples/linear-regression-podman-lifecycle-v1")
        prepared, = catalog["experiments"]
        self.assertEqual(prepared["package"]["sha256"],
                         "279caf239c6e27dcf78093c29c7dd54a5df9c1ff8c906f02c14a42f1b737dcec")
        self.assertEqual(prepared["lifecycle"]["creativeWorkStatus"], "Draft")
        self.assertEqual(prepared["lifecycle"]["attemptCount"], 0)
        self.assertEqual(prepared["executionAttempts"], [])

    def test_catalog_discovers_plan_and_published_package_without_registry(self):
        recipes = discover_recipes(ROOT / "examples")
        self.assertEqual(recipes, [ROOT / "examples/linear-regression-frozen-lifecycle-v1/experiment.json",
                                   ROOT / "examples/linear-regression-plan-v1/experiment.json",
                                   ROOT / "examples/linear-regression-podman-lifecycle-v1/experiment.json",
                                   SELF_CONTAINED / "experiment.json",
                                   ROOT / "examples/muon-comparison-plan-v1/experiment.json",
                                   ROOT / "examples/muon-unit-hypersphere-depth3-multiseed-v1-final-87409154/experiment.json"])
        catalog = describe_catalog(ROOT / "examples")
        self.assertEqual(catalog["schemaVersion"], 2)
        self.assertEqual([item["id"] for item in catalog["experiments"]],
                         ["linear-regression-frozen-lifecycle-v1", "linear-regression-plan-v1",
                          "linear-regression-podman-lifecycle-v1",
                          "stdlib-linear-regression-v1-compiled-experiment", "muon-comparison-plan-v1",
                          "muon-unit-hypersphere-depth3-multiseed-v1-final-87409154"])
        self.assertIsNone(catalog["experiments"][1]["package"])
        self.assertEqual(catalog["experiments"][1]["lifecycle"]["creativeWorkStatus"], "Draft")
        self.assertEqual(catalog["experiments"][3]["package"]["sha256"],
                         "251a43f8719a17bb0898a5e5e51f4d8c22f9280b29febadd72d98ffbba20e544")
        muon = catalog["experiments"][4]
        self.assertEqual(muon["lifecycle"]["creativeWorkStatus"], "Draft")
        self.assertEqual(muon["lifecycle"]["attemptCount"], 0)
        self.assertEqual(muon["lifecycle"]["potentialActionCount"], 1)
        self.assertFalse(muon["lifecycle"]["processRunCrate"])
        self.assertTrue(muon["unavailablePrerequisites"])
        self.assertTrue(all(item["value"] == "unknown" for item in muon["lifecycle"]["resourceMeasurements"]))
        published = catalog["experiments"][5]
        self.assertEqual(published["package"]["sha256"],
                         "28d2d6c6dba2ff2370b9536c4428f40dd23de4ea42a26c98f3e8225b4dd9a8c4")
        self.assertEqual(published["backlinks"], [{
            "title": "Milestone 005 — The unit-hypersphere anomaly (later comparison, not a replay)",
            "url": "https://tyharbin.com/articles/005-unit-hypersphere-anomaly/",
            "sourceCommit": revision,
        } for revision in ("bb92366a67d1fb433b979b65b9036ecc26f3795e", "15a95fdf22d5b19968e0490ae4f801b2f25d548e", "1e2951d77a82ea1d4b968f1b30830767f4bfc824", "f2cb961413d8ce5587f199f4cd1b75029eda2a15")])
        self.assertEqual(published["lifecycle"]["creativeWorkStatus"], "Draft")
        self.assertEqual(len(published["scientificInterpretation"]), 1)
        attempt = published["executionAttempts"][0]
        self.assertEqual(attempt["id"], "#attempt-87409154e60d")
        self.assertEqual(attempt["actionStatus"], "https://schema.org/CompletedActionStatus")
        self.assertIn("evidence/attempts/87409154e60d/pilot-result.json", attempt["result"])
        self.assertIn("no overall winner or cost claim", published["scientificInterpretation"][0]["summary"])
        self.assertEqual(published["protocol"]["record"], "experiment/protocol.md")
        family_ids = [item.get("isPartOf", {}).get("@id") for item in catalog["experiments"]]
        self.assertEqual(family_ids, [
            "https://experiments.tyharbin.com/#family-stdlib-linear-regression",
            "https://experiments.tyharbin.com/#family-stdlib-linear-regression",
            "https://experiments.tyharbin.com/#family-stdlib-linear-regression",
            "https://experiments.tyharbin.com/#family-stdlib-linear-regression",
            "https://experiments.tyharbin.com/#family-muon-adamw-comparison",
            "https://experiments.tyharbin.com/#family-muon-adamw-comparison",
        ])
        self.assertEqual(catalog["experiments"][0]["isPartOf"], {
            "@id": "https://experiments.tyharbin.com/#family-stdlib-linear-regression",
            "@type": "CreativeWork", "name": "Exact-rational linear regression",
        })
        final_root = ROOT / "examples/muon-unit-hypersphere-depth3-multiseed-v1-final-87409154"
        final_recipe = load_recipe(final_root / "experiment.json")
        parent_plan = next(item for item in final_recipe["members"]
                           if item["path"] == "evidence/attempts/87409154e60d/plan-package.zip")
        parent_attempt = next(item for item in final_recipe["members"]
                              if item["path"].endswith("/parent-attempt-package.zip"))
        self.assertEqual(sha256((final_root / parent_plan["source"]).read_bytes()),
                         "fec4f9d2270a40deebe580e376dfbf23ddb799059b4b67cadef211fa4d9c833a")
        self.assertEqual(sha256((final_root / parent_attempt["source"]).read_bytes()),
                         "0fb8db51740f3f48e2bbcf20b4cbb0cbbe6ac9dc2b931439ba71617c3fb94b89")
        with tempfile.TemporaryDirectory() as directory:
            proposal = compile_package(ROOT / "examples/muon-comparison-plan-v1/experiment.json",
                                       Path(directory) / "proposal.zip")
        self.assertEqual(proposal["packageSha256"],
                         "aa329756e5fe4debfc79176d8f807a1457d0345205859b6a091aad152b71be7d")
        self.assertNotEqual(proposal["packageSha256"], sha256((final_root / parent_plan["source"]).read_bytes()))

    def test_is_part_of_is_source_owned_publication_metadata_outside_package(self):
        recipe_path = SELF_CONTAINED / "experiment.json"
        recipe = load_recipe(recipe_path)
        self.assertNotIn("isPartOf", manifest_for(recipe))
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "package.zip"
            report = compile_package(recipe_path, output)
            self.assertEqual(report["packageSha256"],
                             "251a43f8719a17bb0898a5e5e51f4d8c22f9280b29febadd72d98ffbba20e544")
            self.assertEqual(report["packageSizeBytes"], 14010)
            with zipfile.ZipFile(output) as package:
                manifest = json.loads(package.read(MANIFEST))
                self.assertNotIn("isPartOf", manifest)

    def test_recipe_rejects_malformed_family_publication_metadata(self):
        valid = {"@id": "https://experiments.tyharbin.com/#family-example",
                 "@type": "CreativeWork", "name": "Example family"}
        invalid = [None, {}, {"@id": valid["@id"], "@type": "Dataset", "name": "Example"},
                   {**valid, "extra": "not allowed"}, {**valid, "name": "  "},
                   {**valid, "@id": "https://evil.test/#family-example"},
                   {**valid, "@id": "https://experiments.tyharbin.com/#family-Upper"},
                   {**valid, "@id": "https://experiments.tyharbin.com/#family-a--b"},
                   {**valid, "@id": "https://experiments.tyharbin.com/#family-a/b"},
                   {**valid, "@id": "https://experiments.tyharbin.com/#family-" + "a" * 40}]
        for family in invalid:
            with self.subTest(family=family), tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / "example"
                shutil.copytree(SELF_CONTAINED, target)
                recipe = json.loads((target / "experiment.json").read_text())
                recipe["isPartOf"] = family
                (target / "experiment.json").write_bytes(canonical(recipe))
                with self.assertRaises(PackageError):
                    load_recipe(target / "experiment.json")

    def test_catalog_rejects_conflicting_names_for_one_family_identifier(self):
        from experiment_compiler.catalog import describe_catalog
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shared_id = "https://experiments.tyharbin.com/#family-shared"
            descriptors = [
                {"id": "first", "isPartOf": {"@id": shared_id, "@type": "CreativeWork", "name": "First label"}},
                {"id": "second", "isPartOf": {"@id": shared_id, "@type": "CreativeWork", "name": "Conflicting label"}},
            ]
            for identifier in ("first", "second"):
                recipe = {"buildRecipeVersion": 1, "id": identifier, "title": identifier,
                          "profile": "compiled-experiment-v1",
                          "manifest": {"schemaVersion": 1, "packageType": "compiled-experiment",
                                       "status": "reproducible", "profile": "compiled-experiment-v1",
                                       "source": {"repository": "owner/repo", "commit": "a" * 40},
                                       "standards": {}, "evidence": {}},
                          "members": [{"source": "not-read.txt", "path": "not-read.txt",
                                       "sha256": "b" * 64, "size": 1}]}
                (root / identifier).mkdir()
                (root / identifier / "experiment.json").write_bytes(canonical(recipe))
            with patch("experiment_compiler.catalog.describe_recipe", side_effect=descriptors):
                with self.assertRaisesRegex(PackageError, "Conflicting names"):
                    describe_catalog(root)

    def test_related_article_backlink_is_pinned_in_the_authoritative_recipe(self):
        with tempfile.TemporaryDirectory() as directory:
            example = Path(directory) / "example"
            shutil.copytree(SELF_CONTAINED, example)
            recipe_path = example / "experiment.json"
            recipe = json.loads(recipe_path.read_text())
            backlink = {"title": "Accessible does not imply used",
                        "url": "https://tyharbin.com/articles/accessible-does-not-imply-used/",
                        "sourceCommit": "c" * 40}
            recipe["relatedArticles"] = [backlink]
            recipe_path.write_bytes(canonical(recipe))
            descriptor = describe_recipe(recipe_path)
            self.assertEqual(descriptor["backlinks"], [backlink])
            receipt = compile_package(recipe_path, Path(directory) / "article-linked.zip")
            self.assertEqual(receipt["packageSha256"], recipe["expectedPackage"]["sha256"])

            recipe["relatedArticles"][0]["url"] = "https://example.org/article"
            recipe_path.write_bytes(canonical(recipe))
            with self.assertRaisesRegex(PackageError, "canonical tyharbin.com article route"):
                load_recipe(recipe_path)

    def test_source_tampering_fails_before_output(self):
        (self.recipe_path.parent / "inputs/VALIDATION.md").write_text("tampered")
        with self.assertRaises(PackageError):
            self.build()
        self.assertFalse(self.output.exists())

    def test_missing_source_fails(self):
        (self.recipe_path.parent / "inputs/VALIDATION.md").unlink()
        with self.assertRaises(PackageError):
            self.build()

    @unittest.skipIf(os.name == "nt", "symlink fixture requires POSIX link privileges")
    def test_source_symlink_fails(self):
        path = self.recipe_path.parent / "inputs/VALIDATION.md"
        target = self.root / "outside"
        path.rename(target)
        path.symlink_to(target)
        with self.assertRaises(PackageError):
            self.build()

    @unittest.skipIf(os.name == "nt", "symlink fixture requires POSIX link privileges")
    def test_source_parent_symlink_fails(self):
        path = self.recipe_path.parent / "inputs"
        target = self.root / "outside-directory"
        path.rename(target)
        path.symlink_to(target, target_is_directory=True)
        with self.assertRaises(PackageError):
            self.build()

    def test_recipe_rejects_paths_and_duplicate_inventory(self):
        for value in ("../outside", "/absolute", "C:/absolute", "a\\b", "x\x00y", "a//b", "a/./b", "CON"):
            with self.subTest(value=value), self.assertRaises(PackageError):
                safe_path(value)
        for names in (["a", "A"], ["a", "a/b"], ["a", "a"]):
            with self.subTest(names=names), self.assertRaises(PackageError):
                unique_paths(names)

    def test_path_policy_checks_unicode_categories_and_windows_device_names(self):
        for character in ("\x7f", "\u0085", "\u200b", "\u202e", "\u2028", "\u2029", "\ud800"):
            with self.subTest(character=repr(character)), self.assertRaisesRegex(PackageError, "Unsafe"):
                safe_path(f"notes/a{character}z.txt")
        for prefix in ("com", "LPT"):
            for digit in "¹²³":
                with self.subTest(prefix=prefix, digit=digit), self.assertRaisesRegex(PackageError, "Nonportable"):
                    safe_path(f"notes/{prefix}{digit}.txt")

    def test_canonical_case_collisions_include_file_directory_prefixes(self):
        with self.assertRaisesRegex(PackageError, "canonical equivalents"):
            unique_paths(["Café.txt", "cafe\u0301.txt"])
        with self.assertRaisesRegex(PackageError, "File/directory path collision"):
            unique_paths(["Café", "cafe\u0301/notes.txt"])

    def test_verifier_checks_names_from_an_independently_written_archive(self):
        for names, error in (
            (["Notes.txt", "notes.txt"], "case-colliding path"),
            (["Café.txt", "Cafe\u0301.txt"], "canonical equivalents"),
            (["Café", "Cafe\u0301/notes.txt"], "File/directory path collision"),
            (["notes\\sample.txt"], "Unsafe or noncanonical relative path"),
            (["notes/sam\tple.txt"], "Unsafe or noncanonical relative path"),
        ):
            with self.subTest(names=names):
                members = [(name, b"synthetic text") for name in names]
                with self.assertRaisesRegex(PackageError, error):
                    verify_bytes(_fixture_archive(members))

    def test_assembly_rejects_ambiguous_paths_before_creating_its_source_tree(self):
        source = self.root / "retained"
        self.output.write_bytes(b"keep original")
        for names, error in (
            (["Café.txt", "cafe\u0301.txt"], "canonical equivalents"),
            (["Café", "cafe\u0301/notes.txt"], "File/directory path collision"),
            (["Experiment.json"], "case-colliding path"),
            ([MANIFEST.upper()], "case-colliding path"),
        ):
            with self.subTest(names=names), self.assertRaisesRegex(PackageError, error):
                files = dict.fromkeys(names, b"note")
                compile_source_closure(self.root, self.output, source, files, {}, "candidate.zip")
        self.assertFalse((self.root / "source").exists())
        self.assertFalse(source.exists())
        self.assertEqual(self.output.read_bytes(), b"keep original")

    def test_unicode_member_names_round_trip_byte_for_byte(self):
        paths = ("notes/Cafe\u0301.txt", "notes/実験.txt", "notes/a.txt", "notes/ａ.txt")
        recipe = self.recipe()
        recipe.pop("expectedPackage")
        for member, path in zip(recipe["members"], paths):
            member["path"] = path
        self.save(recipe)
        raw = self.build()
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertEqual(set(archive.namelist()), {MANIFEST, *(member["path"] for member in recipe["members"])})
            for member in recipe["members"]:
                self.assertEqual(archive.read(member["path"]), (self.recipe_path.parent / member["source"]).read_bytes())
        verify_bytes(raw, recipe=load_recipe(self.recipe_path))

    def test_recipe_rejects_unsupported_schema_and_extra_fields(self):
        for key, value in (("profile", "imaginary-v2"), ("buildRecipeVersion", True), ("arbitraryCommand", "run this")):
            recipe = self.recipe()
            recipe[key] = value
            self.save(recipe)
            with self.subTest(key=key), self.assertRaises(PackageError):
                load_recipe(self.recipe_path)
            shutil.copyfile(EXAMPLE / "experiment.json", self.recipe_path)

    def test_json_duplicate_keys_and_nonfinite_numbers_fail(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":{"b":1,"b":2}}', b'{"a":NaN}', b'{"a":Infinity}',
                    b'{"a":1e999}', b'{"a":-1e999}', b'bad json'):
            with self.subTest(raw=raw), self.assertRaises(PackageError):
                json_value(raw)
        self.assertEqual(json_value(b'{"a":[-1.25e2,1e20]}'), {"a": [-125.0, 1e20]})

    def test_embedded_json_has_the_same_validation_in_compile_and_verify(self):
        payload = self.root / "notes.json"
        recipe_path = self.root / "fixture.json"
        for data, error in (
            (b'{"items":[1,2,]}', "Invalid JSON"),
            (b'{"note":{"text":"first","text":"second"}}', "Duplicate JSON key"),
            (b'{"count":1e999}', "Non-finite JSON number"),
            (b'"notes"', "JSON members must have an object or array root"),
        ):
            with self.subTest(data=data), offline_operations():
                with self.assertRaisesRegex(PackageError, error):
                    verify_bytes(_fixture_archive([("notes.json", data)]))
                payload.write_bytes(data)
                recipe_path.write_text(_fixture_recipe("notes.json", data), encoding="utf-8")
                with self.assertRaisesRegex(PackageError, error):
                    compile_package(recipe_path, self.output)
                self.assertFalse(self.output.exists())

    def test_verifier_distinguishes_integer_types_size_and_hash_checks(self):
        members = [("notes.txt", b"synthetic text")]
        row, = _fixture_inventory(members)
        for table, error in (
            (["notes.txt"], "Malformed manifest member"),
            ([{**row, "size": True}], "Malformed manifest member"),
            ([{**row, "size": row["size"] + 1}], "Member size mismatch"),
            ([{**row, "sha256": "0" * 64}], "Member integrity mismatch"),
        ):
            with self.subTest(error=error):
                manifest = json.dumps({**SYNTHETIC_MANIFEST, "members": table}).encode()
                with self.assertRaisesRegex(PackageError, error):
                    verify_bytes(_fixture_archive(members, manifest))
        with self.assertRaisesRegex(PackageError, "Missing manifest member inventory"):
            verify_bytes(_fixture_archive(members, b"[]"))

    def test_cli_refusals_leave_outputs_receipts_and_other_files_unchanged(self):
        keep = b"existing bytes"
        output_dir = self.root / "outputs"
        output_dir.mkdir()
        target = output_dir / "retained.zip"
        target.write_bytes(keep)
        receipt = output_dir / "retained.json"
        receipt.write_bytes(keep)
        outside = self.root / "unrelated.txt"
        outside.write_bytes(b"unrelated file")
        invalid = self.root / "placeholder.zip"
        invalid.write_bytes(_fixture_archive([("notes.txt", GIT_LFS_POINTER)]))
        recipe = self.recipe()
        recipe["members"][0]["size"] = True
        self.save(recipe)
        for command, error in (
            (["compile", str(self.recipe_path), "--output", str(target)], "Recipe member must pin"),
            (["verify", str(invalid)], "Git LFS pointer is not the referenced payload"),
        ):
            with self.subTest(command=command[0]):
                args = [sys.executable, "-m", "experiment_compiler", *command, "--receipt", str(receipt)]
                result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn(error, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(set(output_dir.iterdir()), {target, receipt})
        self.assertEqual(target.read_bytes(), keep)
        self.assertEqual(receipt.read_bytes(), keep)
        self.assertEqual(outside.read_bytes(), b"unrelated file")

    def test_bad_expected_digest_fails_without_writing(self):
        recipe = self.recipe()
        recipe["expectedPackage"]["sha256"] = "0" * 64
        self.save(recipe)
        with self.assertRaises(PackageError):
            self.build()
        self.assertFalse(self.output.exists())

    def test_output_is_never_silently_replaced(self):
        self.output.write_bytes(b"keep me")
        with self.assertRaises(PackageError):
            self.build()
        self.assertEqual(self.output.read_bytes(), b"keep me")

    def test_verifier_distinguishes_external_digest_from_self_consistency(self):
        raw = self.build()
        pinned_recipe = load_recipe(self.recipe_path)
        unpinned_recipe = {key: value for key, value in pinned_recipe.items() if key != "expectedPackage"}
        for options, basis, matched_recipe, matched_package in (
            ({}, "internal-consistency", False, False),
            ({"recipe": unpinned_recipe}, "reviewed-recipe", True, False),
            ({"expected_sha256": EXPECTED}, "complete-package-sha256", False, True),
            ({"recipe": pinned_recipe}, "complete-package-sha256", True, True),
            ({"recipe": unpinned_recipe, "expected_sha256": EXPECTED}, "complete-package-sha256", True, True),
            ({"recipe": pinned_recipe, "expected_sha256": EXPECTED}, "complete-package-sha256", True, True),
        ):
            with self.subTest(basis=basis, recipe=matched_recipe, keys=list(options)):
                result = verify_bytes(raw, **options)
                self.assertEqual(result["verificationBasis"], basis)
                self.assertIs(result["matchedReviewedRecipe"], matched_recipe)
                self.assertIs(result["matchedExpectedPackage"], matched_package)
        with self.assertRaisesRegex(PackageError, "SHA-256 mismatch"):
            verify_bytes(raw, expected_sha256="0" * 64)
        with self.assertRaisesRegex(PackageError, "SHA-256 mismatch"):
            verify_bytes(raw, recipe=pinned_recipe, expected_sha256="0" * 64)
        wrong_pin = {**pinned_recipe, "expectedPackage": {"sha256": "0" * 64, "size": len(raw)}}
        with self.assertRaisesRegex(PackageError, "recipe compatibility target"):
            verify_bytes(raw, recipe=wrong_pin, expected_sha256=EXPECTED)

    def test_recipe_inventory_match_allows_different_zip_encoding(self):
        raw = self.build()
        recipe = load_recipe(self.recipe_path)
        recipe.pop("expectedPackage")
        repackaged = io.BytesIO(raw)
        with zipfile.ZipFile(repackaged, "a") as archive:
            archive.comment = b"Equivalent inventory with a different ZIP encoding."
        result = verify_bytes(repackaged.getvalue(), recipe=recipe)
        self.assertEqual(result["verificationBasis"], "reviewed-recipe")
        self.assertFalse(result["matchedExpectedPackage"])
        self.assertNotEqual(result["packageSha256"], EXPECTED)
        with self.assertRaisesRegex(PackageError, "SHA-256 mismatch"):
            verify_bytes(repackaged.getvalue(), recipe=recipe, expected_sha256=EXPECTED)

    def test_verifier_rejects_changed_member(self):
        raw = self.mutate_zip(lambda pairs: [(i, b"changed" if i.filename.endswith("VALIDATION.md") else b) for i, b in pairs])
        with self.assertRaises(PackageError):
            verify_bytes(raw)

    def test_verifier_rejects_missing_member(self):
        raw = self.mutate_zip(lambda pairs: pairs[:-1])
        with self.assertRaises(PackageError):
            verify_bytes(raw)

    def test_verifier_rejects_unlisted_member(self):
        raw = self.mutate_zip(lambda pairs: pairs + [(zipfile.ZipInfo("unlisted.txt"), b"extra")])
        with self.assertRaises(PackageError):
            verify_bytes(raw)

    def test_verifier_rejects_duplicate_zip_member(self):
        raw = self.mutate_zip(lambda pairs: pairs + [pairs[-1]])
        with self.assertRaises(PackageError):
            verify_bytes(raw)

    def test_verifier_rejects_traversal_and_symlink(self):
        for name, mode in (("../outside", stat.S_IFREG), ("link", stat.S_IFLNK)):
            self.output.unlink(missing_ok=True)
            info = zipfile.ZipInfo(name)
            info.external_attr = (mode | 0o644) << 16
            raw = self.mutate_zip(lambda pairs, member=info: pairs + [(member, b"target")])
            with self.subTest(name=name), self.assertRaises(PackageError):
                verify_bytes(raw)

    def test_verifier_rejects_empty_manifest_inventory(self):
        def change(pairs):
            result = []
            for info, content in pairs:
                if info.filename == MANIFEST:
                    manifest = json.loads(content)
                    manifest["members"] = []
                    content = canonical(manifest)
                result.append((info, content))
            return result
        with self.assertRaises(PackageError):
            verify_bytes(self.mutate_zip(change))

    def test_verifier_checks_recipe_header_not_just_inventory(self):
        raw = self.build()
        recipe = load_recipe(self.recipe_path)
        recipe.pop("expectedPackage")
        recipe["manifest"]["source"]["commit"] = "b" * 40
        with self.assertRaises(PackageError):
            verify_bytes(raw, recipe=recipe, expected_sha256=EXPECTED)

    def test_large_artifact_exceeding_former_limits_compiles_and_verifies(self):
        fixture = self.root / "large-artifact"
        shutil.copytree(SELF_CONTAINED, fixture)
        recipe_path = fixture / "experiment.json"
        recipe = load_recipe(recipe_path)
        recipe.pop("expectedPackage", None)
        member = next(item for item in recipe["members"] if item["path"] == "experiment/data.csv")
        payload = fixture / member["source"]
        former_total_limit = 64 * 1024 * 1024
        with payload.open("wb") as stream:
            stream.seek(former_total_limit)
            stream.write(b"\0")
        member["size"] = payload.stat().st_size
        digest = hashlib.sha256()
        with payload.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        member["sha256"] = digest.hexdigest()
        recipe_path.write_bytes(canonical(recipe))

        package = self.root / "large-artifact.zip"
        built = compile_package(recipe_path, package)
        reviewed_recipe = load_recipe(recipe_path)
        verified = verify_package(package, recipe=reviewed_recipe)
        self.assertEqual(verified["packageSha256"], built["packageSha256"])
        self.assertGreater(member["size"], former_total_limit)
        with zipfile.ZipFile(package) as archive:
            self.assertEqual(archive.getinfo("experiment/data.csv").file_size, member["size"])
            total_bytes = sum(info.file_size for info in archive.infolist())
            self.assertEqual(verify_package(package, recipe=reviewed_recipe,
                                           policy=PackageReadPolicy(max_total_bytes=total_bytes)), verified)

    def test_archive_policy_accepts_exact_inclusive_limits_and_rejects_smaller_limits(self):
        raw = self.build()
        with zipfile.ZipFile(self.output) as archive:
            infos = archive.infolist()
        limits = {
            "max_member_bytes": max(info.file_size for info in infos),
            "max_total_bytes": sum(info.file_size for info in infos),
            "max_members": len(infos),
            "max_compression_ratio": max(-(-info.file_size // info.compress_size) for info in infos),
        }
        baseline = verify_bytes(raw)
        self.assertEqual(verify_package(self.output, policy=PackageReadPolicy(**limits)), baseline)
        for budget, limit in limits.items():
            policy = PackageReadPolicy(**{budget: limit - 1})
            with self.subTest(budget=budget), patch.object(zipfile.ZipFile, "open") as opener:
                with self.assertRaises(ResourcePolicyError) as refusal:
                    verify_bytes(raw, policy=policy)
                self.assertEqual(refusal.exception.budget, budget)
                self.assertEqual(refusal.exception.limit, limit - 1)
                opener.assert_not_called()

    def test_archive_policy_counts_manifest_and_refuses_before_opening_it(self):
        raw = self.build()
        with zipfile.ZipFile(self.output) as archive:
            manifest_size = archive.getinfo(MANIFEST).file_size
            pairs = [(info, archive.read(info)) for info in archive.infolist()]
        manifest_first = io.BytesIO()
        with zipfile.ZipFile(manifest_first, "w") as archive:
            for info, content in sorted(pairs, key=lambda pair: pair[0].filename != MANIFEST):
                archive.writestr(info, content)
        with patch.object(zipfile.ZipFile, "open") as opener, self.assertRaises(ResourcePolicyError) as refusal:
            verify_bytes(manifest_first.getvalue(), policy=PackageReadPolicy(max_member_bytes=manifest_size - 1))
        self.assertEqual(refusal.exception.member, MANIFEST)
        opener.assert_not_called()
        self.assertEqual(verify_bytes(raw)["packageSha256"], EXPECTED)

    def test_archive_policy_checks_observed_bytes_before_retaining_them(self):
        info = zipfile.ZipInfo("metadata.json")
        archive_bytes = io.BytesIO()
        with zipfile.ZipFile(archive_bytes, "w") as archive:
            archive.writestr(info, b"{}")
        with zipfile.ZipFile(archive_bytes) as archive:
            info = archive.getinfo("metadata.json")
            for budget in ("max_member_bytes", "max_total_bytes", "max_compression_ratio"):
                limit = 1 if budget == "max_compression_ratio" else 2
                reader = ArchiveMemberReader(archive, PackageReadPolicy(**{budget: limit}))
                with self.subTest(budget=budget), patch.object(archive, "open", return_value=io.BytesIO(b"{}\n")):
                    with self.assertRaises(ResourcePolicyError) as refusal:
                        reader.read(info, capture=True)
                    self.assertEqual(refusal.exception.budget, budget)
                    self.assertEqual(refusal.exception.member, info.filename)

    def test_archive_policy_hashes_complete_members_with_optional_capture(self):
        payload = b"a" * (1024 * 1024) + b"last bytes"
        archive_bytes = io.BytesIO()
        with zipfile.ZipFile(archive_bytes, "w") as archive:
            archive.writestr("payload.txt", payload)
        with zipfile.ZipFile(archive_bytes) as archive:
            info = archive.getinfo("payload.txt")
            digest = hashlib.sha256(payload).hexdigest()
            for capture, expected in ((False, b""), (True, payload)):
                with self.subTest(capture=capture):
                    reader = ArchiveMemberReader(archive, PackageReadPolicy(max_total_bytes=len(payload)))
                    self.assertEqual(reader.read(info, capture=capture), (digest, len(payload), expected))
                    self.assertEqual(reader.total_bytes, len(payload))

    def test_verifier_opens_lifecycle_and_generic_json_members_once(self):
        recipe = ROOT / "examples/linear-regression-plan-v1/experiment.json"
        compile_package(recipe, self.output)
        with zipfile.ZipFile(self.output) as archive:
            infos = archive.infolist()
        opened = Counter()
        original_open = zipfile.ZipFile.open

        def record_open(archive, info):
            opened[info.filename] += 1
            return original_open(archive, info)

        with patch.object(zipfile.ZipFile, "open", record_open):
            policy = PackageReadPolicy(max_total_bytes=sum(info.file_size for info in infos))
            report = verify_package(self.output, recipe=load_recipe(recipe), policy=policy)
        self.assertIn("lifecycle", report)
        self.assertEqual(opened, Counter(info.filename for info in infos))

    def test_verifier_rejects_malformed_zip(self):
        with self.assertRaises(PackageError):
            verify_bytes(b"not a zip")

    def test_cli_build_verify_and_clean_error(self):
        command = [sys.executable, "-m", "experiment_compiler"]
        result = subprocess.run(command + ["compile", str(self.recipe_path), "--output", str(self.output)],
                                cwd=ROOT, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout)["packageSha256"], EXPECTED)
        receipt = self.root / "verify-receipt.json"
        result = subprocess.run(command + ["verify", str(self.output), "--recipe", str(self.recipe_path),
                                            "--receipt", str(receipt)],
                                cwd=ROOT, check=True, capture_output=True, text=True)
        verified = json.loads(result.stdout)
        self.assertEqual(verified, json.loads(receipt.read_bytes()))
        self.assertEqual(verified["status"], "integrity-verified")
        self.assertEqual(verified["verificationBasis"], "complete-package-sha256")
        result = subprocess.run(command + ["verify", str(self.output), "--expected-sha256", "bad"],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        result = subprocess.run(command + ["verify", str(self.output), "--max-members", "1"],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("Local resource policy refused package", result.stderr)

    def test_runner_cli_refuses_budget_without_starting_an_attempt(self):
        package = self.build()
        output = self.root / "rejected.zip"
        command = [sys.executable, "-m", "experiment_compiler.runner_cli", "run", str(self.output),
                   "--output", str(output), "--expected-sha256", sha256(package),
                   "--allow-workflow-execution", "--max-members", "1"]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Local resource policy refused package", result.stderr)
        self.assertFalse(output.with_suffix(".attempt").exists())


if __name__ == "__main__":
    unittest.main()
