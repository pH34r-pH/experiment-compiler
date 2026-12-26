"""Synthetic ES accounting through lifecycle finalization and readback."""
import io
import json
import statistics
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from experiment_compiler.campaign_census import attempt_member
from experiment_compiler.core import PackageError, canonical, sha256, verify_bytes
from experiment_compiler.coverage import inspect_coverage
from experiment_compiler.revision import _read_parent_attempt
import test_protocol_coverage

ROOT = Path(__file__).resolve().parents[1]


class EvolutionStrategyAccountingTests(unittest.TestCase):
    def fixture(self, directory):
        source = json.loads((ROOT / "tests/fixtures/campaign_accounting/evolution_strategy.json").read_bytes())
        protocol_bytes = canonical(source["protocol"])
        result_bytes = canonical(source["selectedResult"])
        helper = test_protocol_coverage.ProtocolCoverageTests()
        attempt, selected_id, coverage, excluded_digest = helper.campaign_fixture(
            directory, protocol_content=protocol_bytes.decode(), result_content=result_bytes.decode(),
            obligation_ids=[("quality-endpoint", "primary"), ("confirmation-at-generation-3", "secondary"),
                            ("control-baseline", "control")],
        )
        initial_rows = coverage["campaign"]["inventory"]["issued"]
        excluded_id = initial_rows[1]["attemptId"]
        interrupted_id = initial_rows[3]["attemptId"]
        role_ids = {
            "candidate-root-failed": initial_rows[0]["attemptId"],
            "selected-measurement": selected_id,
            "measured-excluded": excluded_id,
            "interrupted": interrupted_id,
            "failed-other-seed": "synthetic-failed-es-seed-23",
            "failed-confirmation": "synthetic-failed-confirmation-es-seed-17",
        }

        _, selected_receipt, _ = _read_parent_attempt(attempt.read_bytes(), selected_id)
        _, excluded_receipt, _ = _read_parent_attempt(
            (directory / f"{excluded_digest}.zip").read_bytes(), excluded_id)
        selected_start = datetime.fromisoformat(selected_receipt["startedAt"])
        selected_end = datetime.fromisoformat(selected_receipt["endedAt"])
        excluded_start = datetime.fromisoformat(excluded_receipt["startedAt"])
        excluded_end = datetime.fromisoformat(excluded_receipt["endedAt"])
        self.assertLessEqual(selected_end, excluded_start)

        by_id = {row["attemptId"]: row for row in initial_rows}
        by_id[role_ids["candidate-root-failed"]].update(
            replicateId="es-seed-17", issuedAt=(selected_start - timedelta(seconds=2)).isoformat(), retryOf=None)
        by_id[selected_id].update(
            replicateId="es-seed-17", issuedAt=(selected_start - timedelta(seconds=1)).isoformat(),
            retryOf=role_ids["candidate-root-failed"])
        by_id[excluded_id].update(replicateId="control-seed-11", issuedAt=excluded_start.isoformat(), retryOf=None)
        by_id[interrupted_id].update(
            replicateId="control-seed-29", issuedAt=(selected_start - timedelta(seconds=1)).isoformat(), retryOf=None)
        by_id[role_ids["failed-other-seed"]] = {
            "attemptId": role_ids["failed-other-seed"], "replicateId": "es-seed-23",
            "issuedAt": (selected_start - timedelta(seconds=1)).isoformat(), "retryOf": None,
        }
        by_id[role_ids["failed-confirmation"]] = {
            "attemptId": role_ids["failed-confirmation"], "replicateId": "es-seed-17-confirmation",
            "issuedAt": (max(selected_end, excluded_end) + timedelta(seconds=1)).isoformat(),
            "retryOf": None,
        }
        source_attempts = source["campaignAttempts"]
        inventory = coverage["campaign"]["inventory"]
        inventory["issued"] = [by_id[role_ids[row["role"]]] for row in source_attempts]
        coverage["campaign"]["outcomes"].extend((
            {"attemptId": role_ids["failed-other-seed"], "status": "failed", "packageSha256": None,
             "reason": "Synthetic source recorded a failed attempt with no retained result package."},
            {"attemptId": role_ids["failed-confirmation"], "status": "failed", "packageSha256": None,
             "reason": "Synthetic confirmation failed after the selected checkpoint remained retained."},
        ))
        coverage["campaign"]["inventorySha256"] = sha256(canonical(inventory))
        coverage["resolutions"][0]["finding"] = "Selected checkpoint passes both synthetic margins."
        coverage["resolutions"][2] = {
            "id": "control-baseline", "status": "omitted",
            "reason": "One control was interrupted. The diagnostic alone is insufficient for comparison.",
        }
        coverage["resolutions"][1] = {
            "id": "confirmation-at-generation-3", "status": "omitted",
            "reason": "The frozen generation-3 confirmation endpoint has no observed output.",
        }
        return source, helper, attempt, selected_id, excluded_digest, role_ids, coverage, protocol_bytes, result_bytes

    def assert_nested_bytes(self, parent_bytes, attempt_id, protocol_bytes, result_bytes):
        _, receipt, _ = _read_parent_attempt(parent_bytes, attempt_id)
        with zipfile.ZipFile(io.BytesIO(parent_bytes)) as archive:
            plan_path = receipt["planPackageArchive"]["@id"]
            plan_bytes = archive.read(plan_path)
            self.assertEqual(sha256(plan_bytes), receipt["planPackageSha256"])
            with zipfile.ZipFile(io.BytesIO(plan_bytes)) as plan:
                self.assertEqual(plan.read("experiment/protocol.md"), protocol_bytes)
            result_paths = [name for name in archive.namelist() if name.endswith("/result.json")]
            self.assertEqual(len(result_paths), 1)
            self.assertEqual(archive.read(result_paths[0]), result_bytes)

    def check_selection_and_shards(self, source):
        protocol = source["protocol"]
        result = source["selectedResult"]
        self.assertEqual(protocol["eligibleCheckpoint"]["checkpointId"], result["checkpointId"])
        self.assertEqual(protocol["eligibleCheckpoint"]["candidateId"], result["candidateId"])
        item_ids = protocol["aggregate"]["itemIds"]
        self.assertEqual(len(item_ids), protocol["aggregate"]["itemCount"])
        flattened = []
        for declared, observed in zip(protocol["aggregate"]["shardSlices"], result["aggregateInputs"], strict=True):
            expected_ids = item_ids[declared["start"]:declared["stop"]]
            observed_ids = [item["itemId"] for item in observed["items"]]
            self.assertEqual((observed["shardId"], observed_ids), (declared["shardId"], expected_ids))
            flattened.extend(observed_ids)
        self.assertEqual(flattened, item_ids)
        item_values = [item for shard in result["aggregateInputs"] for item in shard["items"]]
        self.assertEqual(len(item_values), protocol["aggregate"]["itemCount"])
        mean_quality = statistics.fmean(item["quality"] for item in item_values)
        max_regression = max(item["regressionIncrease"] for item in item_values)
        self.assertAlmostEqual(mean_quality, result["syntheticAggregate"]["meanQuality"])
        self.assertEqual(max_regression, result["syntheticAggregate"]["maximumRegressionIncrease"])
        self.assertGreaterEqual(mean_quality, protocol["qualityMargin"]["minimum"])
        self.assertLessEqual(max_regression, protocol["regressionMargin"]["maximum"])

        source_attempts = source["campaignAttempts"]
        seed_ids = {row["seedId"] for row in source_attempts}
        candidate_shards = {(row["candidateId"], shard) for row in source_attempts for shard in row["shardIds"]}
        self.assertEqual(seed_ids, {row["seedId"] for row in protocol["optimizationSeeds"]})
        self.assertEqual(len(seed_ids), 4)
        self.assertTrue(result["qualityMarginPassed"] and result["regressionMarginPassed"])
        self.assertEqual(len(item_values), result["syntheticAggregate"]["itemCount"])
        self.assertEqual(len(candidate_shards), 5)
        selected_candidate = protocol["eligibleCheckpoint"]["candidateId"]
        self.assertEqual({shard for candidate, shard in candidate_shards if candidate == selected_candidate},
                         {"shard-0", "shard-1"})

    def test_selected_checkpoint_and_two_shards_survive_finalization_readback(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (source, helper, attempt, selected_id, excluded_digest, role_ids, coverage,
             protocol_bytes, result_bytes) = self.fixture(directory)
            self.assert_nested_bytes(attempt.read_bytes(), selected_id, protocol_bytes, result_bytes)

            self.check_selection_and_shards(source)
            source_attempts = source["campaignAttempts"]
            result = source["selectedResult"]
            campaign_text = json.dumps(source_attempts, sort_keys=True, separators=(",", ":"))
            mapping_text = json.dumps(role_ids, sort_keys=True, separators=(",", ":"))
            decision_summary = (
                f"Synthetic selection; frozenProtocolSha256={sha256(protocol_bytes)}; "
                f"selectedResultSha256={sha256(result_bytes)}; sourceCampaignAttempts={campaign_text}; "
                f"roleToAttempt={mapping_text}; selectedCheckpoint={result['checkpointId']}."
            )
            report, finalized, _ = helper.finalize(
                directory, attempt, selected_id, coverage, "synthetic-es-accounting",
                decision_summary=decision_summary)
            final_bytes = finalized.read_bytes()
            self.assertEqual(verify_bytes(final_bytes)["scope"], "package-integrity-only")
            readout = inspect_coverage(final_bytes, expected_sha256=sha256(final_bytes))
            self.assertEqual(readout, report["coverage"])
            campaign = readout["campaign"]
            self.assertEqual(campaign["campaignDenominator"], 6)
            self.assertEqual(campaign["recordedIssuedAttempts"], 6)
            self.assertEqual(campaign["recordedReplicates"], 5)
            self.assertEqual(campaign["recordedRetries"], 1)
            self.assertEqual([row["status"] for row in campaign["attempts"]],
                             [row["status"] for row in source_attempts])
            attempts_by_id = {row["attemptId"]: row for row in campaign["attempts"]}
            for source_attempt in source_attempts:
                attempt_id = role_ids[source_attempt["role"]]
                readback_attempt = attempts_by_id[attempt_id]
                expected_parent = role_ids[source_attempt["retryOf"]] if source_attempt["retryOf"] else None
                self.assertEqual(readback_attempt["replicateId"], source_attempt["replicateId"])
                self.assertEqual(readback_attempt["retryOf"], expected_parent)
            primary, confirmation, baseline, diagnostic = readout["obligations"]
            self.assertIn("passes both", primary["finding"])
            self.assertEqual([confirmation["status"], baseline["status"]], ["omitted", "omitted"])
            self.assertEqual(diagnostic["attemptId"], role_ids["measured-excluded"])
            self.assertEqual(attempts_by_id[role_ids["failed-confirmation"]]["status"], "failed")
            self.assertFalse(readout["sourceReportedObservedAsPlanned"])
            self.assertEqual(readout["scientificInterpretation"], "source-owned")

            with zipfile.ZipFile(io.BytesIO(final_bytes)) as archive:
                decision = archive.read("evidence/scientific-decision.md").decode()
                self.assertIn(f"frozenProtocolSha256={sha256(protocol_bytes)}", decision)
                self.assertIn(f"selectedResultSha256={sha256(result_bytes)}", decision)
                self.assertIn(f"sourceCampaignAttempts={campaign_text}", decision)
                self.assertIn(f"roleToAttempt={mapping_text}", decision)
                self.assertEqual(sha256(archive.read(attempt_member(excluded_digest))), excluded_digest)
                parent_path = f"evidence/finalization/{sha256(attempt.read_bytes())}/parent-attempt-package.zip"
                nested_parent = archive.read(parent_path)
                self.assertEqual(nested_parent, attempt.read_bytes())
            self.assert_nested_bytes(nested_parent, selected_id, protocol_bytes, result_bytes)

    def test_cross_seed_retry_substitution_is_rejected_before_finalization(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (_, helper, attempt, selected_id, _, role_ids, coverage, _, _) = self.fixture(directory)
            retry_id = role_ids["selected-measurement"]
            retry = next(row for row in coverage["campaign"]["inventory"]["issued"]
                         if row["attemptId"] == retry_id)
            retry["replicateId"] = "control-seed-11"
            coverage["campaign"]["inventorySha256"] = sha256(canonical(coverage["campaign"]["inventory"]))
            with self.assertRaisesRegex(PackageError, "same replicate"):
                helper.finalize(directory, attempt, selected_id, coverage, "bad-es-accounting")
            self.assertFalse((directory / "bad-es-accounting.zip").exists())


if __name__ == "__main__":
    unittest.main()
