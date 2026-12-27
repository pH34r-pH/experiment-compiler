"""Source-authored synthetic Model Carving accounting through finalization."""
import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from experiment_compiler.campaign_census import attempt_member
from experiment_compiler.core import PackageError, canonical, sha256, verify_bytes
from experiment_compiler.coverage import inspect_coverage
from experiment_compiler.revision import _read_parent_attempt
import test_campaign_accounting_example
import test_protocol_coverage

ROOT = Path(__file__).resolve().parents[1]


class ModelCarvingAccountingTests(unittest.TestCase):
    @staticmethod
    def record_amendments(coverage):
        dense, gated, carved, _, _, calibration = coverage["resolutions"]
        dense["finding"] = "Synthetic dense control recorded for seed 11."
        gated["finding"] = "Synthetic gated control without removal recorded for seed 11."
        carved["finding"] = "Synthetic carved result reports no benefit; this is not a failed attempt."
        coverage["resolutions"][3] = {"id": "smaller", "status": "omitted",
                                      "reason": "Smaller control was unavailable for seed 11."}
        coverage["resolutions"][4] = {"id": "follow-up", "status": "omitted",
                                      "reason": "The smaller control required by the frozen gate is missing."}
        first = datetime.fromisoformat(coverage["campaign"]["inventory"]["issued"][0]["issuedAt"])
        prospective = {
            "id": "conditional-diagnostic", "predecessorSha256": coverage["frozen"]["sha256"],
            "recordedAt": (first - timedelta(seconds=1)).isoformat(),
            "reason": "Specify the diagnostic gate before outcomes.", "observedOutputs": [],
            "changes": [{"id": "calibration", "action": "revise", "role": "diagnostic",
                         "applicability": "Only when a diagnostic discrepancy is flagged."}],
        }
        later = {
            "id": "exploratory-carved", "predecessorSha256": sha256(canonical(prospective)),
            "recordedAt": coverage["campaign"]["inventory"]["cutoff"],
            "reason": "Consider a secondary interpretation after observing no benefit.",
            "observedOutputs": [{key: carved[key] for key in ("attemptId", "outputPath", "outputSha256")}],
            "changes": [{"id": "carved", "action": "revise", "role": "secondary",
                         "applicability": "Exploratory interpretation only."}],
        }
        coverage["resolutions"][-1] = {"id": "calibration", "status": "amended", "amendmentId": prospective["id"]}
        coverage.update(schema="compiled-experiment-coverage/v3", amendments=[prospective, later],
            amendedResolutions=[{"amendmentId": prospective["id"], "resolution": calibration},
                                {"amendmentId": later["id"], "resolution": {
                                    "id": "carved", "status": "pending", "reason": "Requires independent review."}}],
            interpretation={"comparator": "Dense, gated-no-removal and smaller controls",
                "unitOfAnalysis": "Independent training seed", "uncertaintyMethod": "None for synthetic records.",
                "limits": ["Missing smaller control and interrupted seed prevent a complete comparison."],
                "endpoints": [{"obligationId": "carved", "amendmentId": None, "role": "primary"},
                              {"obligationId": "carved", "amendmentId": later["id"], "role": "secondary"}],
                "supersedes": None})
        return later

    def check_accounting(self, readout, source, inventory, coverage):
        self.assertEqual(readout["scientificInterpretation"], "source-owned")
        self.assertEqual(readout["interpretation"], coverage["interpretation"])
        self.assertTrue(readout["sourceAccountedFor"])
        self.assertFalse(readout["sourceReportedObservedAsPlanned"])
        self.assertEqual([a["timing"] for a in readout["amendments"]], ["prospective", "post-observation"])
        revised, = readout["amendedObligations"][1]["obligations"]
        self.assertEqual((revised["role"], revised["status"]), ("secondary", "pending"))
        obligations = {row["id"]: row for row in readout["obligations"]}
        self.assertIn("no benefit", obligations["carved"]["finding"])
        self.assertEqual(obligations["carved"]["role"], "primary")
        for key in ("smaller", "follow-up"):
            self.assertEqual(obligations[key]["status"], "omitted")

        census = readout["campaign"]
        self.assertEqual((census["campaignDenominator"], census["recordedReplicates"],
                          census["recordedRetries"]), (4, 2, 2))
        attempts = census["attempts"]
        self.assertEqual([a["status"] for a in attempts], [r["disposition"] for r in inventory["inventory"]])
        seeds = source["frozenDesign"]["seeds"]
        self.assertEqual([seeds[a["replicateId"]] for a in attempts], [11, 11, 11, 29])
        self.assertEqual((seeds[attempts[-1]["replicateId"]], attempts[-1]["status"]),
                         (source["secondSeed"]["seed"], source["secondSeed"]["status"]))

    def check_retained_evidence(self, parent, selected, output_path, source):
        _, receipt, _ = _read_parent_attempt(parent, selected)
        with zipfile.ZipFile(io.BytesIO(parent)) as archive:
            result = json.loads(archive.read(output_path))
            self.assertEqual(result, source["selectedResult"])
            plan = archive.read(receipt["planPackageArchive"]["@id"])
        with zipfile.ZipFile(io.BytesIO(plan)) as archive:
            self.assertEqual(archive.read("experiment/protocol.md"), canonical(source["frozenDesign"]))
        self.assertEqual(result["loss"]["carved"], result["loss"]["gated-no-removal"])
        self.assertNotIn("smaller", result["loss"])
        ancestor = f"seed-{result['seed']}-dense"
        for link in result["lineage"]:
            self.assertEqual(link["parent"], ancestor)
            ancestor = link["id"]
        self.assertEqual(ancestor, "seed-11-quantized")
        self.assertEqual(result["evaluationRepeats"], [result["lineage"][-2]["id"]] * 2)

    def test_synthetic_campaign_survives_finalization(self):
        fixtures = ROOT / "tests/fixtures/campaign_accounting"
        source = json.loads((fixtures / "model_carving.json").read_bytes())
        inventory = json.loads((fixtures / "source.json").read_bytes())
        helper = test_protocol_coverage.ProtocolCoverageTests()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            attempt, selected, coverage, excluded = helper.campaign_fixture(
                directory, protocol_content=canonical(source["frozenDesign"]).decode(),
                result_content=canonical(source["selectedResult"]).decode(),
                obligation_ids=[("dense", "control"), ("gated-no-removal", "control"),
                                ("carved", "primary"), ("smaller", "control"), ("follow-up", "secondary")])
            ids = test_campaign_accounting_example.CampaignAccountingExampleTests().reconcile_source_inventory(
                inventory, coverage, attempt, selected, excluded, directory)
            later = self.record_amendments(coverage)
            summary = json.dumps({"source": source, "inventory": inventory["inventory"], "roles": ids},
                                 sort_keys=True, separators=(",", ":"))
            report, final, _ = helper.finalize(
                directory, attempt, selected, coverage, "synthetic-carving", decision_summary=summary)
            data = final.read_bytes()
            self.assertEqual(verify_bytes(data)["scope"], "package-integrity-only")
            readout = inspect_coverage(data, expected_sha256=sha256(data))
            self.assertEqual(readout, report["coverage"])
            self.check_accounting(readout, source, inventory, coverage)
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                self.assertIn(summary.encode(), archive.read("evidence/scientific-decision.md"))
                self.assertEqual(sha256(archive.read(attempt_member(excluded))), excluded)
                parent = archive.read(f"evidence/finalization/{report['parentPackageSha256']}/parent-attempt-package.zip")
            self.assertEqual(parent, attempt.read_bytes())
            self.check_retained_evidence(parent, selected, coverage["resolutions"][2]["outputPath"], source)
            later["observedOutputs"][0]["attemptId"] = ids["excluded-measurement"]
            with self.assertRaisesRegex(PackageError, "exact evidence available"):
                helper.finalize(directory, attempt, selected, coverage, "invalid-carving",
                                decision_summary="Invalid substitution.")
            self.assertFalse((directory / "invalid-carving.zip").exists())


if __name__ == "__main__":
    unittest.main()
