"""Synthetic source inventory reconciled through a final package, offline."""
import io
from datetime import datetime, timedelta
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from experiment_compiler.campaign_census import attempt_member
from experiment_compiler.core import canonical, sha256, verify_bytes
from experiment_compiler.coverage import inspect_coverage
from experiment_compiler.revision import _read_parent_attempt
import test_protocol_coverage

ROOT = Path(__file__).resolve().parents[1]


class CampaignAccountingExampleTests(unittest.TestCase):
    def reconcile_source_inventory(self, source, coverage, attempt, selected_id, excluded_digest, directory):
        # Fixture attempt IDs are created by the runner. The source's roles
        # explicitly map to those identities before the census is frozen.
        rows = coverage["campaign"]["inventory"]["issued"]
        role_ids = {"failed-root": rows[0]["attemptId"], "excluded-measurement": rows[1]["attemptId"],
                    "selected-measurement": selected_id, "interrupted-root": rows[3]["attemptId"]}
        # The selected attempt is generated before the excluded retry. The
        # source census is written only after both observations exist.
        _, selected_receipt, _ = _read_parent_attempt(attempt.read_bytes(), selected_id)
        excluded_id = role_ids["excluded-measurement"]
        _, excluded_receipt, _ = _read_parent_attempt((directory / f"{excluded_digest}.zip").read_bytes(), excluded_id)
        selected_start = datetime.fromisoformat(selected_receipt["startedAt"])
        selected_end = datetime.fromisoformat(selected_receipt["endedAt"])
        excluded_start = datetime.fromisoformat(excluded_receipt["startedAt"])
        self.assertLessEqual(selected_end, excluded_start)
        by_id = {row["attemptId"]: row for row in rows}
        by_id[role_ids["failed-root"]]["issuedAt"] = (selected_start - timedelta(seconds=2)).isoformat()
        by_id[selected_id].update(issuedAt=(selected_start - timedelta(seconds=1)).isoformat(), retryOf=role_ids["failed-root"])
        by_id[excluded_id].update(issuedAt=selected_end.isoformat(), retryOf=selected_id)
        by_id[role_ids["interrupted-root"]]["issuedAt"] = (selected_start - timedelta(seconds=1)).isoformat()
        rows[:] = [by_id[role_ids[r["role"]]] for r in source["inventory"]]
        coverage["campaign"]["inventorySha256"] = sha256(canonical(coverage["campaign"]["inventory"]))
        inventory = {row["attemptId"]: row for row in rows}
        outcomes = {row["attemptId"]: row for row in coverage["campaign"]["outcomes"]}
        for record in source["inventory"]:
            identifier = role_ids[record["role"]]
            self.assertEqual(inventory[identifier]["replicateId"], record["replicate"])
            self.assertEqual(inventory[identifier]["retryOf"],
                             role_ids[record["retryOf"]] if record["retryOf"] else None)
            self.assertEqual(outcomes[identifier]["status"], record["disposition"])
        return role_ids

    def test_inventory_denominator_and_mixed_result_survive_readback(self):
        source = json.loads((ROOT / "tests/fixtures/campaign_accounting/source.json").read_text())
        payload = json.dumps(source["selectedResult"], sort_keys=True) + "\n"
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            helper = test_protocol_coverage.ProtocolCoverageTests()
            attempt, selected_id, coverage, excluded_digest = helper.campaign_fixture(
                directory, result_content=payload,
                obligation_ids=[("efficacy", "primary"), ("secondary-outcome", "secondary"),
                                ("diagnostic", "diagnostic"), ("control", "control")])
            role_ids = self.reconcile_source_inventory(
                source, coverage, attempt, selected_id, excluded_digest, directory)
            for resolution, finding in zip(coverage["resolutions"][:4],
                                            ["primary failed", "secondary passed", "diagnostic recorded", "control recorded"]):
                resolution["finding"] = "Synthetic source reports " + finding + "."
            inventory_text = json.dumps(source["inventory"], sort_keys=True, separators=(",", ":"))
            inventory_digest = sha256(inventory_text.encode())
            mapping_text = json.dumps(role_ids, sort_keys=True, separators=(",", ":"))
            summary = (f"Synthetic source inventory sha256={inventory_digest}; inventory={inventory_text}; role-to-attempt={mapping_text}; "
                       "source reports a failed primary and passed secondary: mixed.")
            report, final, _ = helper.finalize(
                directory, attempt, selected_id, coverage, "synthetic-campaign",
                decision_summary=summary)
            final_bytes = final.read_bytes()
            self.assertEqual(verify_bytes(final_bytes)["scope"], "package-integrity-only")
            readout = inspect_coverage(final_bytes, expected_sha256=sha256(final_bytes))
            self.assertEqual(readout, report["coverage"])
            self.assertEqual(readout["campaign"]["campaignDenominator"], len(source["inventory"]))
            self.assertEqual(readout["campaign"]["recordedReplicates"], 2)
            self.assertEqual(readout["campaign"]["recordedRetries"], 2)
            self.assertEqual([item["status"] for item in readout["campaign"]["attempts"]],
                             [r["disposition"] for r in source["inventory"]])
            with zipfile.ZipFile(io.BytesIO(final_bytes)) as archive:
                parent_name = f"evidence/finalization/{sha256(attempt.read_bytes())}/parent-attempt-package.zip"
                parent = archive.read(parent_name)
                self.assertEqual(sha256(parent), sha256(attempt.read_bytes()))
                self.assertEqual(sha256(archive.read(attempt_member(excluded_digest))), excluded_digest)
                decision = archive.read("evidence/scientific-decision.md").decode()
                self.assertIn(f"sha256={inventory_digest}", decision)
                self.assertIn(f"inventory={inventory_text}", decision)
                self.assertIn(f"role-to-attempt={mapping_text}", decision)
                self.assertIn("failed primary and passed secondary", decision)
            _, receipt, _ = _read_parent_attempt(parent, selected_id)
            self.assertEqual(receipt["status"], "succeeded")
            with zipfile.ZipFile(io.BytesIO(parent)) as archive:
                result = next(name for name in archive.namelist() if name.endswith("/result.json"))
                result_bytes = archive.read(result)
                self.assertEqual(json.loads(result_bytes), source["selectedResult"])
                self.assertEqual(sha256(inventory_text.encode()), inventory_digest)
            self.assertEqual(source["selectedResult"]["sourceConclusion"], "mixed")
            self.assertEqual(source["selectedResult"]["primary"], "failed")


if __name__ == "__main__":
    unittest.main()
