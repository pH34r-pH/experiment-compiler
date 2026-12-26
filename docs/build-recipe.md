# Build recipe and verification contract

A build recipe is local packaging configuration, not an ontology or a substitute for Croissant or RO-Crate. Accepted profiles are `poc-v1`, which preserves the historical #164 package envelope byte-for-byte; `compiled-experiment-v1`, the first self-contained public reproduction example; and `compiled-experiment-lifecycle-v1`, the plan/attempt profile described below.

Required keys are `buildRecipeVersion` (integer 1), `id` (portable lowercase slug), `title`, `profile`, `manifest`, and nonempty `members`. Each member declares a relative `source` under the recipe directory, archive `path`, SHA-256 `sha256`, and byte `size`. No globs, shell commands, remote fetches or environment expansion are supported. Optional `expectedPackage` pins either the complete ZIP hash and size for a compatibility fixture (`sha256` and `size`), the digest of the manifest member (`manifestSha256`), or both. The manifest digest does not depend on how the ZIP was DEFLATE-compressed; the ZIP hash does.

Optional source-owned publication metadata `isPartOf` declares navigation membership in a catalog family. It contains exactly `@id`, `@type`, and `name`; the type is `CreativeWork`, the name is nonblank, and the bounded ID uses the canonical `https://experiments.tyharbin.com/#family-{lowercase-slug}` form. It sits alongside `relatedArticles` and is not included in the package manifest or ZIP. Repeated family IDs must use the same name. Equal names with different IDs remain different families, and omission leaves a record ungrouped. This is a catalog navigation label only; it does not assert artifact lineage, revision, supersession, scientific acceptance, or a combined result.

The historical `poc-v1` manifest header uses `schemaVersion`, `packageType`, `status`, `source`, `standards`, and `evidence`. `compiled-experiment-v1` adds an explicit `profile` field and requires `packageType: compiled-experiment` plus `status: reproducible`. The lifecycle profile uses manifest `schemaVersion: 2` and has no overloaded top-level status field. The compiler validates only the packaging envelope, the lifecycle relationships below, and the byte inventory; scientific meaning stays in the packaged standards/protocol/evidence files. Source repository/commit and evidence values are declared input, not independently authenticated by this tool. The compiler derives the complete `members` inventory; callers cannot inject a second generated manifest.

Compilation checks hashes before packaging, preserves raw input bytes, sorts archive paths, emits sorted/indented UTF-8 JSON with a trailing newline, sets every ZIP timestamp to 1980-01-01, uses Unix regular-file mode 0644 and DEFLATE level 9, and omits host paths/times from the package. An existing output is reused only when identical; different output bytes are never silently overwritten. Compression implementations can change output bytes across toolchains, so the POC's historical checksum remains a required gate; a failed gate reports whether the manifest digest still matches, which tells a toolchain difference from a content change. A recipe that must build on any toolchain pins `manifestSha256` instead. The build receipt records Python, zlib and compiler versions separately from the immutable ZIP.

Verification checks the exact member inventory, digests, sizes and JSON syntax. It rejects duplicate keys, non-finite decoded numbers, unsafe paths, symlinks, encrypted ZIPs, special files, and missing or unlisted members. Compile and verify both reject embedded Git LFS placeholders. Experiment Compiler imposes no format-level member-count, per-file, or total-byte ceiling: those limits are not part of RO-Crate, CWL, ACM artifact evaluation, or the Compiled Experiment scientific contract. Package verification hashes members incrementally from disk. Repository/venue quotas are enforced only by the publication adapter or destination that actually has them. The verifier never extracts files or runs packaged code. Local source directories must not be concurrently modified by an adversary (this is not an operating-system sandbox).

The writer streams each source into a seekable temporary ZIP in the output
directory. All paths, including the manifest, participate in the same sort.
Each member receives its own compression level and known expanded size.
The standard library chooses ZIP64 headers from those sizes, offsets and
member count. No size threshold or pin changes the encoding. Verification
and the complete or manifest pin checks precede atomic publication.
Existing large outputs are compared in chunks. The manifest, parsed JSON
and caller-owned in-memory closures still need memory.

Previously, unpinned inputs over 64 MiB could produce a manifest-last ZIP.
Retain any such delivered ZIP under its original exact digest. A content
pin can identify the same manifest across encodings. It never relaxes a
complete ZIP pin, and the writer never retries with an alternate encoding.

