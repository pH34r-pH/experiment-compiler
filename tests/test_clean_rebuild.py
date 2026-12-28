"""Clean source reconstruction and native signature-verifier boundary tests."""
import hashlib
import io
import json
import os
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from experiment_compiler.attestation import verify_attestation
from experiment_compiler.clean_rebuild import clean_rebuild
from experiment_compiler.core import PackageError, compile_package

ROOT = Path(__file__).resolve().parents[1]


class CleanRebuildTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.package = self.root / "candidate.zip"
        self.digest = compile_package(ROOT / "examples/issue-164/experiment.json", self.package)["packageSha256"]
        self.commit = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()

    @unittest.skipUnless(os.name == "posix", "exact-source reconstruction uses the POSIX system Git path")
    def test_exact_committed_source_rebuilds_without_package_execution(self):
        report = clean_rebuild(ROOT, self.commit, "examples/issue-164/experiment.json", self.package, self.digest)
        self.assertEqual(report["builderSourceCommit"], self.commit)
        self.assertEqual(report["packageSha256"], self.digest)
        self.assertEqual(report["scientificReproduction"], "not-run")
        self.assertFalse(report["publicationAuthorized"])
        with self.assertRaisesRegex(PackageError, "differs"):
            clean_rebuild(ROOT, self.commit, "examples/linear-regression-v1/experiment.json", self.package, self.digest)

    @unittest.skipUnless(os.name == "posix", "exact-source reconstruction uses the POSIX system Git path")
    def test_wrong_source_or_candidate_identity_fails_before_promotion(self):
        tree = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD^{tree}"], text=True).strip()
        for commit, digest in (("main", self.digest), (self.commit, "0" * 64), (tree, self.digest)):
            with self.assertRaises(PackageError):
                clean_rebuild(ROOT, commit, "examples/issue-164/experiment.json", self.package, digest)

    @unittest.skipUnless(os.name == "posix", "exact-source reconstruction uses the POSIX system Git path")
    def test_path_git_shim_and_caller_git_config_cannot_replace_the_source_archive(self):
        git = shutil.which("git", path=os.defpath)
        repository = self.root / "source-clone"
        subprocess.run([git, "clone", "--quiet", "--shared", "--no-checkout", str(ROOT), str(repository)], check=True)
        marker = self.root / "shim-executed"
        shim_directory = self.root / "shim"
        shim_directory.mkdir()
        shim = shim_directory / "git"
        shim.write_text("#!/bin/sh\nprintf attacked > " + shlex.quote(str(marker)) + "\nexit 1\n")
        shim.chmod(0o755)
        subprocess.run([git, "-C", str(repository), "config", "tar.tar.command", str(shim)], check=True)
        # Even malformed local config must remain outside the source-reconstruction boundary.
        with (repository / ".git/config").open("a") as stream:
            stream.write("\n[unterminated\n")
        poison = {"PATH": str(shim_directory), "GIT_CONFIG_GLOBAL": str(self.root / "not-a-config"),
                  "GIT_DIR": str(self.root / "not-a-git-directory"), "GIT_CONFIG_PARAMETERS": "not valid config"}
        with patch.dict(os.environ, poison):
            receipt = clean_rebuild(repository, self.commit, "examples/issue-164/experiment.json", self.package, self.digest)
        self.assertFalse(marker.exists())
        self.assertEqual(receipt["packageSha256"], self.digest)

    @unittest.skipUnless(os.name == "posix", "exact-source reconstruction uses the POSIX system Git path")
    def test_missing_and_export_ignored_compiler_cannot_fall_back_to_installed_code(self):
        git = shutil.which("git", path=os.defpath)
        for mode in ("missing", "export-ignore"):
            with self.subTest(mode=mode):
                source = self.root / mode
                source.mkdir()
                subprocess.run([git, "init", "--quiet", str(source)], check=True)
                (source / "README.md").write_text("Selected source fixture\n")
                if mode == "export-ignore":
                    package = source / "experiment_compiler"
                    package.mkdir()
                    (package / "__init__.py").write_text("")
                    (package / "core.py").write_text("raise RuntimeError('must not execute')\n")
                    (source / ".gitattributes").write_text("experiment_compiler export-ignore\n")
                subprocess.run([git, "-C", str(source), "add", "."], check=True)
                subprocess.run([git, "-C", str(source), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                "commit", "--quiet", "-m", "Fixture"], check=True)
                commit = subprocess.check_output([git, "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
                with patch("experiment_compiler.clean_rebuild.subprocess.run", wraps=subprocess.run) as run, \
                        self.assertRaisesRegex(PackageError, "omits the compiler module"):
                    clean_rebuild(source, commit, "unused.json", self.package, self.digest)
                self.assertFalse(any(call.args[0][0] == sys.executable for call in run.call_args_list))

    def test_attestation_json_cannot_substitute_for_native_verification(self):
        output = self.root / "verification.json"
        arguments = {"repository": "pH34r-pH/experiment-compiler", "source_commit": self.commit,
            "signer_workflow": "pH34r-pH/experiment-compiler/.github/workflows/lifecycle.yml", "output": output}
        verifier = self.root / "gh"
        verifier.write_text("synthetic verifier path; subprocess is rejected")
        with patch("experiment_compiler.attestation.GH_EXECUTABLE", verifier), \
                patch("experiment_compiler.attestation.subprocess.run", side_effect=subprocess.CalledProcessError(1, ["gh"])) as run, \
                self.assertRaisesRegex(PackageError, "verification failed"):
            verify_attestation(self.package, self.digest, **arguments)
        failure = json.loads(output.read_bytes())
        self.assertEqual(failure["scope"], "build-provenance-verification")
        self.assertEqual(failure["status"], "failed")
        self.assertEqual(failure["reason"], "native-verification-failed")
        self.assertFalse(failure["publicationAuthorized"])
        self.assertNotIn("verification", failure)
        command = run.call_args.args[0]
        for flag in ("--source-digest", "--source-ref", "--signer-workflow", "--signer-digest", "--deny-self-hosted-runners"):
            self.assertIn(flag, command)

    def test_native_verifier_success_is_retained_as_non_authorizing_provenance(self):
        output = self.root / "verified.json"
        verifier = self.root / "gh"
        verifier.write_bytes(b"synthetic gh verifier")
        verified = [{"fixture": "native verifier success"}]
        completed = subprocess.CompletedProcess([str(verifier)], 0, stdout=json.dumps(verified).encode())
        arguments = {"repository": "pH34r-pH/experiment-compiler", "source_commit": self.commit,
            "signer_workflow": "pH34r-pH/experiment-compiler/.github/workflows/lifecycle.yml", "output": output}
        with patch("experiment_compiler.attestation.GH_EXECUTABLE", verifier), \
                patch("experiment_compiler.attestation.subprocess.run", return_value=completed) as run:
            result = verify_attestation(self.package, self.digest, **arguments)
        receipt = json.loads(output.read_bytes())
        self.assertEqual(result, {"status": "signature-verified", "packageSha256": self.digest,
                                  "publicationAuthorized": False})
        self.assertEqual(receipt["scope"], "verified-build-provenance")
        self.assertEqual(receipt["packageSha256"], self.digest)
        self.assertEqual(receipt["builderSourceCommit"], self.commit)
        self.assertEqual(receipt["signerWorkflow"], arguments["signer_workflow"])
        self.assertEqual(receipt["verification"], verified)
        self.assertFalse(receipt["publicationAuthorized"])
        self.assertEqual(receipt["verifierSha256"], hashlib.sha256(verifier.read_bytes()).hexdigest())
        run.assert_called_once()

    def test_candidate_and_verifier_must_still_match_after_native_verification(self):
        package = self.package.read_bytes()
        verifier = self.root / "gh"
        for name, path in (("candidate", self.package), ("verifier", verifier)):
            for action in ("replace", "remove"):
                with self.subTest(name=name, action=action):
                    self.package.write_bytes(package)
                    verifier.write_bytes(b"synthetic gh verifier")
                    self._assert_change_rejected(verifier, name, path, action)

    def _assert_change_rejected(self, verifier, name, path, action):
        output = self.root / f"{name}-{action}.json"

        def change_input(command, **kwargs):
            if action == "remove":
                path.unlink()
            else:
                path.write_bytes(b"replaced during verification")
            return subprocess.CompletedProcess(command, 0, stdout=b'[{"fixture":"verified"}]')

        with patch("experiment_compiler.attestation.GH_EXECUTABLE", verifier), \
                patch("experiment_compiler.attestation.subprocess.run", side_effect=change_input), \
                self.assertRaisesRegex(PackageError, name.capitalize() + " changed"):
            verify_attestation(self.package, self.digest, repository="pH34r-pH/experiment-compiler",
                source_commit=self.commit, signer_workflow="pH34r-pH/experiment-compiler/.github/workflows/lifecycle.yml",
                output=output)
        receipt = json.loads(output.read_bytes())
        self.assertEqual(receipt["scope"], "build-provenance-verification")
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["reason"], name + "-changed")
        self.assertEqual(receipt["packageSha256"], self.digest)
        self.assertEqual(receipt["builderSourceCommit"], self.commit)
        self.assertFalse(receipt["publicationAuthorized"])
        self.assertNotIn("verification", receipt)

    def test_empty_or_malformed_native_results_cannot_confirm_provenance(self):
        verifier = self.root / "gh"
        verifier.write_bytes(b"fixture")
        for index, data in enumerate((b"[]", b"{}", b"[null]", b"[{}]", b'[{"ok":true},false]', b"{")):
            output = self.root / f"malformed-{index}.json"
            reply = subprocess.CompletedProcess([str(verifier)], 0, stdout=data)
            with self.subTest(data=data), patch("experiment_compiler.attestation.GH_EXECUTABLE", verifier), \
                    patch("experiment_compiler.attestation.subprocess.run", return_value=reply), \
                    self.assertRaisesRegex(PackageError, "verification failed"):
                verify_attestation(self.package, self.digest, repository="pH34r-pH/experiment-compiler",
                    source_commit=self.commit, signer_workflow="pH34r-pH/experiment-compiler/.github/workflows/lifecycle.yml",
                    output=output)
            result = json.loads(output.read_bytes())
            self.assertEqual(result["reason"], "native-verification-failed")
            self.assertFalse(result["publicationAuthorized"])
            self.assertNotIn("verification", result)

    def test_poisoned_gh_host_home_and_config_cannot_redefine_verification_context(self):
        verifier = self.root / "gh"
        verifier.write_text("synthetic verifier path; process is inspected and rejected")
        poisoned = self.root / "poisoned-config"
        poisoned.mkdir()
        (poisoned / "hosts.yml").write_text("evil.invalid: {git_protocol: ssh, oauth_token: fixture-token}\n")
        environment = {"GH_HOST": "evil.invalid", "GH_CONFIG_DIR": str(poisoned), "HOME": str(poisoned),
            "GH_TOKEN": "fixture-job-token", "GH_ENTERPRISE_TOKEN": "fixture-enterprise-token", "GH_DEBUG": "api"}

        def reject(command, **kwargs):
            actual = kwargs["env"]
            self.assertEqual(actual["GH_HOST"], "github.com")
            self.assertEqual(command[command.index("--hostname") + 1], "github.com")
            self.assertEqual(actual["GH_TOKEN"], "fixture-job-token")
            self.assertNotIn("GH_ENTERPRISE_TOKEN", actual)
            self.assertNotIn("GH_DEBUG", actual)
            self.assertNotEqual(actual["HOME"], str(poisoned))
            self.assertEqual(list(Path(actual["GH_CONFIG_DIR"]).iterdir()), [])
            raise subprocess.CalledProcessError(1, command, stderr=b"fixture-job-token /private/verifier")

        with patch.dict(os.environ, environment), patch("experiment_compiler.attestation.GH_EXECUTABLE", verifier), \
                patch("experiment_compiler.attestation.subprocess.run", side_effect=reject), \
                self.assertRaises(PackageError) as wrapped, self.assertLogs(
                    "experiment_compiler.attestation", level="WARNING"
                ) as diagnostics:
            verify_attestation(self.package, self.digest, repository="pH34r-pH/experiment-compiler",
                source_commit=self.commit, signer_workflow="pH34r-pH/experiment-compiler/.github/workflows/lifecycle.yml",
                output=self.root / "rejected.json")
        self.assertIsInstance(wrapped.exception.__cause__, subprocess.CalledProcessError)
        self.assertEqual(len(diagnostics.output), 1)
        rendered = diagnostics.output[0]
        self.assertIn("phase=native-verifier attempt_id=unavailable package_sha256=" + self.digest, rendered)
        self.assertIn("exception=CalledProcessError", rendered)
        self.assertNotIn("fixture-job-token", rendered)
        self.assertNotIn("/private/verifier", rendered)
        self.assertNotIn(str(self.package), rendered)


class CleanRebuildHandoffTests(unittest.TestCase):
    """Exercise both sides of the clean-rebuild handoff without signing or publishing."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.recipe = ROOT / "examples/issue-164/experiment.json"
        self.package = self.root / "candidate.zip"
        self.report = compile_package(self.recipe, self.package)
        self.digest = self.report["packageSha256"]
        self.commit = "a" * 40

    def rebuild(self, output, *, change_source=None):
        def archive(repository, commit, source):
            for original in (self.recipe, ROOT / "experiment_compiler/core.py"):
                target = source / original.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(original, target)
            return {"method": "synthetic fixture"}

        def build(command, **kwargs):
            if change_source:
                archived = Path(command[-3]) / change_source
                archived.write_bytes(b"changed after extraction")
            if output is not None:
                Path(command[-1]).write_bytes(output)
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(self.report).encode())

        with patch("experiment_compiler.clean_rebuild._source_tree", side_effect=archive), \
                patch("experiment_compiler.clean_rebuild.subprocess.run", side_effect=build):
            return clean_rebuild(ROOT, self.commit, self.recipe.relative_to(ROOT).as_posix(), self.package, self.digest)

    def test_child_report_requires_the_actual_rebuilt_bytes_and_recipe(self):
        original = self.package.read_bytes()
        for output in (None, original[:-1] + bytes([original[-1] ^ 1])):
            with self.subTest(missing=output is None), self.assertRaises(PackageError):
                self.rebuild(output)
        with self.assertRaisesRegex(PackageError, "compiler"):
            self.rebuild(original, change_source="experiment_compiler/core.py")
        with self.assertRaisesRegex(PackageError, "recipe"):
            self.rebuild(original, change_source=self.recipe.relative_to(ROOT))
        self.report["build"]["recipeSha256"] = "0" * 64
        with self.assertRaises(PackageError):
            self.rebuild(original)

    def test_publication_requires_the_matching_clean_rebuild_receipt(self):
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import verify_publication_attestations as publication

        receipt = self.rebuild(self.package.read_bytes())
        path = self.root / (self.digest + ".clean-rebuild.json")
        candidate = (self.recipe, self.package, self.digest)
        args = ["verify", "--site", str(self.root), "--source-commit", self.commit, "--output", str(self.root)]
        with patch.object(sys, "argv", args), patch.dict(os.environ, {"GITHUB_REPOSITORY": "fixture/compiler"}, clear=True), \
                patch.object(publication, "publication_candidates", return_value=[candidate]), \
                patch.object(publication.subprocess, "run") as verify:
            for change in ({"schemaVersion": True}, {"scope": "other"}, {"status": "failed"},
                           {"builderSourceCommit": "b" * 40}, {"recipe": "examples/other/experiment.json"},
                           {"recipeSha256": "0" * 64}, {"compilerModuleSha256": "0" * 64},
                           {"packageSha256": "0" * 64}, {"packageSizeBytes": 0},
                           {"scientificReproduction": "verified"}, {"publicationAuthorized": True},
                           {"environment": None}, {"environment": {**receipt["environment"], "recipeSha256": "0" * 64}}):
                with self.subTest(change=change):
                    path.write_text(json.dumps({**receipt, **change}))
                    with self.assertRaises(PackageError):
                        publication.main()
            verify.assert_not_called()
            path.write_text(json.dumps(receipt))
            self.assertEqual(publication.main(), 0)
            verify.assert_called_once()

    def _publication_component(self, command, *, env, check):
        self.assertTrue(check)
        self.assertEqual(command, [sys.executable, str(ROOT / "scripts/lifecycle_component.py"), "publication"])
        output = self.root / (self.digest + ".attestation.json")
        self.assertEqual(json.loads(env["COMPONENT_PARAMETERS"]), {
            "package": str(self.package), "expected-sha256": self.digest, "repository": "fixture/compiler",
            "source-commit": self.commit, "signer-workflow": "fixture/compiler/.github/workflows/lifecycle.yml",
            "output": str(output),
        })
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", command[1:]), \
                patch.object(sys, "path", sys.path.copy()), \
                patch("experiment_compiler.attestation.GH_EXECUTABLE", self.verifier), \
                patch("experiment_compiler.attestation.subprocess.run", side_effect=self._native_result) as native, \
                redirect_stdout(stdout), redirect_stderr(stderr), self.assertRaises(SystemExit) as stopped:
            runpy.run_path(command[1], run_name="__main__")
        native.assert_called_once()
        if stopped.exception.code:
            raise subprocess.CalledProcessError(stopped.exception.code, command, stderr=stderr.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(json.loads(stdout.getvalue()), {"status": "signature-verified",
                         "packageSha256": self.digest, "publicationAuthorized": False})
        return subprocess.CompletedProcess(command, 0)

    def test_publication_rejects_evidence_changed_during_signature_verification(self):
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import verify_publication_attestations as publication

        receipt = self.rebuild(self.package.read_bytes())
        path = self.root / (self.digest + ".clean-rebuild.json")
        args = ["verify", "--site", str(self.root), "--source-commit", self.commit, "--output", str(self.root)]
        candidate = self.recipe, self.package, self.digest
        for replacement in (json.dumps({**receipt, "status": "failed"}), json.dumps(receipt) + " "):
            with self.subTest(replacement=replacement[-10:]):
                path.write_text(json.dumps(receipt))
                def change_evidence(*args, replacement=replacement, **kwargs):
                    path.write_text(replacement)
                    return subprocess.CompletedProcess(args[0], 0)
                with patch.object(sys, "argv", args), patch.dict(os.environ, {"GITHUB_REPOSITORY": "fixture/compiler"}), \
                        patch.object(publication, "publication_candidates", return_value=[candidate]), \
                        patch.object(publication.subprocess, "run", side_effect=change_evidence), \
                        self.assertRaisesRegex(PackageError, "evidence changed"):
                    publication.main()

    def test_publication_rejects_candidate_changed_after_component_returns(self):
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import verify_publication_attestations as publication

        receipt = self.rebuild(self.package.read_bytes())
        (self.root / (self.digest + ".clean-rebuild.json")).write_text(json.dumps(receipt))
        args = ["verify", "--site", str(self.root), "--source-commit", self.commit, "--output", str(self.root)]
        def change_candidate(*args, **kwargs):
            data = self.package.read_bytes()
            self.package.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
            return subprocess.CompletedProcess(args[0], 0)
        with patch.object(sys, "argv", args), patch.dict(os.environ, {"GITHUB_REPOSITORY": "fixture/compiler"}), \
                patch.object(publication, "publication_candidates", return_value=[(self.recipe, self.package, self.digest)]), \
                patch.object(publication.subprocess, "run", side_effect=change_candidate), \
                self.assertRaisesRegex(PackageError, "candidate changed"):
            publication.main()

    def _native_result(self, command, **kwargs):
        self.assertEqual(command[:4], [str(self.verifier), "attestation", "verify", str(self.package.resolve())])
        for option, value in (("--repo", "fixture/compiler"), ("--source-digest", self.commit),
                              ("--source-ref", "refs/heads/main"), ("--signer-digest", self.commit),
                              ("--signer-workflow", "fixture/compiler/.github/workflows/lifecycle.yml")):
            self.assertEqual(command[command.index(option) + 1], value)
        self.assertTrue(kwargs["check"])
        return subprocess.CompletedProcess(command, 0, stdout=self.verification)

    def _publish_check(self):
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import verify_publication_attestations as publication

        self.verifier = self.root / "gh-fixture"
        self.verifier.write_bytes(b"synthetic verifier identity bytes")
        receipt = self.rebuild(self.package.read_bytes())
        (self.root / (self.digest + ".clean-rebuild.json")).write_text(json.dumps(receipt))
        args = ["verify", "--site", str(self.root), "--source-commit", self.commit, "--output", str(self.root)]
        candidate = self.recipe, self.package, self.digest
        with patch.object(sys, "argv", args), patch.dict(os.environ, {"GITHUB_REPOSITORY": "fixture/compiler"}, clear=True), \
                patch.object(publication, "publication_candidates", return_value=[candidate]), \
                patch.object(publication.subprocess, "run", side_effect=self._publication_component) as child:
            self.assertEqual(publication.main(), 0)
        child.assert_called_once()

    def test_clean_rebuild_through_publication_component_binds_the_verified_candidate(self):
        self.verification = b'[{"fixture":"synthetic native verification result"}]'
        self._publish_check()
        receipt = json.loads((self.root / (self.digest + ".attestation.json")).read_bytes())
        self.assertEqual(receipt["verification"], json.loads(self.verification))
        self.assertEqual(receipt["signerWorkflow"], "fixture/compiler/.github/workflows/lifecycle.yml")
        self.assertEqual(receipt["verifierSha256"], hashlib.sha256(self.verifier.read_bytes()).hexdigest())
        self.assertFalse(receipt["publicationAuthorized"])

    def test_component_failure_stops_the_caller_and_retains_the_failed_verification(self):
        self.verification = b'[null]'
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self._publish_check()
        self.assertEqual(failure.exception.returncode, 1)
        self.assertIn("Lifecycle component rejected", failure.exception.stderr)
        receipt = json.loads((self.root / (self.digest + ".attestation.json")).read_bytes())
        self.assertEqual(receipt["reason"], "native-verification-failed")
        self.assertFalse(receipt["publicationAuthorized"])
        self.assertNotIn("verification", receipt)
