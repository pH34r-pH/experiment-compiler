"""Opt-in canonical layout: every byte of the archive is a member or the directory (E-EC-2b).

Member-level verification cannot see bytes that no member accounts for, so an *unpinned* ``verify`` accepts a ZIP with a comment of up
to 64 KiB, a self-extracting stub in front, gaps between members, or data after the end record; only a complete-package pin rejected
them.  ``canonical_layout=True`` / ``--canonical-layout`` refuses all of them while still accepting any re-encoding of the same
members (other compression, order, timestamps), which is not hidden data.  It is off by default: existing callers keep their
behaviour, and the default is documented to allow "different ZIP encodings".
"""
from __future__ import annotations

import io
import json
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from experiment_compiler import core
from experiment_compiler.core import PackageError
from package_pin_helpers import run_cli

ROOT = Path(__file__).resolve().parents[1]


def entries_of(package: bytes) -> list[tuple[str, bytes]]:
    with zipfile.ZipFile(io.BytesIO(package)) as source:
        return [(i.filename, source.read(i.filename)) for i in source.infolist()]


def build(entries, *, compress=zipfile.ZIP_DEFLATED, comment=b"", prefix=b"", suffix=b"", date=core.EPOCH) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for name, data in entries:
            info = zipfile.ZipInfo(name, date)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            target.writestr(info, data, compress_type=compress)
        target.comment = comment
    return prefix + out.getvalue() + suffix


