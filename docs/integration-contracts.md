# Cross-repository integration contracts

These are the public interfaces between source owners, Compiler, Long-Haul, the Fleet controller, and the archive. Each interface binds its own identities and establishes a distinct kind of evidence.

## Contract matrix

| Producer → consumer | Canonical interface and identity | Status and authority | Offline evidence |
| --- | --- | --- | --- |
| Research source → Compiler plan, attempt, revision, and finalization | [Build recipe and lifecycle](build-recipe.md). Recipe v1, `compiled-experiment-lifecycle-v1` with manifest schema v2, integrity receipt schema v1. Bind source repository and commit, exact member digests, plan ZIP digest, selected attempt ID and matching execution action, and its retained decision and review. | `integrity-verified` describes byte verification. Schema.org action status describes process lifecycle. The lab owns scientific interpretation, and the caller selects the exact reviewed bytes and authorizes execution and disclosure. | The [linear-regression plan](../examples/linear-regression-plan-v1/experiment.json) and [revision/finalization tests](../tests/test_revision.py) reject wrong package or attempt identity and a prospective action presented as an execution. [Clean-rebuild tests](../tests/test_clean_rebuild.py) reject wrong source or candidate identity. |
| Long-Haul records → Compiler projection → Long-Haul evidence consumers | [Repository-agent profiles](repository-agent-profiles.md), `evidence.repositoryAgent.schemaVersion: 1`. Pinned upstream repository and commit, record kind/path, record fingerprint and member digest, and typed task/source/context/candidate/evaluator identities. | The pinned Long-Haul schemas own typed check outcomes. Compiler exports `acceptance: not-evaluated` and `trainingEligibility: not-granted`. Long-Haul owns independent task acceptance, resource rights, and disclosure admission. | [Agent profile tests](../tests/test_agent_profiles.py) exercise upstream conformance, changed schema/trace identity, stale context and candidate, hostile free text, unclassified payloads, and sealed or private disclosure. |
| Compiler plan and worker profile → trusted Fleet authority | [Native Actions projection and controller](native-actions-projection.md). `fleet-native-v1` worker profile, `fleet-native-actions-projection` schema v1, `experiment-compiler.native-runner/v1` receipts. Independently pin package, worker profile, runtime and exact controller workflow commit. Bind the lease to the request and qualification evidence and each terminal receipt to its started digest. | The projection sets `dispatchAuthorized: false`. Profile capabilities are `qualified`, `unknown`, or `unsupported`. A receipt records `started` or the observed `succeeded`, `failed`, `timed-out`, or `cancelled`. A missing terminal leaves an unresolved attempt. Fleet owns authentication, admission, containment, and retention authority. | [Projection](../tests/test_actions_projection.py), [controller](../tests/test_native_controller.py), and [receipt](../tests/test_native_receipts.py) tests reject wrong or mutable workflow/profile identity, self-granted authority, unsupported status, and missing or contradictory receipt links. The controller fixture injects fake authority and executes no Fleet work. |
| Reviewed finalized bytes → Compiled Experiments → owner-managed archival release | [Archive handoff](#archive-handoff). Bind the exact reviewed ZIP SHA-256 and byte length to the integrity receipt, source repository/commit, associated metadata, and immutable archival tag. Project an exact release or DOI identity after it exists in authoritative publication metadata. | The archive's byte verification consumes `status: integrity-verified`. An observed release and confirmed DOI are separate external metadata. Source-owner approval and a human publication action govern disclosure and the Zenodo handoff. | The [public #152 archive fixture](https://github.com/pH34r-pH/compiled-experiments/tree/279acd76fdaf6aabda29163fdb29091f4a7f8884/experiments/dsl-issue-152-heldout-radix-replay-v1) is verified in place. [Catalog and article identity tests](../tests/test_site_projection.py) reject wrong source, digest, profile, or mutable reference. |

## Archive handoff

[Compiled Experiments](https://github.com/pH34r-pH/compiled-experiments) consumes exact source-owner-approved public package bytes with their manifest, metadata, and verification and study receipts. Promotion preserves the approved bytes and their digest. Archive verification is read-only. [Archive release procedure](https://github.com/pH34r-pH/compiled-experiments/blob/279acd76fdaf6aabda29163fdb29091f4a7f8884/RELEASING.md)

The [historical archive verifier](https://github.com/pH34r-pH/compiled-experiments/blob/279acd76fdaf6aabda29163fdb29091f4a7f8884/scripts/verify_archive.py) accepted the #152 legacy specimen. Its retained replay receipt, NumPy prerequisite and dedicated scope checks describe that study. [Archive revision 499480a4](https://github.com/pH34r-pH/compiled-experiments/blob/499480a40856ded2b102ae00e71c93272b91808a/scripts/verify_archive.py) also accepts the lifecycle profile conditionally. It equates a folder name with the closure identifier and checks the replay status without binding the replay target. A finalization needs its own reviewed recipe ID, a distinct study ID, a selected attempt and a verified plan. Track consumer qualification under [archive #1](https://github.com/pH34r-pH/compiled-experiments/issues/1) and [archive #7](https://github.com/pH34r-pH/compiled-experiments/issues/7).

For the offline audit, the pinned archive's `python scripts/verify_archive.py` passed on the committed #152 files. Compiler `verify --expected-sha256` also matched the separately recorded release-request digest `25612d81a480dd5f8148a0dc247db58cb2fd719fe619e75ef0cd4945b3c1364b` and rejected a one-byte change to a disposable copy. The verification left the archive checkout clean. [Pinned release request](https://github.com/pH34r-pH/compiled-experiments/blob/279acd76fdaf6aabda29163fdb29091f4a7f8884/release-requests/dsl-issue-152-v1.0.0.json)

The reviewed GitHub Release is the human handoff to Zenodo. Derived Compiler, manuscript, and article views can display exact authoritative archival identifiers as they become available. Missing release or DOI metadata remains unknown and leaves byte integrity and scientific evidence claims independent. [Catalog projection contract](catalog-projection.md)

## Offline lineage query

The following read-only query uses an independently recorded digest and a
reviewed recipe. It does not execute the package, contact a service or use a
mutable registry.

```sh
fixture=examples/muon-unit-hypersphere-depth3-multiseed-v1-final-87409154
python -m experiment_compiler inspect-lineage "$fixture/final.zip" \
  --expected-sha256 28d2d6c6dba2ff2370b9536c4428f40dd23de4ea42a26c98f3e8225b4dd9a8c4 \
  --recipe "$fixture/experiment.json"
```

The command fails on an invalid ZIP or pin. An optional recipe must pin the
complete ZIP. The reader checks the manifest and recipe against the supplied
package without recompiling source files. It returns schema version 1 with
`status: inspected`, `scope: offline-package-lineage`, both package digests,
the source declaration, a role and `relationships`. **Inspect each relationship
you require.** A successful query can report a conflict.

| Relationship | Meaning |
| --- | --- |
| `recipe`, `study` | A complete matching recipe supplies a separate ID and recipe digest. The graph and closure identify the study and its particular source closure. The recipe ID lives outside the ZIP and needs independent review. |
| `localPublication` | The lifecycle graph resolves its promised local files and retained execution results against inventory. This does not certify conformance to all external standards. |
| `attempt`, `plan` | A finalization's decision and review identify the same action and digest-addressed parent. The query verifies inherited data, receipt, outputs and embedded plan. A direct attempt can expose its own plan. The Muon example selects `87409154e60d`. |
| `revision` | Only a verified immediate parent in the same study is superseded. An absent relationship is missing. An unresolved or inconsistent declaration is conflicting. |
| `coverage` | Source-authored obligations, omitted results, campaign outcomes and amendments retain their existing meaning. A partial census has a null denominator. Absent coverage is unassessed. |
| `replay`, `release`, `scientificAcceptance` | Independent evidence and owner decisions remain outside this check. |

Relationship statuses are `verified`, `missing`, `conflicting`, `superseded`
and `outside-this-check`. A consumer must reject conflicting ancestry and
missing required evidence. Nested parent and coverage readers retain bytes
in memory. Use this inspection on reviewed local packages in an appropriately
bounded process. The archive read policy on `verify` is a separate operation.

Revision inspection checks the digest-addressed parent File, its role and
the prior component against the retained ZIP. Compiler-generated revisions
identify the previous attempt's main protocol. The retained Podman plan
identifies the previous runner declaration and retains the protocol bytes.
The selected plan, attempt and finalization must agree on the relationship.
A closure ID can change while the study identifier stays fixed. This check
does not establish the ordering or approval of a wider revision history.

## Qualification still required

- The Long-Haul guarded private-check projection, semantic trajectories, and governed corpora require separately reviewed producer evidence and Compiler profile pins. The [private-check disclosure gate](repository-agent-profiles.md#private-check-disclosure-gate) governs current public admission.
- Real native controller use requires Fleet's authenticated authority, qualified native executor, durable transport, and verified worker profile. The [controller contract](native-actions-projection.md#trusted-native-controller-consumer) describes the pre-execution checks.
- The workflow and fixtures use public or synthetic evidence. Private lab source, restricted evaluator inputs, and human publication approval remain with their respective owners.
