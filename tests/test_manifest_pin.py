"""A toolchain-independent content pin: ``manifestSha256``.

F-EC-1: a whole-ZIP SHA-256 depends on the DEFLATE implementation (zlib vs zlib-ng produce different bytes for the same
members), while the digest of the manifest member does not.  ``expectedPackage`` may now pin the complete ZIP, the manifest,
or both; ``verify`` takes ``expected_manifest_sha256`` / ``--expected-manifest-sha256``.  The complete-package pin stays the
only check that covers bytes outside the members (a ZIP comment, prepended data), and a test says so.
"""
from __future__ import annotations

import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from experiment_compiler import core
from experiment_compiler.catalog import describe_recipe
from experiment_compiler.core import PackageError

ROOT = Path(__file__).resolve().parents[1]
DIGEST_A, DIGEST_B = "a" * 64, "b" * 64


def examples_with(profile: str, *, pinned: bool) -> list[str]:
    found = []
    for path in sorted((ROOT / "examples").glob("*/experiment.json")):
        recipe = json.loads(path.read_text(encoding="utf-8"))
        if recipe.get("profile") == profile and ("expectedPackage" in recipe) == pinned:
            found.append(path.parent.name)
    return found


class StagedTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="ec-pin-")
        self.addCleanup(self._temp.cleanup)
        self.dir = Path(self._temp.name)

    def stage(self, example: str, **expected) -> Path:
        destination = self.dir / f"{example}-{random.getrandbits(24):x}"
        shutil.copytree(ROOT / "examples" / example, destination)
        path = destination / "experiment.json"
        if expected:
            recipe = json.loads(path.read_text(encoding="utf-8"))
            recipe["expectedPackage"] = expected
            path.write_text(json.dumps(recipe, indent=2), encoding="utf-8")
        return path


