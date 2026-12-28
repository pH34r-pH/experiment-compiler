import copy
import html
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from build_pages_site import build_site, render_catalog, render_detail

from experiment_compiler.catalog import resolve_article_reference
from experiment_compiler.core import PackageError, compile_package


class SiteProjectionTest(unittest.TestCase):
    def test_site_build_compiles_each_recipe_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "site"
            recipes = ROOT / "examples/linear-regression-v1"
            with patch("build_pages_site.compile_package", wraps=compile_package) as compile_once:
                self.assertEqual(build_site(destination, recipes), 1)
            self.assertEqual(compile_once.call_count, 1)

    def test_build_site_refuses_protected_destinations_before_removal(self):
        recipes = ROOT / "examples"
        for target in (ROOT, ROOT.parent, recipes):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "protected build destination"):
                build_site(target, recipes)

    def test_readable_result_keeps_protocol_execution_and_science_separate(self):
        record = {'id': 'mixed-example', 'title': 'An optimizer comparison',
                  'lifecycle': {'creativeWorkStatus': 'Draft', 'attemptCount': 1},
                  'executionAttempts': [{'actionStatus': 'https://schema.org/CompletedActionStatus'}],
                  'scientificInterpretation': [{'summary': 'Mixed: curve area favors A; endpoint favors B. No overall winner.'}],
                  'source': {'repository': 'owner/repo', 'commit': 'b' * 40},
                  'package': {'sha256': 'a' * 64, 'size': 123}}
        page = render_detail(record)
        summary = page.split('<section class="result-summary">')[1].split('</section>')[0]
        self.assertIn('Mixed: curve area favors A; endpoint favors B. No overall winner.', summary)
        self.assertNotIn('<details', summary)
        self.assertIn('Protocol: Draft', summary)
        self.assertIn('Execution: CompletedActionStatus', summary)
        self.assertIn('not scientific acceptance', summary)
        self.assertIn('verify ' + 'a' * 64 + '.zip --expected-sha256 ' + 'a' * 64, page)
        table = render_catalog([record])
        self.assertLess(table.index('class="catalog-links"'), table.index('data-label="Result / interpretation"'))
        self.assertNotIn('Eval MSE Not reported', table)
        record['scientificInterpretation'][0]['summary'] = '<script>untrusted</script>'
        self.assertNotIn('<script>untrusted</script>', render_detail(record))

    def test_catalog_schema_versions_exact_identity_and_optional_article_backlinks(self):
        schema = json.loads((ROOT / "site/data/experiments.schema.json").read_text())
        self.assertEqual(schema["properties"]["schemaVersion"]["const"], 2)
        experiment = schema["properties"]["experiments"]["items"]
        self.assertIn("detailUrl", experiment["required"])
        self.assertIn("backlinks", experiment["required"])
        self.assertIn("source", experiment["required"])
        self.assertIn("package", experiment["required"])
        family = experiment["properties"]["isPartOf"]
        self.assertEqual(family["required"], ["@id", "@type", "name"])
        self.assertFalse(family["additionalProperties"])
        self.assertEqual(family["properties"]["@type"]["const"], "CreativeWork")
        try:
            import jsonschema
        except ImportError:
            jsonschema = None
        if jsonschema is not None:
            jsonschema.validate({"@id": "https://experiments.tyharbin.com/#family-schema-test",
                                 "@type": "CreativeWork", "name": "Schema test"}, family)
            for invalid in (None, {"@id": "https://experiments.tyharbin.com/#family-schema-test",
                                   "@type": "Dataset", "name": "Schema test"},
                            {"@id": "https://evil.test/#family-schema-test",
                             "@type": "CreativeWork", "name": "Schema test"}):
                with self.subTest(invalid=invalid), self.assertRaises(jsonschema.ValidationError):
                    jsonschema.validate(invalid, family)

    def test_family_table_groups_by_exact_id_and_keeps_undeclared_records_separate(self):
        first_id = "https://experiments.tyharbin.com/#family-shared"
        second_id = "https://experiments.tyharbin.com/#family-other"
        same_label = "A <careful> family & record"
        base = {
            "profile": "compiled-experiment-v1",
            "source": {"repository": "owner/repo", "commit": "a" * 40},
            "package": {"sha256": "b" * 64, "size": 123},
            "detailUrl": "/experiments/record/",
        }
        records = [
            {**base, "id": "zeta", "title": "Zeta", "isPartOf": {"@id": first_id,
             "@type": "CreativeWork", "name": same_label}},
            {**base, "id": "alpha", "title": "Alpha", "isPartOf": {"@id": first_id,
             "@type": "CreativeWork", "name": same_label}},
            {**base, "id": "same-label-other-family", "title": "Other",
             "isPartOf": {"@id": second_id, "@type": "CreativeWork", "name": same_label}},
            {**base, "id": "unknown-one", "title": "Unknown one"},
            {**base, "id": "unknown-two", "title": "Unknown two"},
        ]
        table = render_catalog(records)
        self.assertEqual(table.count('<tbody class="catalog-group"'), 4)
        self.assertEqual(table.count(f'data-family-id="{first_id}"'), 1)
        self.assertEqual(table.count(f'data-family-id="{second_id}"'), 1)
        self.assertIn('id="family-shared"', table)
        self.assertIn('id="family-other"', table)
        self.assertEqual(table.count('Family not declared'), 2)
        self.assertLess(table.index('data-record-id="alpha"'), table.index('data-record-id="zeta"'))
        self.assertIn("A &lt;careful&gt; family &amp; record", table)
        self.assertNotIn("A <careful> family", table)
        self.assertIn(f"href=\"/packages/{'b' * 64}.zip\"", table)
        self.assertIn('href="/experiments/record/"', table)

    def test_catalog_search_index_uses_nfkc_lowercase_for_displayed_family_names(self):
        record = {
            "id": "family-normalization",
            "title": "Search normalization",
            "profile": "compiled-experiment-v1",
            "isPartOf": {
                "@id": "https://experiments.tyharbin.com/#family-normalization",
                "@type": "CreativeWork",
                "name": "Straße Café ＡＢＣ K",
            },
        }
        table = render_catalog([record])
        match = re.search(r'data-search="([^"]+)"', table)
        self.assertIsNotNone(match)
        search_index = html.unescape(match.group(1))
        self.assertIn("straße café abc k", search_index)
        self.assertNotIn("strasse café", search_index)

    def test_catalog_eval_mse_attributes_preserve_rationals_floats_and_missing_values(self):
        denominator = 10 ** 1000
        base = {"title": "MSE value", "profile": "compiled-experiment-v1"}
        records = [
            {**base, "id": "large-rational", "result": {"metrics": {"evalMse": {
                "numerator": denominator + 1, "denominator": denominator}}}},
            {**base, "id": "negative-rational", "result": {"metrics": {"evalMse": {
                "numerator": 1, "denominator": -2}}}},
            {**base, "id": "zero-rational", "result": {"metrics": {"evalMse": {
                "numerator": 0, "denominator": 7}}}},
            {**base, "id": "finite-float", "result": {"metrics": {"evalMse": 0.5}}},
            {**base, "id": "missing-mse"},
        ]
        table = render_catalog(records)
        self.assertIn(f'data-sort-eval-mse="{denominator + 1}/{denominator}"', table)
        self.assertIn('data-sort-eval-mse="1/-2"', table)
        self.assertIn('data-sort-eval-mse="0/7"', table)
        self.assertIn('data-sort-eval-mse="0.5"', table)
        self.assertIn('data-sort-eval-mse=""', table)

    def test_detail_page_escapes_source_text_and_keeps_digest_scoped_actions(self):
        digest = "a" * 64
        commit = "b" * 40
        page = render_detail({
            "id": "sample-experiment",
            "title": "A <careful> experiment",
            "hypothesis": "Signal & control",
            "question": "Which readout?",
            "method": "Frozen model",
            "profile": "compiled-experiment-v1",
            "source": {"repository": "owner/research", "commit": commit},
            "package": {"sha256": digest, "size": 1234},
            "backlinks": [{"title": "A reviewed article", "url": "https://tyharbin.com/articles/sample/",
                           "sourceCommit": commit}],
            "acceptance": {"passed": True},
        })
        self.assertIn("A &lt;careful&gt; experiment", page)
        self.assertNotIn("A <careful> experiment", page)
        self.assertIn(f"/packages/{digest}.zip", page)
        self.assertIn(commit, page)
        self.assertIn("https://tyharbin.com/articles/sample/", page)
        self.assertIn("Return to the compiled experiment catalog", page)
        self.assertIn('class="brand"', page)
        self.assertIn("TJHG <span>/ experiments</span>", page)
        self.assertIn('class="cross-site-link" href="https://tyharbin.com/research/"', page)
        self.assertIn('class="article-backlink"', page)
        self.assertIn("Read A reviewed article →", page)

    def test_detail_page_exposes_exact_protocol_when_summaries_are_absent(self):
        page = render_detail({
            "id": "real-protocol-shape", "title": "Illustrative study", "question": None,
            "method": None, "source": {"repository": "owner/research", "commit": "b" * 40},
            "protocol": {"record": "experiment/protocol.md", "text": "## Endpoints\n<script>alert(1)</script>"},
        })
        self.assertIn("Full authoritative protocol", page)
        self.assertIn("experiment/protocol.md", page)
        self.assertIn("## Endpoints\n&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("Not declared.", page)
        self.assertIn("completed execution does not establish scientific acceptance", page)
        self.assertIn("Interpretation is source-authored evidence, not approval", page)
        self.assertIn("Independent reproduction requires its own observed run and comparison", page)

    def test_unrelated_experiment_gets_no_inferred_article_link(self):
        page = render_detail({
            "id": "standalone-example",
            "title": "Standalone example",
            "source": {"repository": "owner/research", "commit": "b" * 40},
            "package": {"sha256": "a" * 64, "size": 12},
        })
        self.assertNotIn("Related research articles", page)
        self.assertNotIn("article-backlink", page)

    def contract_fixture(self):
        return json.loads((ROOT / "tests/fixtures/article-reference-v1.json").read_text())

    def test_exact_reference_fixture_matches_real_package_without_qualification(self):
        import tempfile
        fixture = self.contract_fixture()
        record = resolve_article_reference(fixture["projection"], fixture["compiled_experiment"])
        with tempfile.TemporaryDirectory() as directory:
            report = compile_package(ROOT / "examples/linear-regression-v1/experiment.json",
                                     Path(directory) / "package.zip")
        self.assertEqual(record["package"]["sha256"], report["packageSha256"])
        self.assertEqual(record["package"]["size"], report["packageSizeBytes"])
        for field in ("qualification", "publication", "independentlyReproducible"):
            self.assertNotIn(field, record)
        self.assertEqual(record["backlinks"], [])

    def test_article_relation_round_trip_preserves_package_and_ignores_title_revision(self):
        fixture = self.contract_fixture()
        record = fixture["projection"]["experiments"][0]
        original_package = copy.deepcopy(record["package"])
        with self.assertRaises(PackageError):
            resolve_article_reference(fixture["projection"], fixture["compiled_experiment"],
                                      article=fixture["article"])
        record["backlinks"].append(fixture["article"])
        revised_article = {**fixture["article"], "title": "Revised explanatory prose"}
        self.assertIs(resolve_article_reference(fixture["projection"], fixture["compiled_experiment"],
                                               article=revised_article), record)
        self.assertEqual(record["package"], original_package)
        for field, value in (("url", "https://tyharbin.com/articles/different/"),
                             ("sourceCommit", "d" * 40)):
            with self.subTest(field=field), self.assertRaises(PackageError):
                resolve_article_reference(fixture["projection"], fixture["compiled_experiment"],
                                          article={**fixture["article"], field: value})

    def test_exact_reference_negative_identity_contract(self):
        fixture = self.contract_fixture()
        projection, reference = fixture["projection"], fixture["compiled_experiment"]
        record = projection["experiments"][0]
        expected = {"sha256": record["package"]["sha256"], "profile": record["profile"],
                    "source": record["source"]}
        self.assertIs(resolve_article_reference(projection, {**reference, "expected": expected}), record)
        for ref in ("latest", "sample-latest-v1", "*", "unknown", "https://example.com/x"):
            with self.subTest(ref=ref), self.assertRaises(PackageError):
                resolve_article_reference(projection, {"ref": ref})
        for field, value in (("sha256", "e" * 64), ("profile", "compiled-experiment-lifecycle-v1"),
                             ("source", {**record["source"], "commit": "f" * 40}),
                             ("source", {"commit": record["source"]["commit"]})):
            with self.subTest(field=field, value=value), self.assertRaises(PackageError):
                resolve_article_reference(projection, {**reference, "expected": {field: value}})
        duplicate = copy.deepcopy(projection)
        duplicate["experiments"].append(copy.deepcopy(record))
        with self.assertRaises(PackageError):
            resolve_article_reference(duplicate, reference)
        for detail in ("/experiments/different/", "javascript:alert(1)"):
            malformed = copy.deepcopy(projection)
            malformed["experiments"][0]["detailUrl"] = detail
            with self.assertRaises(PackageError):
                resolve_article_reference(malformed, reference)

    def test_reference_schema_and_runtime_reject_adversarial_types(self):
        try:
            import jsonschema
        except ImportError:
            jsonschema = None
        fixture = self.contract_fixture()
        schema = json.loads((ROOT / "site/data/article-reference-v1.schema.json").read_text())
        invalid = [
            {"ref": 123},
            {**fixture["compiled_experiment"], "expected": {"sha256": int("1" * 64)}},
            {**fixture["compiled_experiment"], "expected": {"source": {
                "repository": "owner/repo", "commit": int("1" * 40)}}},
            {**fixture["compiled_experiment"], "expected": {"source": {
                "repository": "https://evil.test/repo", "commit": "a" * 40}}},
        ]
        for reference in invalid:
            with self.subTest(reference=reference):
                if jsonschema is not None:
                    with self.assertRaises(jsonschema.ValidationError):
                        jsonschema.validate(reference, schema)
                with self.assertRaises(PackageError):
                    resolve_article_reference(fixture["projection"], reference)
        for version in (2.0, True, "2", None):
            with self.subTest(version=version), self.assertRaises(PackageError):
                resolve_article_reference({**fixture["projection"], "schemaVersion": version},
                                          fixture["compiled_experiment"])

    def test_unsafe_backlinks_fail_resolution_and_rendering(self):
        fixture = self.contract_fixture()
        for url in ("javascript:alert(1)", "//tyharbin.com/articles/x/", "http://tyharbin.com/articles/x/",
                    "https://user@tyharbin.com/articles/x/", "https://tyharbin.com/articles/x/?q=1",
                    "https://tyharbin.com/articles/x/#fragment", "https://evil.test/articles/x/",
                    "https://tyharbin.com/artic\tles/x/", "https://tyharbin.com/articles/x/\n",
                    "\nhttps://tyharbin.com/articles/x/"):
            projection = copy.deepcopy(fixture["projection"])
            record = projection["experiments"][0]
            record["backlinks"] = [{**fixture["article"], "url": url}]
            with self.subTest(url=url):
                with self.assertRaises(PackageError):
                    resolve_article_reference(projection, fixture["compiled_experiment"])
                with self.assertRaises(PackageError):
                    render_detail(record)

    def test_falsey_malformed_backlinks_fail_resolution_and_rendering(self):
        fixture = self.contract_fixture()
        for backlinks in ({}, "", 0, False, None):
            record = copy.deepcopy(fixture["projection"]["experiments"][0])
            record["backlinks"] = backlinks
            projection = {**fixture["projection"], "experiments": [record]}
            with self.subTest(backlinks=backlinks):
                with self.assertRaises(PackageError):
                    resolve_article_reference(projection, fixture["compiled_experiment"])
                with self.assertRaises(PackageError):
                    render_detail(record)

    def test_projection_authority_must_match_public_contract(self):
        fixture = self.contract_fixture()
        for project in (None, {}, {"name": "Other compiler", "repository": "https://evil.test"},
                        {**fixture["projection"]["project"], "extra": True}):
            with self.subTest(project=project), self.assertRaises(PackageError):
                resolve_article_reference({**fixture["projection"], "project": project},
                                          fixture["compiled_experiment"])
        missing = copy.deepcopy(fixture["projection"])
        del missing["project"]
        with self.assertRaises(PackageError):
            resolve_article_reference(missing, fixture["compiled_experiment"])

    def test_compiler_style_uses_the_instrument_register_contract_and_controls(self):
        css = (ROOT / "site/assets/site.css").read_text(encoding="utf-8")
        tokens = (ROOT / "site/assets/tokens.css").read_text(encoding="utf-8")
        for token in ("--bg: #f4f9fd", "--ink: #041a2e", "--muted: #41617a",
                      "--line: rgba(8, 74, 122, 0.22)", "--accent: #006ce0", "--bg: #00070d",
                      "--accent: #29a7ff", "--header-h: 58px", "--content-max: 1180px"):
            self.assertIn(token, tokens)
        # The register palette has one owner; site.css must not redefine it for screens.
        screen_css = css.split("@media (prefers-contrast: more)")[0]
        for role in ("--bg:", "--ink:", "--muted:", "--line:", "--accent:"):
            self.assertNotIn(role, screen_css)
        for token in ("--glass-border:", "--gradient-y:"):
            self.assertIn(token, css)
        self.assertIn("height: var(--header-h)", css)
        self.assertIn("var(--content-max)", css)
        breakpoints = set(re.findall(r"@media \((?:max|min)-width: ([\d.]+)px\)", css))
        self.assertEqual({"599.98", "839.98", "1199.98", "1599.98"}, breakpoints)
        for page in ((ROOT / "site/index.html").read_text(encoding="utf-8"),
                     render_detail({"id": "themed", "title": "Themed"})):
            self.assertIn('data-register="instrument" data-theme="dark"', page)
            self.assertLess(page.index("assets/tokens.css"), page.index("assets/site.css"))
        self.assertIn("min-height: 44px", css)
        self.assertIn("min-height: 48px", css)
        self.assertIn("backdrop-filter: blur(18px)", css)
        self.assertIn("@font-face", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        self.assertIn("@media (forced-colors: active)", css)
        self.assertNotIn("repeating-linear-gradient", css)
        self.assertIn(".details > div, .details > details { min-width: 0;", css)
        self.assertIn(".details pre { min-width: 0; max-width: 100%;", css)
        self.assertIn(".detail-page summary, .details summary { min-height: 48px;", css)

        runtime = (ROOT / "site/assets/instrument.js").read_text(encoding="utf-8")
        self.assertIn('localStorage.getItem("experiment-theme")', runtime)
        self.assertIn('target.origin !== location.origin', runtime)
        self.assertIn("Cross-origin pages cannot share", runtime)

        catalog_runtime = (ROOT / "site/assets/site.js").read_text(encoding="utf-8")
        self.assertIn('querySelectorAll("tbody.catalog-group")', catalog_runtime)
        self.assertIn('dataset.search.includes(query)', catalog_runtime)
        self.assertIn('aria-sort', catalog_runtime)
        self.assertIn('within each family', catalog_runtime)
        self.assertIn("GENERATED_CATALOG", (ROOT / "site/index.html").read_text())
        builder = (ROOT / "scripts/build_pages_site.py").read_text(encoding="utf-8")
        self.assertIn("caption", builder)
        self.assertIn("scope=\"rowgroup\"", builder)
        self.assertIn("--parallax-y", css)
        self.assertIn(".catalog-table", css)
        self.assertIn(".table-scroll", css)
        index_html = (ROOT / "site/index.html").read_text(encoding="utf-8")
        self.assertIn('<link rel="canonical" href="https://experiments.tyharbin.com/">', index_html)
        self.assertIn('<link rel="alternate" type="application/json" href="/data/experiments.json"', index_html)

    def test_detail_page_canonical_and_archival_release_metadata(self):
        import shutil
        import tempfile
        archival = {
            "repository": "pH34r-pH/compiled-experiments",
            "releaseTag": "dsl-issue-152-v1.0.0",
            "releaseUrl": "https://github.com/pH34r-pH/compiled-experiments/releases/tag/dsl-issue-152-v1.0.0",
            "doi": "10.5281/zenodo.1234567",
            "zenodoRecordUrl": "https://zenodo.org/records/1234567",
        }
        base = {
            "id": "archived-study",
            "title": "Archived study",
            "profile": "compiled-experiment-v1",
            "source": {"repository": "owner/research", "commit": "b" * 40},
            "package": {"sha256": "a" * 64, "size": 123},
        }
        unarchived_page = render_detail(base)
        self.assertIn('<link rel="canonical" href="https://experiments.tyharbin.com/experiments/archived-study/">', unarchived_page)
        self.assertIn('<link rel="alternate" type="application/json" href="/data/experiments.json"', unarchived_page)
        self.assertIn("Not archived / no DOI declared.", unarchived_page)

        archived_page = render_detail({**base, "archivalRelease": archival})
        self.assertIn("pH34r-pH/compiled-experiments@dsl-issue-152-v1.0.0", archived_page)
        self.assertIn("https://doi.org/10.5281/zenodo.1234567", archived_page)
        self.assertIn("https://zenodo.org/records/1234567", archived_page)
        self.assertIn("citation/archive metadata only; not a lifecycle state", archived_page)

        for bad_archival in (
            {**archival, "releaseTag": "latest", "releaseUrl": "https://github.com/pH34r-pH/compiled-experiments/releases/tag/latest"},
            {**archival, "releaseTag": "v1-latest", "releaseUrl": "https://github.com/pH34r-pH/compiled-experiments/releases/tag/v1-latest"},
            {**archival, "repository": "evil/compiled-experiments"},
            {**archival, "releaseUrl": "https://github.com/pH34r-pH/compiled-experiments/releases/tag/other"},
            {**archival, "doi": "https://doi.org/10.5281/zenodo.1234567"},
            {**archival, "zenodoRecordUrl": "https://evil.test/records/123"},
            {**archival, "extra": True},
        ):
            with self.subTest(bad_archival=bad_archival), self.assertRaises(PackageError):
                render_detail({**base, "archivalRelease": bad_archival})

        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / "fixture"
            shutil.copytree(ROOT / "examples/linear-regression-v1", copied)
            recipe_path = copied / "experiment.json"
            original = compile_package(recipe_path, Path(directory) / "orig.zip")
            recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
            recipe["archivalRelease"] = archival
            recipe_path.write_text(json.dumps(recipe, indent=2), encoding="utf-8")
            with_archival = compile_package(recipe_path, Path(directory) / "archival.zip")
            self.assertEqual(original["packageSha256"], with_archival["packageSha256"])
            self.assertEqual(original["packageSizeBytes"], with_archival["packageSizeBytes"])


if __name__ == "__main__":
    unittest.main()