class Unseekable(io.RawIOBase):
    """A write-only stream: zipfile must then use data descriptors."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        self.chunks.append(bytes(data))
        return len(data)


def with_data_descriptors(entries) -> bytes:
    sink = Unseekable()
    with zipfile.ZipFile(sink, "w") as target:
        for name, data in entries:
            info = zipfile.ZipInfo(name, core.EPOCH)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            target.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return b"".join(sink.chunks)


def with_gap(package: bytes, before_member: int, gap: bytes) -> bytes:
    """Insert ``gap`` before the n-th member (in physical order) and repair every offset, so the ZIP stays well formed."""
    end = package.rindex(b"PK\x05\x06")
    (count,) = struct.unpack("<H", package[end + 10:end + 12])
    directory_size, directory_offset = struct.unpack("<LL", package[end + 12:end + 20])
    central = bytearray(package[directory_offset:directory_offset + directory_size])
    positions, cursor = [], 0
    for _ in range(count):
        name_length, extra_length, comment_length = struct.unpack("<3H", central[cursor + 28:cursor + 34])
        positions.append(cursor)
        cursor += 46 + name_length + extra_length + comment_length
    offsets = sorted(struct.unpack("<L", central[p + 42:p + 46])[0] for p in positions)
    pivot = (offsets + [directory_offset])[before_member]  # the last position is the start of the directory
    for p in positions:
        (offset,) = struct.unpack("<L", central[p + 42:p + 46])
        if offset >= pivot:
            central[p + 42:p + 46] = struct.pack("<L", offset + len(gap))
    body = package[:pivot] + gap + package[pivot:directory_offset]
    new_end = bytearray(package[end:])
    new_end[16:20] = struct.pack("<L", directory_offset + len(gap))
    return bytes(body) + bytes(central) + bytes(new_end)


class StagedTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="ec-layout-")
        self.addCleanup(self._temp.cleanup)
        self.dir = Path(self._temp.name)
        recipe = self.dir / "plan"
        shutil.copytree(ROOT / "examples" / "linear-regression-plan-v1", recipe)
        self.package_path = self.dir / "package.zip"
        self.report = core.compile_package(recipe / "experiment.json", self.package_path)
        self.package = self.package_path.read_bytes()
        self.entries = entries_of(self.package)


class CanonicalLayoutTests(StagedTestCase):
    def strict(self, data: bytes) -> dict:
        return core.verify_bytes(data, canonical_layout=True)

    def test_what_the_compiler_writes_is_canonical(self) -> None:
        self.assertEqual(self.strict(self.package)["status"], "integrity-verified")
        self.assertEqual(core.verify_package(self.package_path, canonical_layout=True)["status"], "integrity-verified")

    def test_every_example_package_that_compiles_is_canonical(self) -> None:
        checked = []
        for path in sorted((ROOT / "examples").glob("*/experiment.json")):
            recipe = json.loads(path.read_text(encoding="utf-8"))
            if sum(member["size"] for member in recipe["members"]) > 16 * 1024 * 1024:
                continue
            workdir = self.dir / path.parent.name
            shutil.copytree(path.parent, workdir)
            package = self.dir / f"{path.parent.name}.zip"
            try:
                core.compile_package(workdir / "experiment.json", package)
            except PackageError:
                continue
            self.assertEqual(core.verify_package(package, canonical_layout=True)["status"], "integrity-verified", path.parent.name)
            checked.append(path.parent.name)
        self.assertGreaterEqual(len(checked), 3, checked)

    def test_re_encodings_of_the_same_members_are_not_hidden_data(self) -> None:
        shuffled = list(reversed(self.entries))
        for label, data in (("stored", build(self.entries, compress=zipfile.ZIP_STORED)), ("reversed order", build(shuffled)),
                            ("other timestamps", build(self.entries, date=(2026, 11, 29, 12, 34, 56)))):
            with self.subTest(label):
                self.assertEqual(self.strict(data)["manifestSha256"], self.report["manifestSha256"])

    def test_each_kind_of_unaccounted_bytes_is_refused_and_is_accepted_without_the_option(self) -> None:
        cases = {
            "archive comment": (build(self.entries, comment=b"hidden payload"), "comment"),
            "64 KiB archive comment": (build(self.entries, comment=os.urandom(65535)), "comment"),
            "prepended stub": (build(self.entries, prefix=b"MZ" + b"\x00" * 100), "no member accounts for"),
            "one prepended byte": (build(self.entries, prefix=b"x"), "no member accounts for"),
            "trailing data": (build(self.entries, suffix=b"trailing garbage"), "bytes after"),
            "one trailing byte": (build(self.entries, suffix=b"\x00"), "bytes after"),
            "gap before the second member": (with_gap(self.package, 1, b"GAP"), "no member accounts for"),
            "gap before the last member": (with_gap(self.package, len(self.entries) - 1, b"\x00" * 7), "no member accounts for"),
            "gap before the directory": (with_gap(self.package, len(self.entries), b"\x00"), "no member accounts for"),
            "data descriptors": (with_data_descriptors(self.entries), "data descriptor"),
        }
        for label, (data, pattern) in cases.items():
            with self.subTest(label):
                self.assertEqual(core.verify_bytes(data)["manifestSha256"], self.report["manifestSha256"], "accepted by default (documented)")
                with self.assertRaisesRegex(PackageError, pattern):
                    self.strict(data)

    def test_the_gap_helper_really_produces_a_well_formed_zip(self) -> None:
        """Test of the test: without it a 'refused' gap might just be a corrupt archive."""
        for position in range(len(self.entries) + 1):
            data = with_gap(self.package, position, b"GAP!")
            self.assertEqual(zipfile.ZipFile(io.BytesIO(data)).testzip(), None, position)
            self.assertEqual(entries_of(data), self.entries, position)

    def test_the_canonical_layout_check_composes_with_pins_and_budgets(self) -> None:
        self.assertEqual(core.verify_bytes(self.package, expected_sha256=core.sha256(self.package), canonical_layout=True)["verificationBasis"], "complete-package-sha256")
        self.assertEqual(core.verify_bytes(self.package, expected_manifest_sha256=self.report["manifestSha256"], canonical_layout=True)["verificationBasis"], "manifest-sha256")
        with self.assertRaisesRegex(PackageError, "comment"):
            core.verify_bytes(build(self.entries, comment=b"x"), expected_manifest_sha256=self.report["manifestSha256"], canonical_layout=True)


class CommandLineTests(StagedTestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return run_cli(self.dir, *args)

    def test_the_flag_refuses_a_package_with_a_comment(self) -> None:
        hidden = self.dir / "hidden.zip"
        hidden.write_bytes(build(self.entries, comment=b"hidden payload"))
        self.assertEqual(self.run_cli("verify", str(hidden)).returncode, 0)
        refused = self.run_cli("verify", str(hidden), "--canonical-layout")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("comment", refused.stderr + refused.stdout)
        self.assertEqual(self.run_cli("verify", str(self.package_path), "--canonical-layout").returncode, 0)


if __name__ == "__main__":
    unittest.main()
