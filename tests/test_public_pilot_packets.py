"""Offline readback of the first Long Haul wheel pilot using original public evidence."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

import test_agent_profiles as profiles
from experiment_compiler.agent_profiles import projection_fingerprint
from experiment_compiler.core import PackageError
from experiment_compiler.trajectory import verify_trajectory

ARCHIVE_SHA256 = "cbeab4e439a69dbd6d253b70117c197a8c2fa8389b7ee6921f0d4643d0e308b5"
TASK = Path(__file__).parent / "fixtures" / "wheel-pilot-task-v1.json"
TASK_PIN = "sha256:95138d4ff9ee64915fb4db62145023fecd479833ab3bc23eb258e9d653399e21"


class PublicPilotPacketTests(unittest.TestCase):
    package = profiles.RepositoryAgentProfileTests.package

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.task = json.loads(TASK.read_bytes())
        self.assertEqual(projection_fingerprint(self.task), TASK_PIN)

    @unittest.skipUnless(importlib.util.find_spec("jsonschema"), "install the repository extra")
    def test_recovered_task_packages_without_implying_evaluation(self):
        report, _ = self.package({"repository-task": self.task}, audience="private-evaluator")
        self.assertEqual(report["repositoryAgent"]["acceptance"], "not-evaluated")

    def check_arm(self, archive, row, packet_arm):
        attempt = row["attempt"]
        terminal = row["traces"][-1]
        self.assertEqual(attempt, terminal["attempt"])
        result, trace = self.root / "result.json", self.root / "trace.jsonl"
        result.write_bytes(archive.read(attempt + ".result.json"))
        trace.write_bytes(archive.read(attempt + ".trace.jsonl"))
        packet = json.loads(archive.read(packet_arm + ".packet.json"))
        if packet_arm == attempt:
            self.assertEqual(projection_fingerprint(packet), row["packet"])
            self.assertEqual(projection_fingerprint(packet["candidate"]), row["candidate"])
            outcomes = {check["classification"]: check["outcome"] for check in packet["checks"]}
            self.assertEqual(outcomes, {"PUBLIC": "fail", "SEALED": "fail", "POLICY": "pass", "INSPECTION": "pass"})
        ref = profiles.trajectory_reference(terminal["result"], terminal["trace"])
        compiled, path = self.package(
            {"repository-task": self.task, "repository-evidence": packet},
            audience="private-evaluator", references=[ref],
        )
        try:
            return verify_trajectory(
                path, result, trace, expected_sha256=compiled["packageSha256"],
                expected_result_fingerprint=terminal["result"], max_bytes=65536,
            )
        finally:
            path.unlink()

    @unittest.skipUnless(os.environ.get("COMPILER_PILOT_ARCHIVE"), "pilot archive not provided")
    def test_three_terminal_traces_and_same_candidate_packet_substitution(self):
        raw = Path(os.environ["COMPILER_PILOT_ARCHIVE"]).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), ARCHIVE_SHA256)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            rows = json.loads(archive.read("report.json"))["rows"]
            self.assertEqual(set(rows), set("ABE"))
            for arm in "ABE":
                with self.subTest(arm=arm):
                    receipt = self.check_arm(archive, rows[arm], "wheel-v1-" + arm)
                    self.assertEqual(receipt["acceptance"], "not_evaluated")
                    self.assertEqual(receipt["trainingEligibility"], "not-granted")
            self.assertEqual(rows["A"]["candidate"], rows["E"]["candidate"])
            with self.assertRaisesRegex(PackageError, "attempt or contract"):
                self.check_arm(archive, rows["A"], rows["E"]["attempt"])
