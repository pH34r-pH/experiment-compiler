"""Offline synthetic evidence-QA observations through the existing lifecycle.

This exercises accounting and retention, not an ontology, production evaluator,
independent review, or a claim of scientific usefulness.
"""
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from experiment_compiler.core import sha256, verify_bytes
from experiment_compiler.coverage import inspect_coverage
import test_protocol_coverage

ROOT = Path(__file__).resolve().parents[1]


class EvidenceQAFixtureTests(unittest.TestCase):
    def test_sql_results_and_incomplete_coverage_survive_finalization(self):
        fixture = json.loads((ROOT / "tests/fixtures/evidence_qa/cases.json").read_text())
        observations = []
        with sqlite3.connect(":memory:") as database:
            database.execute("CREATE TABLE evidence (id TEXT PRIMARY KEY, outcome TEXT)")
            database.executemany("INSERT INTO evidence VALUES (?, ?)", fixture["records"])
            for question in fixture["questions"]:
                try:
                    rows = [list(row) for row in database.execute(question["sql"])]
                    status = "correct" if rows == question["expected"] else "incorrect"
                    observations.append({"id": question["id"], "execution": "success", "rows": rows,
                                         "assessment": status})
                except sqlite3.OperationalError:
                    observations.append({"id": question["id"], "execution": "error", "rows": None,
                                         "assessment": "unassessed"})
        self.assertEqual([(o["execution"], o["assessment"]) for o in observations],
                         [("success", "correct"), ("success", "correct"),
                          ("error", "unassessed"), ("success", "incorrect")])
        self.assertEqual(observations[0]["rows"], [["negative"]])
        self.assertEqual(observations[1]["rows"], [])
        self.assertIsNone(observations[2]["rows"])
        payload = json.dumps({"fixture": fixture, "observations": observations}) + "\n"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            helper = test_protocol_coverage.ProtocolCoverageTests()
            attempt, attempt_id, coverage = helper.fixture(directory, result_content=payload,
                                                          obligation_ids=[q["id"] for q in fixture["questions"]],
                                                          protocol_content=json.dumps(fixture, sort_keys=True) + "\n")
            for resolution, observation in zip(coverage["resolutions"], observations):
                resolution["finding"] = (f"Synthetic query {observation['execution']}; "
                                         f"answer {observation['assessment']}.")
            result, package, _ = helper.finalize(directory, attempt, attempt_id, coverage, "evidence-qa",
                                                  decision_summary="Synthetic QA results include an incorrect answer and an execution error.")
            package_bytes = package.read_bytes()
            self.assertEqual(verify_bytes(package_bytes)["scope"], "package-integrity-only")
            readout = inspect_coverage(package_bytes, expected_sha256=sha256(package_bytes))
            self.assertEqual(readout, result["coverage"])
            self.assertFalse(readout["sourceAccountedFor"])
            self.assertFalse(readout["sourceReportedObservedAsPlanned"])
            self.assertEqual(readout["obligations"][-1]["id"], fixture["missingDiagnostic"])
            self.assertEqual(readout["obligations"][-1]["status"], "unreported")
            with zipfile.ZipFile(attempt) as archive:
                output = next(name for name in archive.namelist() if name.endswith("/result.json"))
                self.assertEqual(json.loads(archive.read(output)), json.loads(payload))


if __name__ == "__main__":
    unittest.main()
