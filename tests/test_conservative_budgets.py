"""An opt-in conservative archive budget (F-EC-4).

``verify`` has no default budget on purpose: the repository documents that size ceilings are an operator's local policy, not a
property of a valid Compiled Experiment.  The cost is that a 1.5 KB package can make the verifier parse megabytes of JSON.
``PackageReadPolicy.conservative()`` / ``--conservative-budgets`` is a ready-made operator policy; it is never applied by default.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tracemalloc
import unittest
import unittest.mock
from pathlib import Path

from experiment_compiler import core
from experiment_compiler.archive_policy import PackageReadPolicy, ResourcePolicyError
from experiment_compiler.archive_policy_cli import add_archive_policy_options, archive_policy_from_args

ROOT = Path(__file__).resolve().parents[1]


def parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_archive_policy_options(parser)
    return parser.parse_args(argv)


class PolicyTests(unittest.TestCase):
    def test_the_preset_is_a_valid_policy_with_every_budget_set(self) -> None:
        policy = PackageReadPolicy.conservative()
        for name in ("max_member_bytes", "max_total_bytes", "max_members", "max_compression_ratio"):
            value = getattr(policy, name)
            self.assertTrue(type(value) is int and value > 0, name)
        self.assertLess(policy.max_member_bytes, policy.max_total_bytes)

    def test_nothing_changes_by_default(self) -> None:
        self.assertIsNone(archive_policy_from_args(parse()))
        self.assertEqual(archive_policy_from_args(parse("--max-members", "5")), PackageReadPolicy(max_members=5))

    def test_the_flag_selects_the_preset_and_explicit_limits_override_it(self) -> None:
        self.assertEqual(archive_policy_from_args(parse("--conservative-budgets")), PackageReadPolicy.conservative())
        custom = archive_policy_from_args(parse("--conservative-budgets", "--max-member-bytes", "10", "--max-compression-ratio", "5"))
        self.assertEqual((custom.max_member_bytes, custom.max_compression_ratio), (10, 5))
        self.assertEqual(custom.max_members, PackageReadPolicy.conservative().max_members)

    def test_explicit_limits_are_still_validated(self) -> None:
        with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr"):
            parse("--conservative-budgets", "--max-members", "0")


class AmplifierMixin:
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="ec-budget-")
        self.addCleanup(self._temp.cleanup)
        self.dir = Path(self._temp.name)

    def amplifier(self, zeros: int) -> Path:
        """A package whose only payload is a JSON array of zeros: tiny on disk, large once parsed (E-EC-6)."""
        source = self.dir / f"amp-{zeros}"
        (source / "source").mkdir(parents=True)
        blob = source / "source" / "big.json"
        blob.write_bytes(b"[" + b"0," * zeros + b"0]")
        recipe = {
            "buildRecipeVersion": 1, "id": f"amp-{zeros}", "title": "amplifier", "profile": "compiled-experiment-v1",
            "manifest": {"schemaVersion": 1, "packageType": "compiled-experiment", "profile": "compiled-experiment-v1", "status": "reproducible",
                         "source": {"repository": "x/y", "commit": "1" * 40}, "standards": {}, "evidence": {}},
            "members": [{"source": "source/big.json", "path": "big.json", "sha256": core.sha256_file(blob), "size": blob.stat().st_size}],
        }
        (source / "experiment.json").write_text(json.dumps(recipe), encoding="utf-8")
        package = source / "out.zip"
        core.compile_package(source / "experiment.json", package)
        return package

    @staticmethod
    def peak_of(call) -> int:
        tracemalloc.start()
        try:
            try:
                call()
            except ResourcePolicyError:
                pass
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()


class AmplificationTests(AmplifierMixin, unittest.TestCase):
    def test_the_amplifier_is_small_on_disk_and_large_in_memory_without_a_budget(self) -> None:
        package = self.amplifier(500_000)
        self.assertLess(package.stat().st_size, 5_000)
        report = {}
        peak = self.peak_of(lambda: report.update(core.verify_package(package)))
        self.assertEqual(report["verificationBasis"], "internal-consistency")  # the documented default: no ceiling
        self.assertGreater(peak / package.stat().st_size, 500, "the amplification this preset exists for")

    def test_the_conservative_preset_refuses_it_before_the_member_is_expanded(self) -> None:
        package = self.amplifier(500_000)
        unguarded = self.peak_of(lambda: core.verify_package(package))
        with self.assertRaises(ResourcePolicyError) as caught:
            core.verify_package(package, policy=PackageReadPolicy.conservative())
        self.assertEqual(caught.exception.budget, "max_compression_ratio")
        guarded = self.peak_of(lambda: core.verify_package(package, policy=PackageReadPolicy.conservative()))
        self.assertLess(guarded, unguarded / 2, f"refusing used {guarded} bytes against {unguarded} for the full verification")

    def test_the_preset_accepts_every_example_package_that_compiles(self) -> None:
        accepted = []
        for path in sorted((ROOT / "examples").glob("*/experiment.json")):
            recipe = json.loads(path.read_text(encoding="utf-8"))
            if sum(member["size"] for member in recipe["members"]) > 16 * 1024 * 1024:
                continue
            workdir = self.dir / path.parent.name
            shutil.copytree(path.parent, workdir)
            try:
                package = self.dir / f"{path.parent.name}.zip"
                core.compile_package(workdir / "experiment.json", package)
            except core.PackageError:
                continue  # an example that cannot compile in this checkout is not the preset's concern
            report = core.verify_package(package, policy=PackageReadPolicy.conservative())
            self.assertEqual(report["status"], "integrity-verified", path.parent.name)
            accepted.append(path.parent.name)
        self.assertGreaterEqual(len(accepted), 3, f"too few examples exercised the preset: {accepted}")


class CommandLineTests(AmplifierMixin, unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
        return subprocess.run([sys.executable, "-m", "experiment_compiler", *args], capture_output=True, text=True, env=env, cwd=self.dir)

    def test_verify_with_the_flag_refuses_the_amplifier_and_without_it_does_not(self) -> None:
        package = self.amplifier(200_000)
        plain = self.run_cli("verify", str(package))
        self.assertEqual(plain.returncode, 0, plain.stderr)
        guarded = self.run_cli("verify", str(package), "--conservative-budgets")
        self.assertNotEqual(guarded.returncode, 0)
        self.assertIn("max_compression_ratio", guarded.stderr + guarded.stdout)
        relaxed = self.run_cli("verify", str(package), "--conservative-budgets", "--max-compression-ratio", "100000")
        self.assertEqual(relaxed.returncode, 0, relaxed.stderr)


if __name__ == "__main__":
    unittest.main()
