"""AL-002 and AL-003. Distinguish byte integrity from retained evidence."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from experiment_compiler import catalog
from experiment_compiler.core import PackageError, canonical, compile_package, json_value, load_recipe, sha256

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
PLAN = "linear-regression-plan-v1"
PINNED = (
    ("linear-regression-v1", "evidence/expected-result.json"),
    ("linear-regression-podman-lifecycle-v1", "experiment/protocol.md"),
)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def copy(self, example=PLAN):
        path = Path(shutil.copytree(EXAMPLES / example, self.root / example)) / "experiment.json"
        return path, load_recipe(path)

    @staticmethod
    def member(path, recipe, name):
        item = next(item for item in recipe["members"] if item["path"] == name)
        return path.parent / item["source"], item

    def test_pinned_profiles_refuse_changed_sources(self):
        for example, name in PINNED:
            with self.subTest(example=example):
                path, recipe = self.copy(example)
                member, item = self.member(path, recipe, name)
                changed = b'{"different":true}\n' if name.endswith(".json") else b"changed\n"
                member.write_bytes(changed)
                with self.assertRaisesRegex(PackageError, "Source integrity mismatch"):
                    catalog.describe_recipe(path)
                for other in recipe["members"]:
                    if other["source"] == item["source"]:
                        other.update(sha256=sha256(changed), size=len(changed))
                path.write_bytes(canonical(recipe))
                with self.assertRaisesRegex(PackageError, "pinned compatibility target"):
                    catalog.describe_recipe(path)

    def test_pinned_projection_never_reopens_a_changed_source_after_verification(self):
        verified_build = catalog._verified_build
        for example, name in PINNED:
            with self.subTest(example=example):
                path, recipe = self.copy(example)
                member, _ = self.member(path, recipe, name)
                before = catalog.describe_recipe(path)

                @contextmanager
                def after_verification(*args, source=member):
                    with verified_build(*args) as built:
                        source.write_bytes(b'{"different":true}\n')
                        yield built

                with patch.object(catalog, "_verified_build", after_verification):
                    self.assertEqual(catalog.describe_recipe(path), before)

    def test_verified_legacy_results_preserve_source_authored_arrays(self):
        example, name = PINNED[0]
        path, recipe = self.copy(example)
        member, item = self.member(path, recipe, name)
        result = [{"run": 1, "outcome": "negative"}, {"run": 2, "outcome": "inconclusive"}]
        raw = canonical(result)
        member.write_bytes(raw)
        for other in recipe["members"]:
            if other["source"] == item["source"]:
                other.update(sha256=sha256(raw), size=len(raw))
        recipe.pop("expectedPackage")
        path.write_bytes(canonical(recipe))
        built = compile_package(path, self.root / "legacy.zip")
        recipe["expectedPackage"] = {"sha256": built["packageSha256"], "size": built["packageSizeBytes"]}
        path.write_bytes(canonical(recipe))
        self.assertEqual(catalog.describe_recipe(path)["result"], result)

    def test_unpinned_plan_needs_only_display_sources_and_never_reports_a_zip(self):
        path, recipe = self.copy()
        unused = next(item for item in recipe["members"] if item["path"] not in {
            "ro-crate-metadata.json", "experiment/README.md", "experiment/protocol.md", "dependency-closure.json"})
        (path.parent / unused["source"]).unlink()
        self.assertIsNone(catalog.describe_recipe(path)["package"])

    def pin_with_reference(self, reference, *, decision=False):
        path, recipe = self.copy()
        metadata, item = self.member(path, recipe, "ro-crate-metadata.json")
        crate = json_value(metadata.read_bytes())
        root = next(node for node in crate["@graph"] if node["@id"] == "./")
        node = {"@id": reference, "@type": "File"}
        if decision:
            node.update({"@type": ["File", "CreativeWork"], "name": "Scientific decision and interpretation"})
        else:
            root["hasPart"].append({"@id": reference})
        crate["@graph"].append(node)
        raw = canonical(crate)
        metadata.write_bytes(raw)
        item.update(sha256=sha256(raw), size=len(raw))
        path.write_bytes(canonical(recipe))
        built = compile_package(path, self.root / "plan.zip")
        self.assertEqual((built["status"], built["scope"]), ("integrity-verified", "package-integrity-only"))
        recipe["expectedPackage"] = {"sha256": built["packageSha256"], "size": built["packageSizeBytes"]}
        path.write_bytes(canonical(recipe))
        return path

    def test_inner_integrity_survives_missing_local_publication_member(self):
        path = self.pin_with_reference("evidence/absent.json")
        with self.assertRaisesRegex(PackageError, "local hasPart"):
            catalog.describe_recipe(path)

    def test_unretained_scientific_interpretation_is_not_projected(self):
        path = self.pin_with_reference("evidence/not-retained.md", decision=True)
        with self.assertRaisesRegex(PackageError, "scientific decision"):
            catalog.describe_recipe(path)

    def test_described_external_dependency_needs_no_network_or_package_member(self):
        path = self.pin_with_reference("https://example.org/external.bin")
        with patch("socket.socket", side_effect=AssertionError("unexpected network")):
            self.assertEqual(catalog.describe_recipe(path)["executionAttempts"], [])
