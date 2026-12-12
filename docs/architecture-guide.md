# Experiment Compiler architecture and first build

Start with a reviewed recipe and its declared files. The Compiler builds a ZIP and checks its contents without executing any member. If you already have a package, skip to [tracing a finalized attempt](#trace-a-finalized-attempt) or [checking an archived ZIP](#check-an-archived-zip).

## Build and verify a small package

Use Python 3.11.4 or later from the repository root. These examples use a POSIX shell, `mktemp` and the Python standard library. They run offline. Keep the same shell open for the commands that use `$work`.

```sh
work=$(mktemp -d)
recipe=examples/linear-regression-v1/experiment.json
python -m experiment_compiler compile "$recipe" \
  --output "$work/fit.zip" --receipt "$work/build.json"
python -m experiment_compiler verify "$work/fit.zip" \
  --recipe "$recipe" --receipt "$work/verify.json"
python -m zipfile -l "$work/fit.zip"
```

Look for **18 members and 14,010 bytes**. The [recipe](../examples/linear-regression-v1/experiment.json) pins the ZIP to `251a43f8719a17bb0898a5e5e51f4d8c22f9280b29febadd72d98ffbba20e544`. Both receipts should report `integrity-verified`, `verificationBasis` of `complete-package-sha256` and `scientificReproduction` of `not-run`. The build receipt also records the recipe digest, Python, zlib and Compiler versions.

Follow [data.csv](../examples/linear-regression-v1/source/data.csv) through the listing. The recipe maps its local name `source/data.csv` to `experiment/data.csv` with a size of 50 bytes and a SHA-256. The ZIP contains that path, the [protocol](../examples/linear-regression-v1/source/protocol.md), an [expected result](../examples/linear-regression-v1/source/expected-result.json) and other declared members. The generated `experiment-package-manifest.json` accounts for the eighteenth entry. The expected result was already present before this build.

## How a recipe becomes a receipt

```mermaid
flowchart TD
  EcRecipe["Reviewed recipe and declared files"] --> EcLoad["Check paths, sizes and digests"]
  EcLoad --> EcInventory["Build the manifest"]
  EcInventory --> EcWriter["Write the sorted temporary ZIP"]
  EcWriter --> EcCheck["Read back inventory, metadata and pins"]
  EcCheck --> EcPublish["Keep the verified ZIP and build receipt"]
  EcDelivered["Existing ZIP and independent reference"] --> EcVerify["Verify without extraction"]
  EcPublish --> EcVerify
  EcVerify --> EcReceipt["Integrity receipt"]
```

The [CLI](../experiment_compiler/__main__.py) calls [core.py](../experiment_compiler/core.py) for both operations. During compilation, [zip_encoding.py](../experiment_compiler/zip_encoding.py) fixes member order, timestamps and compression settings. The Compiler checks the temporary file before making it available at the output path. Verification can also start with delivered bytes and a trusted reference. It reads the ZIP directly without rebuilding from source.

Choose the reference according to the question. The receipt reports the strongest verification basis used.

| Question | Input to `verify` | Scope |
| --- | --- | --- |
| Do the contents agree with their own inventory? | ZIP alone | Internal consistency. A different package could also be self-consistent. |
| Does the manifest match my reviewed declaration? | `--recipe` | Declared members and metadata. A complete recipe pin also checks ZIP digest and size. |
| Did the manifest survive re-encoding? | `--expected-manifest-sha256` | Manifest bytes and the verified member inventory. ZIP encoding can differ. |
| Is this the exact delivered file? | `--expected-sha256` | Every ZIP byte, including its encoding. Obtain the digest independently of the file being checked. |

[Local read budgets](../spec/features/archive-read-policy/index.md) let a verifier bound expanded bytes, member count and compression ratio. The [build contract](build-recipe.md) also explains `--canonical-layout`. Neither option authorizes execution.

## Trace a finalized attempt

Use the retained [Muon recipe](../examples/muon-unit-hypersphere-depth3-multiseed-v1-final-87409154/experiment.json) and ZIP for this step. This is a separate lifecycle study from the linear regression example.

```sh
fixture=examples/muon-unit-hypersphere-depth3-multiseed-v1-final-87409154
python -m experiment_compiler inspect-lineage "$fixture/final.zip" \
  --expected-sha256 28d2d6c6dba2ff2370b9536c4428f40dd23de4ea42a26c98f3e8225b4dd9a8c4 \
  --recipe "$fixture/experiment.json"
```

The top-level `status` is `inspected` and `role` is `finalization`. Read each entry in `relationships` before relying on it. [lineage.py](../experiment_compiler/lineage.py) can return a successful inspection with a conflicting relationship.

1. Compare `attempt.id` with the [scientific decision](../examples/muon-unit-hypersphere-depth3-multiseed-v1-final-87409154/evidence/scientific-decision.md). Both select `87409154e60d`. Its output list identifies `pilot-result.json`.
2. Compare the full `attempt.packageSha256` and `plan.packageSha256` with the two digests in that decision. Both relationships should be `verified`. Each identifies a different ZIP from `final.zip`.
3. Read `coverage.status` and `revision.status`. Both are `missing` here. Campaign coverage remains unassessed. Replay, release and scientific acceptance are all `outside-this-check`.

### Where execution and interpretation enter

```mermaid
flowchart TD
  EcPlan["Reviewed lifecycle plan"] --> EcAdmission["Explicit runner admission"]
  EcAdmission --> EcAttempt["Attempt receipt and bounded execution"]
  EcAttempt --> EcResult["Result package when assembly succeeds"]
  EcResult --> EcRevise["Revise into a new plan"]
  EcResult --> EcFinal["Finalize a selected attempt"]
  EcReview["Source decision and review"] --> EcFinal
  EcFinal --> EcCatalog["Derived catalog entry"]
  EcFinal --> EcApproval["Separate disclosure and archive review"]
  EcApproval --> EcArchive["Archive the approved ZIP unchanged"]
```

This diagram describes possible transitions. None of the commands above starts the runner.

- [Admission](../experiment_compiler/runner_admission.py) checks the exact lifecycle package, required inputs, workflow and worker limits. The [runner](../experiment_compiler/runner.py) persists an attempt receipt before launch. A receipt still marked `started` leaves completion unresolved. [Receipt handling](../experiment_compiler/runner_receipts.py) preserves failure evidence even when packaging fails.
- [Revision](../experiment_compiler/revision.py) and [finalization](../experiment_compiler/finalization.py) use [assembly](../experiment_compiler/assembly.py) to build new packages with provenance. Earlier plan and attempt bytes survive. The study author supplies the interpretation.
- The [catalog](../experiment_compiler/catalog.py) and [site builder](../scripts/build_pages_site.py) derive a public view from recipes and packages. A catalog entry cannot certify archival release or independent reproduction.

## Check an archived ZIP

If you also have [Compiled Experiments](https://github.com/pH34r-pH/compiled-experiments) checked out beside this repository, verify its historical #152 artifact in place. Keep the working directory at the Compiler root. This uses the digest in the [reviewed release request](https://github.com/pH34r-pH/compiled-experiments/blob/d6c2888c4205d5a9b48b3b2b0c47e79b3d1c0b1e/release-requests/dsl-issue-152-v1.0.0.json).

```sh
archive=../compiled-experiments/experiments/dsl-issue-152-heldout-radix-replay-v1
python -m experiment_compiler verify "$archive/artifacts/issue152-replay.zip" \
  --expected-sha256 25612d81a480dd5f8148a0dc247db58cb2fd719fe619e75ef0cd4945b3c1364b
```

Expect 41 members, 4,129,679 bytes and `matchedExpectedPackage` set to `true`. Here `matchedReviewedRecipe` is `false` because the command supplies only a ZIP pin. To check the retained replay and its limits, switch to the Archive and follow [its offline verification procedure](https://github.com/pH34r-pH/compiled-experiments/blob/d6c2888c4205d5a9b48b3b2b0c47e79b3d1c0b1e/docs/archive-linkage.md#offline-verification).

The #152 archive predates the version 2 handoff. New submissions bind the approved ZIP, reviewed recipe and replay receipt by digest. Lifecycle submissions additionally identify the selected attempt and plan. The archive preserves the approved bytes through separate publication review. Neither the local regression build nor the Muon inspection creates an archive submission.

## Recover from a failed check

| Symptom | Next step |
| --- | --- |
| Existing output differs | Use a fresh temporary directory and retain both versions for comparison. Identical bytes can be reused. |
| Source size or digest differs | Compare the file named by `source` with a clean checkout, including line endings. Preserve the frozen recipe. |
| ZIP digest differs while the manifest matches | Check the build's Python and compression versions. A matching manifest cannot satisfy a complete ZIP pin. Recover the reviewed ZIP or reproduce the original encoding. |
| Missing or conflicting ancestry | Compare the selected action, decision, receipt and embedded parents using the [lineage contract](integration-contracts.md#offline-lineage-query). Stop before relying on an unresolved required link. |

For a new study, start from the [recipe contract](build-recipe.md) and [resource classifications](resources-and-closure.md). For Long Haul records, follow the [repository-agent profiles](repository-agent-profiles.md) for typed evidence and disclosure limits. A package check leaves task acceptance with Long Haul. For historical byte compatibility, see the narrower [#164 example](poc-scope.md). The [architecture reference](architecture.md) covers the standards and lifecycle diagrams.
