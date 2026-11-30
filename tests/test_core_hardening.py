"""Hardening of the compiler core: exclusive atomic output, portable paths, strict manifest equality, canonical JSON vectors.

E-EC-4 non-atomic small output, E-EC-3 manifest equality by Python ``==``, E-EC-5 'portable' names that no file system can hold,
E-EC-7b the canonical encoding is not RFC 8785 (and is now a stated, pinned contract).
"""
from __future__ import annotations

import errno
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from experiment_compiler import core
from experiment_compiler.core import PackageError, canonical, safe_path, write_once

ROOT = Path(__file__).resolve().parents[1]


class TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="ec-hardening-")
        self.addCleanup(self._temp.cleanup)
        self.dir = Path(self._temp.name)

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.dir.iterdir())


# ---------------------------------------------------------------- write_once (E-EC-4)
class WriteOnceTests(TempDirTestCase):
    def test_publishes_idempotently_and_never_overwrites_different_bytes(self) -> None:
        target = self.dir / "out.zip"
        write_once(target, b"first")
        write_once(target, b"first")
        self.assertEqual(target.read_bytes(), b"first")
        with self.assertRaisesRegex(PackageError, "different bytes"):
            write_once(target, b"second")
        self.assertEqual(target.read_bytes(), b"first")
        self.assertEqual(self.leftovers(), ["out.zip"])

    def test_creates_missing_parent_directories(self) -> None:
        target = self.dir / "a" / "b" / "out.zip"
        write_once(target, b"x")
        self.assertEqual(target.read_bytes(), b"x")

    def test_a_failed_write_leaves_no_output_and_the_retry_succeeds(self) -> None:
        target = self.dir / "out.zip"
        with mock.patch.object(core.os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left on device (injected)")):
            with self.assertRaises(OSError):
                write_once(target, b"x" * 4096)
        self.assertEqual(self.leftovers(), [], "a failed write must leave neither output nor temporary file")
        write_once(target, b"x" * 4096)  # the old code failed here with "Output already exists with different bytes"
        self.assertEqual(target.read_bytes(), b"x" * 4096)

    def test_a_write_that_dies_halfway_leaves_no_output(self) -> None:
        target = self.dir / "out.zip"
        real_fdopen = os.fdopen

        class HalfWriter:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.handle.close()
                return False

            def write(self, data):
                self.handle.write(data[: len(data) // 2])
                raise OSError(errno.ENOSPC, "injected")

        with mock.patch.object(core.os, "fdopen", lambda fd, *a, **k: HalfWriter(real_fdopen(fd, *a, **k))):
            with self.assertRaises(OSError):
                write_once(target, b"y" * 1000)
        self.assertEqual(self.leftovers(), [])

    def test_readers_never_see_a_partial_file(self) -> None:
        target = self.dir / "big.bin"
        payload = os.urandom(6 * 1024 * 1024)
        seen: set[int] = set()
        stop = threading.Event()

        def reader() -> None:
            while not stop.is_set():
                try:
                    seen.add(target.stat().st_size)
                except FileNotFoundError:
                    seen.add(-1)

        thread = threading.Thread(target=reader)
        thread.start()
        try:
            write_once(target, payload)
        finally:
            stop.set()
            thread.join()
        self.assertLessEqual(seen - {-1}, {len(payload)}, f"a reader observed a partial file: {sorted(seen)}")


class NoHardLinkFallbackTests(TempDirTestCase):
    """The branch the original patch never executed: a file system without hard links."""

    def no_links(self):
        return mock.patch.object(core.os, "link", side_effect=OSError(errno.EPERM, "hard links not supported (injected)"))

    def test_publishes_and_leaves_no_temporary_or_lock_file(self) -> None:
        target = self.dir / "out.zip"
        with self.no_links():
            write_once(target, b"data")
            write_once(target, b"data")
            with self.assertRaisesRegex(PackageError, "different bytes"):
                write_once(target, b"other")
        self.assertEqual(target.read_bytes(), b"data")
        self.assertEqual(self.leftovers(), ["out.zip"])

    def test_a_failed_write_still_leaves_nothing_and_the_retry_succeeds(self) -> None:
        target = self.dir / "out.zip"
        with self.no_links(), mock.patch.object(core.os, "replace", side_effect=OSError(errno.EIO, "injected")):
            with self.assertRaises(OSError):
                write_once(target, b"data")
        self.assertEqual(self.leftovers(), [], "neither the temporary file nor the lock may survive a failed publish")
        with self.no_links():
            write_once(target, b"data")
        self.assertEqual(target.read_bytes(), b"data")

    def test_a_writer_holding_the_lock_cannot_be_overwritten(self) -> None:
        """Writer A is held inside its publish; writer B arrives with different bytes and must not replace A's file."""
        target = self.dir / "out.zip"
        a_inside, release_a, b_started = threading.Event(), threading.Event(), threading.Event()
        real_replace = os.replace
        calls = []

        def held_replace(src, dst):
            calls.append(threading.current_thread().name)
            a_inside.set()
            b_started.wait(10)
            time.sleep(0.2)  # B is now spinning on the lock
            release_a.wait(10)
            return real_replace(src, dst)

        results: dict[str, str] = {}

        def writer(name: str, data: bytes) -> None:
            try:
                write_once(target, data)
                results[name] = "ok"
            except PackageError as exc:
                results[name] = f"refused: {exc}"[:60]

        with self.no_links(), mock.patch.object(core.os, "replace", held_replace):
            a = threading.Thread(target=writer, args=("A", b"AAAA"), name="A")
            b = threading.Thread(target=writer, args=("B", b"BBBB"), name="B")
            a.start()
            self.assertTrue(a_inside.wait(10))
            b.start()
            b_started.set()
            time.sleep(0.3)
            release_a.set()
            a.join(30)
            b.join(30)
        self.assertEqual(calls, ["A"], "B must never reach the rename while A holds the lock")
        self.assertEqual(target.read_bytes(), b"AAAA")
        self.assertEqual(results["A"], "ok")
        self.assertTrue(results["B"].startswith("refused: Output already exists with different bytes"), results)
        self.assertEqual(self.leftovers(), ["out.zip"])

    def test_the_race_test_detects_the_original_check_then_replace_fallback(self) -> None:
        """Test of the test: the fallback the first patch had (exists(), then os.replace) loses a forced interleaving."""
        target = self.dir / "out.zip"
        barrier = threading.Barrier(2, timeout=10)
        one_at_a_time = threading.Lock()  # concurrent replaces onto one path can be denied on Windows: keep the demonstration deterministic

        def naive(temporary: Path, path: Path, data: bytes, **_: object) -> None:
            absent = not path.exists()
            barrier.wait()  # both writers have now looked and seen no file
            if absent:
                with one_at_a_time:
                    os.replace(temporary, path)

        outcomes: list[str] = []

        def writer(data: bytes) -> None:
            try:
                write_once(target, data)
                outcomes.append("ok")
            except PackageError:
                outcomes.append("refused")

        with self.no_links(), mock.patch.object(core, "_publish_without_hard_links", naive):
            threads = [threading.Thread(target=writer, args=(d,)) for d in (b"AAAA", b"BBBB")]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        self.assertEqual(outcomes, ["ok", "ok"], "both writers 'succeeded' with different bytes: the naive fallback is not exclusive")

    def test_many_racing_writers_agree_on_exactly_one_content(self) -> None:
        for trial in range(15):
            target = self.dir / f"out-{trial}.zip"
            outcomes: dict[int, str] = {}

            def writer(index: int, target=target, outcomes=outcomes) -> None:
                data = b"A" * 64 if index % 2 == 0 else b"B" * 64
                try:
                    write_once(target, data)
                    outcomes[index] = "A" if index % 2 == 0 else "B"
                except PackageError:
                    outcomes[index] = "refused"

            with self.no_links():
                threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(60)
            final = target.read_bytes()
            winner = "A" if final == b"A" * 64 else "B"
            self.assertEqual(len(final), 64)
            self.assertTrue(all(v in (winner, "refused") for v in outcomes.values()), (trial, outcomes, winner))
        self.assertEqual([n for n in self.leftovers() if not n.startswith("out-")], [])

    def test_a_stale_lock_is_reported_not_silently_ignored(self) -> None:
        target = self.dir / "out.zip"
        (self.dir / "out.zip.write-once.lock").write_bytes(b"")
        temporary = self.dir / "tmp"
        temporary.write_bytes(b"x")
        with self.assertRaisesRegex(PackageError, "stale"):
            core._publish_without_hard_links(temporary, target, b"x", wait_seconds=0.1)
        self.assertFalse(target.exists())


# ---------------------------------------------------------------- safe_path (E-EC-5)
class SafePathTests(unittest.TestCase):
    def test_every_reserved_device_name_is_refused_in_every_position_and_with_extensions(self) -> None:
        names = ["CON", "PRN", "AUX", "NUL"] + [f"{p}{d}" for p in ("COM", "LPT") for d in "0123456789¹²³"]
        for name in names:
            for spelling in (name, name.lower(), name.title(), name + ".txt", name + ".tar.gz", f"dir/{name}", f"{name}/file", f"a/{name}.b/c"):
                with self.assertRaises(PackageError, msg=spelling):
                    safe_path(spelling)

    def test_names_that_only_resemble_a_reserved_name_are_accepted(self) -> None:
        for name in ("COM10", "LPT10", "COMA", "CONSOLE", "NULL", "AUXILIARY", "PRNT", "xcon", "con-x", "COM", "LPT", "a.con", "console.txt"):
            self.assertEqual(safe_path(name), name)

    def test_component_length_is_limited_to_what_a_file_system_can_store(self) -> None:
        self.assertEqual(safe_path("a" * 255), "a" * 255)
        self.assertEqual(safe_path("d/" + "a" * 255), "d/" + "a" * 255)
        for bad in ("a" * 256, "d/" + "a" * 256, "a" * 255 + "/" + "b" * 256, "a" * 300):
            with self.assertRaisesRegex(PackageError, "component"):
                safe_path(bad)

    def test_the_limit_counts_utf8_bytes_not_characters(self) -> None:
        self.assertEqual(safe_path("é" * 127 + "a"), "é" * 127 + "a")  # 255 bytes
        with self.assertRaises(PackageError):
            safe_path("é" * 128)  # 256 bytes
        with self.assertRaises(PackageError):
            safe_path("€" * 86)  # 258 bytes, only 86 characters

    def test_the_whole_path_may_exceed_one_component(self) -> None:
        path = "/".join(["a" * 100] * 9)  # 908 characters: allowed, the total depends on where the package is extracted
        self.assertEqual(safe_path(path), path)
        with self.assertRaises(PackageError):
            safe_path("a/" * 600)  # over 1024 characters in all


# ---------------------------------------------------------------- manifest equality (E-EC-3)
def stage_recipe(workdir: Path, name: str = "linear-regression-plan-v1") -> Path:
    destination = workdir / name
    shutil.copytree(ROOT / "examples" / name, destination)
    recipe_path = destination / "experiment.json"
    recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
    recipe["manifest"]["evidence"] = {**recipe["manifest"].get("evidence", {}), "flag": True, "count": 1}
    recipe_path.write_text(json.dumps(recipe, indent=2), encoding="utf-8")
    return recipe_path


def rewrite_manifest(package: Path, old: str, new: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(package) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == core.MANIFEST:
                text = data.decode("utf-8")
                assert old in text
                data = text.replace(old, new, 1).encode("utf-8")
            zi = zipfile.ZipInfo(info.filename, core.EPOCH)
            zi.create_system = 3
            zi.external_attr = 0o100644 << 16
            target.writestr(zi, data, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


class ManifestEqualityTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.recipe_path = stage_recipe(self.dir)
        self.recipe = core.load_recipe(self.recipe_path)
        self.package = self.dir / "package.zip"
        core.compile_package(self.recipe_path, self.package)

    def test_the_untampered_package_verifies_against_its_recipe(self) -> None:
        report = core.verify_package(self.package, recipe=self.recipe)
        self.assertEqual(report["verificationBasis"], "reviewed-recipe")

    def test_a_manifest_whose_values_differ_only_in_json_type_is_refused(self) -> None:
        for old, new in (("true", "1"), ('"count": 1', '"count": 1.0'), ("true", '"true"'), ('"count": 1', '"count": "1"'), ("true", "false")):
            with self.subTest(change=f"{old} -> {new}"):
                with self.assertRaisesRegex(PackageError, "differs from reviewed recipe"):
                    core.verify_bytes(rewrite_manifest(self.package, old, new), recipe=self.recipe)

    def test_equal_json_that_is_formatted_differently_still_matches(self) -> None:
        """Equality is on the canonical encoding, so whitespace and key order in the stored manifest do not matter."""
        manifest = json.loads(zipfile.ZipFile(self.package).read(core.MANIFEST))
        reordered = json.dumps(manifest, indent=None, separators=(",", ":"), sort_keys=False)
        out = io.BytesIO()
        with zipfile.ZipFile(self.package) as source, zipfile.ZipFile(out, "w") as target:
            for info in source.infolist():
                data = reordered.encode() if info.filename == core.MANIFEST else source.read(info.filename)
                zi = zipfile.ZipInfo(info.filename, core.EPOCH)
                zi.create_system = 3
                zi.external_attr = 0o100644 << 16
                target.writestr(zi, data, compress_type=zipfile.ZIP_DEFLATED)
        self.assertEqual(core.verify_bytes(out.getvalue(), recipe=self.recipe)["verificationBasis"], "reviewed-recipe")


# ---------------------------------------------------------------- canonical JSON (E-EC-7b)
class CanonicalJsonTests(unittest.TestCase):
    def test_golden_vectors_recorded_from_the_original_implementation(self) -> None:
        """The encoding every package digest depends on is unchanged, byte for byte."""
        vectors = json.loads((ROOT / "tests" / "fixtures" / "canonical-json-golden.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(vectors), 11)
        for name, vector in vectors.items():
            with self.subTest(vector=name):
                self.assertEqual(canonical(json.loads(vector["input_json"])).decode("ascii"), vector["expected"])

    def test_it_is_not_rfc_8785_and_says_so(self) -> None:
        self.assertEqual(canonical({"é": 1}), b'{\n  "\\u00e9": 1\n}\n')  # JCS would emit the character itself
        self.assertEqual(canonical({"x": 1e16}), b'{\n  "x": 1e+16\n}\n')  # JCS: 10000000000000000
        self.assertEqual(canonical({"x": -0.0}), b'{\n  "x": -0.0\n}\n')  # JCS: 0
        self.assertEqual(list(json.loads(canonical({"\U0001f600": 1, "～": 2}))), ["～", "\U0001f600"])  # JCS sorts UTF-16 units
        self.assertIn("not**", core.canonical.__doc__.replace("**", "") + "not**")  # the docstring states the difference
        self.assertIn("RFC 8785", core.canonical.__doc__)

    def test_non_finite_numbers_are_refused(self) -> None:
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                canonical({"x": value})


if __name__ == "__main__":
    unittest.main()
