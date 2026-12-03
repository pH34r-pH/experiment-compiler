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
            source_interpretation = ("Synthetic evaluator: not useful for this question set because one answer "
                                     "is incorrect and one query failed; this is not a scientific or production judgment.")
            self.assertNotIn(source_interpretation, payload)
            self.assertNotIn(source_interpretation, (directory / "fixture/source/protocol.md").read_text())
            result, package, _ = helper.finalize(directory, attempt, attempt_id, coverage, "evidence-qa",
                                                  decision_summary=source_interpretation)
            package_bytes = package.read_bytes()
            self.assertEqual(verify_bytes(package_bytes)["scope"], "package-integrity-only")
            readout = inspect_coverage(package_bytes, expected_sha256=sha256(package_bytes))
            self.assertEqual(readout, result["coverage"])
            self.assertFalse(readout["sourceAccountedFor"])
            self.assertFalse(readout["sourceReportedObservedAsPlanned"])
            self.assertEqual(readout["obligations"][-1]["id"], fixture["missingDiagnostic"])
            self.assertEqual(readout["obligations"][-1]["status"], "unreported")
            with zipfile.ZipFile(package) as archive:
                decision = archive.read("evidence/scientific-decision.md").decode()
                self.assertIn(source_interpretation, decision)
            # Explicitly accounting for the missing diagnostic does not make it
            # observed or change the source's judgment of usefulness.
            coverage["resolutions"].append({"id": fixture["missingDiagnostic"],
                                            "status": "omitted", "reason": "Synthetic diagnostic not collected."})
            accounted, accounted_package, _ = helper.finalize(
                directory, attempt, attempt_id, coverage, "evidence-qa-accounted",
                decision_summary=source_interpretation)
            self.assertTrue(accounted["coverage"]["sourceAccountedFor"])
            self.assertFalse(accounted["coverage"]["sourceReportedObservedAsPlanned"])
            self.assertEqual(accounted["coverage"]["obligations"][-1]["status"], "omitted")
            self.assertEqual(verify_bytes(accounted_package.read_bytes())["scope"], "package-integrity-only")
            with zipfile.ZipFile(accounted_package) as archive:
                self.assertIn(source_interpretation,
                              archive.read("evidence/scientific-decision.md").decode())
            with zipfile.ZipFile(attempt) as archive:
                output = next(name for name in archive.namelist() if name.endswith("/result.json"))
                self.assertEqual(json.loads(archive.read(output)), json.loads(payload))


if __name__ == "__main__":
    unittest.main()
