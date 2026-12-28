#!/usr/bin/env python3
"""Invoke the reusable publication verifier after clean build and OIDC signing."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from check_clean_rebuilds import publication_candidates

from experiment_compiler.core import PackageError, bounded_read, json_value, sha256_file


def _check_clean_rebuild(clean, commit, recipe, package, digest):
    expected = {
        "schemaVersion": 1, "scope": "exact-source-clean-rebuild", "status": "verified",
        "builderSourceCommit": commit, "recipe": recipe.relative_to(ROOT).as_posix(),
        "recipeSha256": sha256_file(recipe), "compilerModuleSha256": sha256_file(ROOT / "experiment_compiler/core.py"),
        "packageSha256": digest, "packageSizeBytes": package.stat().st_size,
        "scientificReproduction": "not-run", "publicationAuthorized": False,
    }
    if not isinstance(clean, dict) or any(
        type(clean.get(key)) is not type(value) or clean[key] != value for key, value in expected.items()
    ):
        raise PackageError("Signed promotion requires an exact successful clean rebuild")
    environment = clean.get("environment")
    if not isinstance(environment, dict) or environment.get("recipeSha256") != expected["recipeSha256"]:
        raise PackageError("Clean rebuild environment differs from the reviewed recipe")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--site", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--verbose", action="store_true", help="report bounded verification diagnostics on stderr")
    args = parser.parse_args()
    repository = os.environ["GITHUB_REPOSITORY"]
    for recipe, package, digest in publication_candidates(args.site):
        clean_path = args.output / (digest + ".clean-rebuild.json")
        clean_bytes = bounded_read(clean_path)
        clean = json_value(clean_bytes)
        _check_clean_rebuild(clean, args.source_commit, recipe, package, digest)
        parameters = {"package": str(package), "expected-sha256": digest, "repository": repository,
            "source-commit": args.source_commit, "signer-workflow": repository + "/.github/workflows/lifecycle.yml",
            "output": str(args.output / (digest + ".attestation.json"))}
        command = [sys.executable, str(ROOT / "scripts/lifecycle_component.py"), "publication"]
        if args.verbose:
            command.append("--verbose")
        try:
            subprocess.run(command,
                           env={**os.environ, "COMPONENT_PARAMETERS": json.dumps(parameters)}, check=True)
        except (OSError, subprocess.CalledProcessError):
            if not args.verbose:
                raise
            print("Publication attestation command failed.", file=sys.stderr)
            return 1
        if bounded_read(clean_path) != clean_bytes:
            raise PackageError("Clean rebuild evidence changed during signature verification")
        _check_clean_rebuild(clean, args.source_commit, recipe, package, digest)
        if sha256_file(package) != digest:
            raise PackageError("Publication candidate changed during signature verification")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
