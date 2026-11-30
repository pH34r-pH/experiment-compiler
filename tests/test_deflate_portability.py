"""Package identity across DEFLATE implementations (F-EC-1).

``zipfile`` compresses with whatever zlib the interpreter is built on.  zlib and zlib-ng emit different bytes for the same
input, so a ZIP-byte pin ("compatibility target") can fail on a toolchain that is not wrong, while the digest of the manifest
member cannot change.  This cell binds ``zipfile`` to zlib-ng when it is installed (``pip install zlib-ng``) and skips otherwise,
so the ordinary suite is unaffected; the CI cell installs it.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from experiment_compiler import core
from experiment_compiler.core import PackageError

try:
    import zlib_ng.zlib_ng as zlib_ng
except ImportError:  # pragma: no cover - depends on the environment
    zlib_ng = None

ROOT = Path(__file__).resolve().parents[1]
UNPINNED = "linear-regression-plan-v1"


class _BoundToZlibNg:
    """Make zipfile compress with zlib-ng for the duration of a ``with`` block."""

    def __enter__(self):
        self.saved = zipfile.zlib
        zipfile.zlib = zlib_ng
        return self

    def __exit__(self, *exc) -> None:
        zipfile.zlib = self.saved


@unittest.skipIf(zlib_ng is None, "zlib-ng is not installed")
class DeflatePortabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="ec-deflate-")
        self.addCleanup(self._temp.cleanup)
        self.dir = Path(self._temp.name)

    def stage(self, example: str, **expected) -> Path:
        destination = self.dir / f"{example}-{len(list(self.dir.iterdir()))}"
        shutil.copytree(ROOT / "examples" / example, destination)
        path = destination / "experiment.json"
        if expected:
            recipe = json.loads(path.read_text(encoding="utf-8"))
            recipe["expectedPackage"] = expected
            path.write_text(json.dumps(recipe, indent=2), encoding="utf-8")
        return path

    def compile_both(self, example: str) -> tuple[dict, dict, bytes, bytes]:
        recipe = self.stage(example)
        base = core.compile_package(recipe, self.dir / f"{example}-zlib.zip")
        with _BoundToZlibNg():
            ng = core.compile_package(recipe, self.dir / f"{example}-zlibng.zip")
        return base, ng, (self.dir / f"{example}-zlib.zip").read_bytes(), (self.dir / f"{example}-zlibng.zip").read_bytes()

    def test_the_implementations_really_do_encode_differently_for_some_package(self) -> None:
        """Otherwise this whole cell proves nothing: some example must produce different ZIP bytes under zlib-ng."""
        differing = []
        for path in sorted((ROOT / "examples").glob("*/experiment.json")):
            recipe = json.loads(path.read_text(encoding="utf-8"))
            if "expectedPackage" in recipe or sum(m["size"] for m in recipe["members"]) > 8 * 1024 * 1024:
                continue
            try:
                base, ng, a, b = self.compile_both(path.parent.name)
            except PackageError:
                continue
            self.assertEqual(base["manifestSha256"], ng["manifestSha256"], path.parent.name)
            if a != b:
                differing.append(path.parent.name)
        self.assertTrue(differing, "no example showed a DEFLATE difference: the zlib-ng binding may not be effective")

    def test_the_manifest_digest_is_invariant_and_a_manifest_pin_survives_zlib_ng(self) -> None:
        base, ng, _, _ = self.compile_both(UNPINNED)
        digest = base["manifestSha256"]
        self.assertEqual(ng["manifestSha256"], digest)
        pinned = self.stage(UNPINNED, manifestSha256=digest)
        for label, binding in (("zlib", None), ("zlib-ng", _BoundToZlibNg)):
            output = self.dir / f"pinned-{label}.zip"
            if binding is None:
                report = core.compile_package(pinned, output)
            else:
                with binding():
                    report = core.compile_package(pinned, output)
            self.assertEqual((report["manifestSha256"], report["verificationBasis"]), (digest, "manifest-sha256"), label)

    def test_a_complete_package_pin_fails_under_zlib_ng_and_explains_why(self) -> None:
        base, ng, a, b = self.compile_both(UNPINNED)
        if a == b:
            self.skipTest("this package encodes identically under zlib-ng")
        digest = base["manifestSha256"]
        pinned = self.stage(UNPINNED, sha256=core.sha256(a), size=len(a), manifestSha256=digest)
        core.compile_package(pinned, self.dir / "ok.zip")  # the pin holds under the toolchain that produced it
        with _BoundToZlibNg(), self.assertRaises(PackageError) as caught:
            core.compile_package(pinned, self.dir / "ng.zip")
        message = str(caught.exception)
        self.assertIn("content identity is intact", message)
        self.assertIn("DEFLATE", message)
        self.assertFalse((self.dir / "ng.zip").exists())

    def test_a_package_built_by_zlib_ng_verifies_under_zlib_by_manifest_and_not_by_zip_hash(self) -> None:
        base, ng, a, b = self.compile_both(UNPINNED)
        digest = base["manifestSha256"]
        report = core.verify_bytes(b, expected_manifest_sha256=digest)
        self.assertEqual((report["manifestSha256"], report["verificationBasis"]), (digest, "manifest-sha256"))
        if a != b:
            with self.assertRaisesRegex(PackageError, "Package SHA-256 mismatch"):
                core.verify_bytes(b, expected_sha256=core.sha256(a))


if __name__ == "__main__":
    unittest.main()