The small [Git LFS pointer format](https://github.com/git-lfs/git-lfs/blob/main/docs/spec.md#the-pointer)
check includes recognized legacy version headers and extension records.

Source and archive paths use portable relative names. The same inventory check
runs before lifecycle staging and during ZIP verification. It compares
canonically equivalent Unicode names without case distinctions and rejects
collisions between files and directory prefixes. The compiler preserves the
exact spelling and bytes of each valid member. Compatibility characters, such
as fullwidth letters, retain distinct names.

The path policy excludes Unicode control and format characters, surrogate code
points, and line and paragraph separators. Each component also follows
[Windows device-name rules](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file),
including COM0 and LPT0 and the superscript digits in reserved COM and LPT names.
A component may be at most 255 UTF-8 bytes, the most any mainstream file system
stores, so a member that passes can be extracted everywhere. The total path
length is not limited: it depends on where a package is extracted (Windows
without long-path support allows 260 characters in all).

Verification results and JSON receipts report their strongest check in `verificationBasis`.

| Basis | Evidence checked |
| --- | --- |
| `internal-consistency` | ZIP members match the inventory and hashes declared inside the ZIP. |
| `reviewed-recipe` | The manifest and member inventory also match the supplied `--recipe`. |
| `manifest-sha256` | The manifest member's SHA-256 matches `--expected-manifest-sha256` or the recipe's `expectedPackage.manifestSha256`. This identifies the content independently of the ZIP encoding (zlib and zlib-ng compress differently); it does not cover bytes outside the members, such as a ZIP comment or prepended data. |
| `complete-package-sha256` | The entire ZIP matches `--expected-sha256` or the recipe's `expectedPackage` hash. A recipe pin also checks the ZIP size. |

`--canonical-layout` (library: `canonical_layout=True`) also requires that every byte of the archive belongs to a member or to the directory: it refuses an archive comment, data before the first member or after the end record, gaps between members, data descriptors and ZIP64. Without it an unpinned verification accepts those bytes, because they are not members; with it, any re-encoding of the same members (other compression, order or timestamps) is still accepted, because that is not hidden data.

`matchedReviewedRecipe` and `matchedExpectedPackage` show which checks ran when both references are supplied. A recipe without `expectedPackage` can establish the manifest and member identities while allowing different ZIP encodings. Each receipt retains `scope: package-integrity-only` and `scientificReproduction: not-run`. Authorship, execution authorization, scientific acceptance, and publication each require their own evidence.

Operators can pass `--max-member-bytes`, `--max-total-bytes`, `--max-members`,
and `--max-compression-ratio` to `experiment-compiler verify` or
`experiment-runner run`. Each flag is an optional inclusive positive integer.
Byte limits count expanded data and include the manifest. The ratio compares
each member's expanded bytes with its compressed bytes. The verifier checks
declared ZIP sizes before opening members and counts expanded bytes during reads.
Library callers can pass `policy=PackageReadPolicy(...)` to `verify_package`,
`verify_bytes`, or `run_package`. `PackageReadPolicy` and `ResourcePolicyError`
are available from `experiment_compiler.archive_policy`. Unset budgets impose
no additional limit. `--conservative-budgets` (library: `PackageReadPolicy.conservative()`) starts from a ready-made operator policy for packages from an untrusted source (64 MiB per member, 1 GiB in all, 10,000 members, a 200:1 ratio); explicit flags override it. It is never applied by default, because these ceilings are an operator's local policy, not a property of a valid Compiled Experiment. A `ResourcePolicyError` reports a local refusal and the observed value that exceeded the limit, so the
caller can retry under an appropriate policy. See [Security](../SECURITY.md)
for process resource limits and JSON memory considerations.

This release preserves the initial POC wire format. A future complete research package must use an explicitly versioned profile and a new digest; never silently “repair” historical member bytes or relabel a new scientific run as historical evidence.

## Lifecycle profile: plans, attempts and interpretation

`compiled-experiment-lifecycle-v1` is a versioned application profile over RO-Crate 1.3, Process Run Crate 0.6, Schema.org and PROV-O. It requires the conventional root member `ro-crate-metadata.json`; the RO-Crate root Dataset identifies the protocol as `mainEntity`, and that protocol CreativeWork carries Schema.org `creativeWorkStatus`. The profile does not define a second experiment-status enum.

A prospective crate may describe `potentialAction` with explicit `https://schema.org/PotentialActionStatus`. It must not claim Process Run Crate 0.6 conformance without at least one actual execution `CreateAction`. Every recorded execution action has an explicit Schema.org `actionStatus`, since Process Run Crate 0.6 treats an omitted value as success. `ActiveActionStatus`, `CompletedActionStatus`, and `FailedActionStatus` describe execution state; process success is not a scientific conclusion.

The protocol and analysis plan contain the question, hypothesis, controls, acceptance/stop rules and unresolved prerequisites. Actual attempts link immutable protocol/input identities and their Process Run Crate evidence. The source-owned decision document records interpretation, uncertainty and limitations. Package integrity, standards validation, dependency closure, independent reproduction and publication review remain distinct evidence scopes. The compiler does not infer scientific interpretation, readiness, authorization, or publication eligibility from an action status.

Protocol revisions use new package identities and preserve prior bytes; link their relationship with PROV-O `wasRevisionOf`. Do not modify an archived plan when results arrive: build a new result package that includes its selected plan and retained attempts. A plan with unavailable required inputs remains a useful documented plan, but it is not admitted as executable by this profile. CWL/resource closure and execution admission are defined separately in issues #12/#13.

The local lifecycle check is a narrow contract check, not RO-Crate or Process Run Crate certification. Existing v1 recipes and ZIPs retain their exact contracts and digests.

## Execution handoff prototype

The local CWL controller requires the `systemd-cgroup-v2-cwl-v1` worker profile.
Its trusted launcher supplies `EXPERIMENT_RUNNER_WORKER_ENVELOPE` with `profile`,
the actual `unit` name prefixed `experiment-compiler-worker-`, and the approved
positive integer `cpuQuotaMicros`, `cpuPeriodMicros`, `memoryBytes`, and `tasks`.
The runner checks that its process belongs to that service and reads Linux
cgroup v2 limits for the service and its visible parents. All three effective
limits must be finite and within the approved policy. The workflow's CPU and
RAM requests must also fit the observed limits. The result records the approved
and observed values separately. A host service records its outer image identity
as unavailable. The existing workflow container image check remains separate.

The local runner requires `EXPERIMENT_RUNNER_TMPFS_ROOT` to name a dedicated
Linux tmpfs mount whose observed capacity matches the declared `tmpdirMiB`
limit. The attempt's temporary directory must use that filesystem. The result
receipt records the observed scratch cap separately from caller-reported worker
identity. Local admission also requires explicit embedded, external, and
unavailable dependency lists, and compares the runner's wall budget with the
approved worker wall limit before launch.

Local execution copies the plan into a private staging directory on the output
filesystem and verifies that snapshot with the caller's archive policy. The
runner keeps the manifest and admission documents in memory. Only the CWL
workflow, job document, and declared job files enter the bounded execution
scratch. The result retains the original plan ZIP and other plan members through
streaming copies from the verified snapshot. Provision output storage for the
snapshot and the immutable result. The existing `verify` and `execute` lifecycle
components accept the same archive-policy options as their CLI commands.

`experiment-runner run` is a separate, opt-in command; compile and verify never execute package contents. It verifies the reviewed plan package digest and lifecycle profile, requires a declared bounded worker, an explicit no-network declaration, pinned cwltool version and CWL CPU/RAM/storage/time maxima that fit within the worker limits, then invokes the packaged CWL workflow. `experiment/runner.json` selects the pinned cwltool engine with `executionMode` set to `cwltool-docker` or `cwltool-podman`; both execute standard CWL `DockerRequirement` images. The current bounded adapter admits one self-contained `CommandLineTool` document only; CWL `Workflow`, `run` references and `$import`/`$include`/`$schemas`/`$graph`/`$base` document references are rejected before cwltool starts. Its job order is restricted to declared input names and packaged relative File objects; SALAD references, `cwl:tool`, and `cwltool:overrides` are rejected before execution. Each invocation creates a new result ZIP and sibling `.source/` directory containing the compiler recipe and all hashed package members, so `verify --recipe result.source/experiment.json` and catalog discovery can independently rebuild the exact package. The result package retains the original plan bytes, a distinct attempt ID, Process Run Crate metadata, CWL provenance files, logs, outputs and a runner receipt. A timeout or failed process still receives a separate failure artifact; the process status is not a scientific decision.

The runner retains up to 4 MiB of diagnostic prefix per stream and 8 MiB
across stdout and stderr. It drains both pipes throughout execution and discards
bytes over budget. Truncation records a collection error and preserves the
child's exit code and any timeout or operator cancellation. The attempt receipt
records bytes observed, bytes retained, the applicable limit, and whether each
pipe reached EOF. If final draining ends before EOF, observed counts are lower
bounds. These are worker log limits.

Use `experiment-runner recover <output-stem>.attempt` to reconcile retained
container evidence after a controller interruption. The runner validates the
private receipt, journal, pending transaction and worker identity before
settling a pending update. Recovery retains the original journal snapshot
and records cleanup separately from the attempt outcome. An unresolved
launch keeps cleanup unknown. Failed and timed-out outcomes stay visible,
and repeating recovery with the same evidence preserves the settled receipt.
Recovery treats a retained running or unresolved journal as evidence of a
possible launch even when an older receipt lacks the launch flag. A cleanup
result requires either verified container absence or evidence that launch
never began. The runner preserves the first cancellation record through
later settlement and recovery.

### Revising a plan after an attempt

The `experiment-compiler revise` command creates a new prospective plan from a source-authored recipe and one explicitly selected attempt package:

```sh
experiment-compiler revise attempt.zip \
  --expected-sha256 "$(sha256sum attempt.zip | cut -d ' ' -f 1)" \
  --attempt-id ATTEMPT_ID \
  --recipe revision-source/experiment.json \
  --output revision-plan.zip
```

The selected ID must match both the package's runner receipt and an executed Schema.org `CreateAction`; the receipt's embedded plan and output digests are checked against packaged bytes. The command carries the exact prior attempt package into the new crate and links the new protocol and package with PROV-O. The new plan remains prospective: its own attempt count is zero, and it contains no inferred interpretation or authorization. Source-authored changes, including the new recipe ID, protocol, resource estimates, and any future run configuration, remain reviewable in the `.source/` closure. Parent package size is not a Compiled Experiment validity rule; practical repository/storage choices are handled at publication time.

### Finalizing an attempt for review

After an attempt has been selected, the source owner supplies an interpretation record, a short Schema.org `abstract`, a publication review record, its `reviewBody`, and the reviewer's name:

```sh
experiment-compiler finalize attempt.zip \
  --expected-sha256 "$(sha256sum attempt.zip | cut -d ' ' -f 1)" \
  --attempt-id ATTEMPT_ID \
  --id experiment-final-v1 --title "Final experiment artifact" \
  --decision decision.md \
  --decision-summary "Source-authored interpretation and limitations." \
  --review publication-review.md \
  --review-summary "Source-authored review of this exact attempt for release." \
  --reviewer-name "Reviewer name" \
  --output final.zip --receipt finalization.json
```

With the optional `--receipt` flag (component parameter `receipt`), finalization
saves the same JSON bytes it prints. Use a new file separate from the inputs,
the ZIP and the sibling `.source` tree. Retain it with the package. It binds
the ZIP and parent digests, selected attempt, decision and review hashes,
and any supplied coverage record. Omitted coverage stays `unassessed`.
The receipt records integrity only. It cannot authorize publication or
establish a scientific outcome. A receipt write failure returns a nonzero
exit status. If the write fails after assembly, the ZIP and source tree
remain intact and standard output still carries the report. Save those bytes
and verify the package digest before using the report.

The final package carries the exact selected attempt ZIP and its complete verified member closure. Its RO-Crate describes the decision as a CreativeWork about the selected executed action, and the review as a Schema.org Review whose `itemReviewed` is the digest-addressed attempt file. PROV-O links both records and the final root to that package. The source-authored summary appears directly in catalog metadata. The protocol CreativeWork remains `Draft` while the artifact awaits repository review. The attached source-authored review records the study's evidence. The protected main-branch deployment governs Compiler catalog publication, and the [archive handoff](integration-contracts.md#archive-handoff) governs the separate archival release. Failed, negative, or inconclusive experiments can all be finalized.

The public CI integration executes two repository-owned linear-regression fixtures through the same adapter: a prospective plan and a frozen known study. It pre-pulls the digest-pinned CWL tool image and invokes cwltool via the selected pinned Docker or Podman engine with pulling disabled, strict CPU/memory limits, explicit no-network access, separate 64 MiB scratch and output tmpfs mounts, and workflow/CI wall-time limits. When `EXPERIMENT_RUNNER_OUTPUT_TMPFS_ROOT` is configured, the adapter verifies that it is a dedicated tmpfs mount whose capacity exactly matches the declared worker `outdirMiB`; CWL output staging and final outputs share this hard filesystem cap. Without that optional mount, output collection is bounded after execution by the declared resource envelope, while storage itself is not hard-capped separately. The workflow-runner host has no experiment-source or deployment credentials. It verifies that each original plan is unchanged, verifies each result package, checks Process Run Crate 0.6's current required contract, and derives catalog entries from the result source closures. The receipt includes the tool image ID and caller-reported runner context; it marks that context as unverified by the adapter. Direct CLI execution on a host is not sandboxed, and digest equality is integrity evidence rather than authorization. This prototype is not a service for arbitrary uploads. General adversarial workflows require a disposable credential-free VM or stronger isolation. CWL temporary-directory requests are allocations, not hard quotas; the smoke fixture's scratch storage is constrained by the reviewed worker tmpfs boundary.

`examples/muon-comparison-plan-v1/` shows how a genuinely unstarted candidate can be represented before it is runnable: public rationale and a proposed question are bundled with source-owned unknowns and explicit missing prerequisites. It contains no CWL method, result, execution record, or numeric resource estimate. The adapter rejects it from its unavailable dependency inventory before checking for an executable workflow. Its status uses Schema.org lifecycle fields; no parallel Phase 3 status vocabulary is added to the artifact.

The retained finalization CI artifact is the completed handoff record. To publish it through normal repository discovery, promote the final package's extracted members, generated `experiment.json`, and package ZIP in a reviewed pull request. The package remains immutable; later protocol edits or iterations produce new IDs and link back with PROV-O `wasRevisionOf`. Scientific decision and publication review remain source-authored records; merge of the reviewed package is the publication event. A private lab may run this same pinned machinery inside its own trust boundary and retain plans, attempts, and unfinished results privately. Public promotion must use an explicitly reviewed shareable closure and a public recipe; the public compiler never fetches private source or credentials.

Resource field mapping, byte closure classes, private-workspace use, and the publication boundary are documented in [resources-and-closure.md](resources-and-closure.md). CWL v1.2 expresses executable requirements; resource evidence and estimate basis stay with the source-owned experiment/provenance records.

## Self-contained reproduction profile

`compiled-experiment-v1` does not authorize the compiler to execute package content. The public lifecycle separately exercises the known reviewed example after compilation: it verifies the ZIP, extracts it with Python's standard library, invokes the declared `experiment/reproduce.py` entrypoint, and compares the newly produced result bytes with the embedded reference result.

A self-contained example should make its dependency closure explicit. The first example embeds code, tests, data/license/splits, environment, configuration, protocol, acceptance criteria, reference evidence/receipt, and resource measurements. Open-standard specifications may remain immutable public references. Missing prerequisites belong in an explicit unavailable list rather than being inferred or silently fetched.

## Standards validation boundary

The self-contained example uses Croissant 1.1, RO-Crate 1.3 and Process Run Crate 0.6.

CI runs the pinned MLCommons `mlcroissant==1.1.0` validator against the packaged Croissant metadata. For RO-Crate / Process Run Crate, the repository gates the normative MUST-level contract relevant to this crate with `scripts/validate_current_ro_profiles.py`, directly matching the current profile URIs and required root/software/action relationships.

As of this implementation, `roc-validator==0.11.2` ships a Process Run Crate 0.5 profile and does not ship RO-Crate 1.3 / Process Run Crate 0.6 profiles. It therefore must not be presented as evidence of 1.3/0.6 conformance: auto-detection falls back to an older RO-Crate profile. When an external validator implements the current 1.3/0.6 pair, it should replace or supplement the local MUST gate. The local gate explicitly reports that it is a contract check, not standards certification.