def reencode(package: Path, *, stored: bool = False, shuffle: bool = False, comment: bytes = b"", prefix: bytes = b"") -> bytes:
    with zipfile.ZipFile(package) as source:
        entries = [(i.filename, source.read(i.filename)) for i in source.infolist()]
    if shuffle:
        random.Random(3).shuffle(entries)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for name, data in entries:
            info = zipfile.ZipInfo(name, (2026, 11, 29, 12, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            target.writestr(info, data, compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
        target.comment = comment
    return prefix + out.getvalue()


class ExpectedPackageShapeTests(unittest.TestCase):
    def test_accepted_shapes(self) -> None:
        for expected in ({"sha256": DIGEST_A, "size": 5}, {"manifestSha256": DIGEST_A}, {"sha256": DIGEST_A, "size": 5, "manifestSha256": DIGEST_B}, None):
            core._validate_expected_package(expected)

    def test_refused_shapes(self) -> None:
        bad = [
            {}, {"sha256": DIGEST_A}, {"size": 5}, {"manifestSha256": DIGEST_A, "size": 5}, {"sha256": DIGEST_A, "size": 5, "extra": 1},
            {"sha256": DIGEST_A, "size": 0}, {"sha256": DIGEST_A, "size": -1}, {"sha256": DIGEST_A, "size": True}, {"sha256": DIGEST_A, "size": "5"},
            {"sha256": "A" * 64, "size": 5}, {"sha256": "a" * 63, "size": 5}, {"manifestSha256": "short"}, {"manifestSha256": DIGEST_A.upper()},
            {"manifestSha256": 5}, {"sha256": DIGEST_A, "size": 5, "manifestSha256": "x"}, [], "text", 5,
        ]
        for expected in bad:
            with self.subTest(expected=expected), self.assertRaisesRegex(PackageError, "Invalid expected package identity"):
                core._validate_expected_package(expected)

    def test_load_recipe_applies_the_same_rule(self) -> None:
        unpinned = examples_with("compiled-experiment-v1", pinned=False) or examples_with("poc-v1", pinned=False)
        self.assertTrue(unpinned or examples_with("compiled-experiment-v1", pinned=True))
        with tempfile.TemporaryDirectory() as temp:
            example = (examples_with("compiled-experiment-lifecycle-v1", pinned=False) or unpinned)[0]
            destination = Path(temp) / example
            shutil.copytree(ROOT / "examples" / example, destination)
            path = destination / "experiment.json"
            recipe = json.loads(path.read_text(encoding="utf-8"))
            recipe["expectedPackage"] = {"manifestSha256": DIGEST_A}
            path.write_text(json.dumps(recipe), encoding="utf-8")
            self.assertEqual(core.load_recipe(path)["expectedPackage"], {"manifestSha256": DIGEST_A})
            recipe["expectedPackage"] = {"manifestSha256": "nope"}
            path.write_text(json.dumps(recipe), encoding="utf-8")
            with self.assertRaises(PackageError):
                core.load_recipe(path)


class VerifyWithManifestPinTests(StagedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.recipe_path = self.stage("linear-regression-plan-v1")
        self.recipe = core.load_recipe(self.recipe_path)
        self.package = self.dir / "package.zip"
        self.report = core.compile_package(self.recipe_path, self.package)
        self.manifest = self.report["manifestSha256"]

    def test_a_matching_manifest_pin_is_a_stronger_basis_than_the_recipe_alone(self) -> None:
        self.assertEqual(core.verify_package(self.package)["verificationBasis"], "internal-consistency")
        self.assertEqual(core.verify_package(self.package, recipe=self.recipe)["verificationBasis"], "reviewed-recipe")
        pinned = core.verify_package(self.package, expected_manifest_sha256=self.manifest)
        self.assertEqual((pinned["verificationBasis"], pinned["manifestSha256"]), ("manifest-sha256", self.manifest))
        both = core.verify_package(self.package, recipe=self.recipe, expected_manifest_sha256=self.manifest)
        self.assertEqual((both["verificationBasis"], both["matchedReviewedRecipe"]), ("manifest-sha256", True))
        self.assertFalse(both["matchedExpectedPackage"], "a manifest pin is not a complete-package pin")

    def test_a_wrong_or_malformed_manifest_pin_is_refused(self) -> None:
        with self.assertRaisesRegex(PackageError, "manifest SHA-256 mismatch"):
            core.verify_package(self.package, expected_manifest_sha256=DIGEST_A)
        for bad in ("", "short", self.manifest.upper(), "z" * 64):
            with self.subTest(pin=bad), self.assertRaisesRegex(PackageError, "Invalid manifest SHA-256 pin"):
                core.verify_package(self.package, expected_manifest_sha256=bad)

    def test_the_complete_package_pin_outranks_the_manifest_pin(self) -> None:
        data = self.package.read_bytes()
        report = core.verify_bytes(data, expected_sha256=core.sha256(data), expected_manifest_sha256=self.manifest)
        self.assertEqual((report["verificationBasis"], report["matchedExpectedPackage"]), ("complete-package-sha256", True))
        with self.assertRaisesRegex(PackageError, "Package SHA-256 mismatch"):
            core.verify_bytes(data, expected_sha256=DIGEST_A, expected_manifest_sha256=self.manifest)

    def test_a_recipe_manifest_pin_and_an_argument_pin_must_agree(self) -> None:
        recipe = {**self.recipe, "expectedPackage": {"manifestSha256": self.manifest}}
        self.assertEqual(core.verify_package(self.package, recipe=recipe)["verificationBasis"], "manifest-sha256")
        self.assertEqual(core.verify_package(self.package, recipe=recipe, expected_manifest_sha256=self.manifest)["verificationBasis"], "manifest-sha256")
        with self.assertRaisesRegex(PackageError, "Conflicting manifest SHA-256 pins"):
            core.verify_package(self.package, recipe=recipe, expected_manifest_sha256=DIGEST_A)
        wrong = {**self.recipe, "expectedPackage": {"manifestSha256": DIGEST_A}}
        with self.assertRaisesRegex(PackageError, "manifest SHA-256 mismatch"):
            core.verify_package(self.package, recipe=wrong)

    def test_a_reencoded_package_verifies_under_the_manifest_pin_and_keeps_its_manifest_digest(self) -> None:
        for label, kwargs in (("stored", dict(stored=True)), ("shuffled", dict(shuffle=True)), ("both", dict(stored=True, shuffle=True))):
            data = reencode(self.package, **kwargs)
            self.assertNotEqual(data, self.package.read_bytes(), label)
            report = core.verify_bytes(data, recipe=self.recipe, expected_manifest_sha256=self.manifest)
            self.assertEqual((report["manifestSha256"], report["verificationBasis"]), (self.manifest, "manifest-sha256"), label)
            with self.assertRaisesRegex(PackageError, "Package SHA-256 mismatch"):
                core.verify_bytes(data, expected_sha256=core.sha256(self.package.read_bytes()))  # the ZIP pin cannot survive re-encoding

    def test_a_manifest_pin_does_not_cover_bytes_outside_the_members(self) -> None:
        """Documented limit: only the complete-package pin sees a ZIP comment or prepended data."""
        for label, kwargs in (("comment", dict(comment=b"hidden payload")), ("prefix", dict(prefix=b"MZ stub"))):
            data = reencode(self.package, **kwargs)
            self.assertEqual(core.verify_bytes(data, expected_manifest_sha256=self.manifest)["verificationBasis"], "manifest-sha256", label)
            with self.assertRaises(PackageError, msg=label):
                core.verify_bytes(data, expected_sha256=core.sha256(self.package.read_bytes()))

    def test_a_package_with_a_changed_member_has_another_manifest_digest(self) -> None:
        with zipfile.ZipFile(self.package) as source:
            entries = {i.filename: source.read(i.filename) for i in source.infolist()}
        manifest = json.loads(entries[core.MANIFEST])
        manifest["source"] = {**manifest["source"], "commit": "f" * 40}
        entries[core.MANIFEST] = core.canonical(manifest)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as target:
            for name, data in entries.items():
                info = zipfile.ZipInfo(name, core.EPOCH)
                info.external_attr = 0o100644 << 16
                target.writestr(info, data)
        with self.assertRaisesRegex(PackageError, "manifest SHA-256 mismatch"):
            core.verify_bytes(out.getvalue(), expected_manifest_sha256=self.manifest)


class CompileWithManifestPinTests(StagedTestCase):
    def test_a_manifest_only_pin_compiles_and_a_wrong_one_does_not(self) -> None:
        example = "linear-regression-plan-v1"
        digest = core.compile_package(self.stage(example), self.dir / "plain.zip")["manifestSha256"]
        report = core.compile_package(self.stage(example, manifestSha256=digest), self.dir / "pinned.zip")
        self.assertEqual((report["manifestSha256"], report["verificationBasis"]), (digest, "manifest-sha256"))
        with self.assertRaisesRegex(PackageError, "manifest SHA-256 mismatch"):
            core.compile_package(self.stage(example, manifestSha256=DIGEST_A), self.dir / "wrong.zip")
        self.assertFalse((self.dir / "wrong.zip").exists())

    def test_a_complete_pin_mismatch_says_whether_the_content_identity_survived(self) -> None:
        example = "linear-regression-plan-v1"
        plain = self.stage(example)
        built = core.compile_package(plain, self.dir / "plain.zip")
        digest = built["manifestSha256"]
        data = (self.dir / "plain.zip").read_bytes()
        complete = {"sha256": core.sha256(data), "size": len(data)}
        stored = reencode(self.dir / "plain.zip", stored=True)  # the same content, encoded as another DEFLATE implementation might
        for pin, expectation in (({**complete, "manifestSha256": digest}, "content identity is intact"),
                                 ({**complete, "manifestSha256": DIGEST_A}, "the content changed"),
                                 (complete, f"this build's manifestSha256 is {digest}")):
            recipe_path = self.stage(example, **pin)
            with mock.patch.object(core, "_legacy_compatibility_bytes", lambda recipe, root, stored=stored: stored):
                with self.assertRaises(PackageError) as caught:
                    core.compile_package(recipe_path, self.dir / "out.zip")
            self.assertIn("Built ZIP differs from pinned compatibility target", str(caught.exception))
            self.assertIn(expectation, str(caught.exception))
            self.assertFalse((self.dir / "out.zip").exists())

    def test_the_catalog_projection_still_needs_the_complete_pin(self) -> None:
        pinned = examples_with("compiled-experiment-v1", pinned=True)
        if not pinned:
            self.skipTest("no pinned compiled-experiment-v1 example")
        path = self.stage(pinned[0], manifestSha256=DIGEST_A)
        with self.assertRaisesRegex(PackageError, "must pin expectedPackage"):
            describe_recipe(path)


class CommandLineTests(StagedTestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
        return subprocess.run([sys.executable, "-m", "experiment_compiler", *args], capture_output=True, text=True, env=env, cwd=self.dir)

    def test_verify_accepts_the_manifest_pin_flag(self) -> None:
        recipe_path = self.stage("linear-regression-plan-v1")
        package = self.dir / "package.zip"
        digest = core.compile_package(recipe_path, package)["manifestSha256"]
        ok = self.run_cli("verify", str(package), "--expected-manifest-sha256", digest)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout)["verificationBasis"], "manifest-sha256")
        bad = self.run_cli("verify", str(package), "--expected-manifest-sha256", DIGEST_A)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("manifest SHA-256 mismatch", bad.stderr + bad.stdout)


if __name__ == "__main__":
    unittest.main()
