"""A pin checks an encoding. It must never select the encoding."""
from __future__ import annotations

import hashlib
import random
import tempfile
import tracemalloc
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from experiment_compiler.assembly import compile_source_closure
from experiment_compiler.core import (
    MANIFEST, PackageError, canonical, compile_package, load_recipe, sha256_file, verify_package,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
MIB = 1024 * 1024


class EncodingRoundTripTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def export(self, total, *, entropy=False):
        fixture = EXAMPLES / "linear-regression-plan-v1"
        recipe = load_recipe(fixture / "experiment.json")
        files = {row["path"]: (fixture / row["source"]).read_bytes() for row in recipe["members"]}
        padding = total - sum(map(len, files.values()))
        files["z-payload.bin"] = random.Random(47).randbytes(padding) if entropy else bytes(padding)
        stage, package, source = self.root / "stage", self.root / "built.zip", self.root / "source"
        stage.mkdir()
        built = compile_source_closure(stage, package, source, files, recipe, "stage.zip")
        path = source / "experiment.json"
        reviewed = load_recipe(path)
        self.assertEqual(sum(row["size"] for row in reviewed["members"]), total)
        self.assertEqual(verify_package(package, recipe=reviewed)["packageSha256"], built["packageSha256"])
        return path, reviewed, built

    def test_assembly_creates_missing_destination_parent_directories(self):
        fixture = EXAMPLES / "linear-regression-plan-v1"
        recipe = load_recipe(fixture / "experiment.json")
        files = {row["path"]: (fixture / row["source"]).read_bytes() for row in recipe["members"]}
        stage = self.root / "stage"
        stage.mkdir()
        parent = self.root / "missing-parent" / "final"
        output, source = parent / "result.zip", parent / "result.source"
        built = compile_source_closure(stage, output, source, files, recipe, "stage.zip")
        reviewed = load_recipe(source / "experiment.json")
        self.assertEqual(verify_package(output, recipe=reviewed)["packageSha256"], built["packageSha256"])

    def check_roundtrip(self, total):
        path, recipe, built = self.export(total)
        complete = recipe["expectedPackage"]
        portable = {"manifestSha256": built["manifestSha256"]}
        for pin in (complete, portable, {**complete, **portable}):
            with self.subTest(total=total, fields=sorted(pin)):
                path.write_bytes(canonical({**recipe, "expectedPackage": pin}))
                output = self.root / "rebuilt.zip"
                report = compile_package(path, output)
                self.assertEqual((sha256_file(output), report["packageSizeBytes"]),
                                 (complete["sha256"], complete["size"]))
                self.assertEqual(report["manifestSha256"], portable["manifestSha256"])
                self.assertEqual(report["matchedExpectedPackage"], "sha256" in pin)
                with zipfile.ZipFile(output) as archive:
                    self.assertEqual(archive.namelist(), sorted(archive.namelist()))
                    self.assertLess(archive.namelist().index(MANIFEST), archive.namelist().index("z-payload.bin"))

    def test_just_below_the_old_writer_threshold(self):
        self.check_roundtrip(64 * MIB - 1)

    def test_at_the_old_writer_threshold(self):
        self.check_roundtrip(64 * MIB)

    def test_just_above_the_old_writer_threshold(self):
        self.check_roundtrip(64 * MIB + 1)

    def test_pinned_high_entropy_payload_and_existing_output_use_bounded_working_memory(self):
        # The exporter accepts caller-owned bytes. Measure the path-to-path compiler
        # after releasing them. The second build also compares a large existing file.
        total = 24 * MIB
        path, recipe, built = self.export(total, entropy=True)
        self.assertGreater(built["packageSizeBytes"], total * 0.99)
        output = self.root / "rebuilt.zip"
        tracemalloc.start()
        try:
            for _ in range(2):
                self.assertEqual(compile_package(path, output)["packageSha256"], built["packageSha256"])
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, total // 2)
        recipe["expectedPackage"]["sha256"] = "0" * 64
        path.write_bytes(canonical(recipe))
        with self.assertRaisesRegex(PackageError, "pinned compatibility target"):
            compile_package(path, self.root / "rejected.zip")
        self.assertFalse((self.root / "rejected.zip").exists())
        self.assertEqual(sha256_file(output), built["packageSha256"])

    def test_zip64_headers_are_independent_of_pins(self):
        # Exercise zipfile's ZIP64 size and directory paths without a multi-GiB test.
        with patch.object(zipfile, "ZIP64_LIMIT", 1024):
            self.check_roundtrip(MIB)

    def test_historical_zip_targets_survive_streaming(self):
        expected = {
            "issue-164": "45ab246ccfd4ca636e1ad50e8edf068125a111b46b6bcb2b86ac1d811f523341",
            "linear-regression-v1": "251a43f8719a17bb0898a5e5e51f4d8c22f9280b29febadd72d98ffbba20e544",
            "muon-unit-hypersphere-depth3-multiseed-v1-final-87409154":
                "28d2d6c6dba2ff2370b9536c4428f40dd23de4ea42a26c98f3e8225b4dd9a8c4",
        }
        for example, digest in expected.items():
            with self.subTest(example=example):
                path = EXAMPLES / example / "experiment.json"
                output = self.root / (example + ".zip")
                self.assertEqual(compile_package(path, output)["packageSha256"], digest)
                self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(), digest)
                if example == "issue-164":
                    self.assertEqual(output.stat().st_size, 15296)
