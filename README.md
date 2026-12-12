# Experiment Compiler

[![Lifecycle](https://github.com/pH34r-pH/experiment-compiler/actions/workflows/lifecycle.yml/badge.svg)](https://github.com/pH34r-pH/experiment-compiler/actions/workflows/lifecycle.yml)
[![License](https://img.shields.io/github/license/pH34r-pH/experiment-compiler)](LICENSE)

![Experiment Compiler — portable reproducible experiment packaging](docs/assets/hero.png)

**Compile reviewed research inputs into portable, inspectable, integrity-verifiable experiment artifacts.**

Experiment Compiler packages explicit source bytes, standards metadata, dependency/resource closure, and provenance into versioned Compiled Experiments. It verifies those artifacts without inventing scientific semantics and provides a deliberately bounded execution handoff for reviewed lifecycle packages.

It does **not** define the science, fill in a missing method, infer a conclusion, or require a hosted service.

**[Walk through the architecture with real packages](docs/architecture-guide.md)** — build a small ZIP, trace a finalized attempt back to its plan and check the exact bytes preserved by Compiled Experiments.

To inspect a delivered package and follow the selected attempt, plan,
outputs and campaign coverage, use the [offline lineage query](docs/integration-contracts.md#offline-lineage-query).

## Releases

The published alpha release [`v0.1.0a1`](https://github.com/pH34r-pH/experiment-compiler/releases/tag/v0.1.0a1) provides the attested wheel, historical compatibility ZIP (`15,296` bytes, SHA-256 `45ab246ccfd4ca636e1ad50e8edf068125a111b46b6bcb2b86ac1d811f523341`), `SHA256SUMS`, and scoped build/verification receipts as a convenient download path. The checked-in recipes under `examples/` remain the reproducible source of truth.

## Quick start

Use Python 3.11.4 or later. Clean source reconstruction uses the standard library's
filtered tar extraction, introduced in 3.11.4. Use a maintained patch release for normal work.
The core compiler and verifier use only the standard library.

```sh
python -m experiment_compiler compile examples/linear-regression-v1/experiment.json

python -m experiment_compiler verify \
  dist/stdlib-linear-regression-v1-compiled-experiment.zip \
  --recipe examples/linear-regression-v1/experiment.json
```

From a Git checkout, run `python -m unittest discover -s tests -v` to test the
core. Tests for optional dependencies and unavailable platform capabilities report skips.
To run the full suite used in lifecycle CI, use Linux and install the test prerequisites
in a virtual environment.

```sh
python -m pip install '.[runner,trajectory]'
python -m unittest discover -s tests -v
```

The `runner` extra provides PyYAML. The `trajectory` extra provides the pinned
Long-Haul verifier and includes the JSON Schema dependency used by repository profiles.

The structural quality workflow also checks first-party Python syntax and imports,
test callback bindings, and types in the archive verifier and Linux worker
admission modules. Run the checks from the checkout with the pinned tools.

```sh
python -m pip install 'ruff==0.16.9' 'mypy==2.4.1'
python -m ruff check experiment_compiler --select E4,E7,E9,F
python -m ruff check tests --select B023
python -m mypy
```

The same workflow resolves the `runner` and `repository` extras from the
package index on Linux and checks every resolved version against the PyPI
advisory service with pip-audit 2.10.0. The workflow artifact retains the
resolved versions and audit report. Resolution errors, audit errors, and
advisories fail the job. This scope covers those extras and their transitive
dependencies. Compile and verify remain offline.

The self-contained linear-regression fixture embeds the implementation, tests, synthetic data, environment/configuration, protocol, acceptance criteria, reference result, resource evidence, Croissant metadata, and RO-Crate / Process Run Crate provenance.

For the historical #164 compatibility package and its narrower claim scope, see [docs/poc-scope.md](docs/poc-scope.md).

## What “compiled” means

```text
reviewed source -> versioned recipe -> deterministic package
                                      |
                                      +--> manifest
                                      +--> provenance
                                      +--> dependency/resource closure
                                      |
                                      v
                                  verify bytes
                                      |
                              optional bounded run
                                      |
                                      v
                           reviewed result artifact
```

The compiler is intentionally conservative about claim strength:

- **compile** establishes the package was built from the declared inputs under the selected profile;
- **verify** establishes byte/inventory consistency and, with an external pin, package identity;
- **run** records a bounded execution attempt;
- **finalize** carries source-authored interpretation/review;
- **publication** occurs through normal reviewed repository promotion.

Each admitted run creates a controller-owned `<output-stem>.attempt/runner-receipt.json`
before launch, using the packaged attempt receipt schema. The terminal receipt and
bounded logs remain there even if result compilation fails. A receipt still marked
`started` records an incomplete attempt after interruption; it does not establish
completion. Existing result ZIP and `.source` evidence remain available for
successfully packaged attempts. Attempt directories are never overwritten. The
attempt receipt binds a `container-journal.json` sidecar by SHA-256; exact CWL
container IDs and cleanup outcomes are retained under the same private attempt
directory. The result ZIP receipt carries the journal digest and its retained
private-store path; a matching immutable journal snapshot remains available even
if later recovery updates the live journal. The ZIP contains a sanitized cleanup
summary without host process IDs or paths. After a hard controller loss, `experiment-runner
recover <attempt-dir>` can reconcile those IDs without re-running the workflow.
It fails closed when the journal is stale, mismatched, or cannot prove the exact
containers are absent.

Artifact packaging has no project-invented per-file or total-byte ceiling. Large
third-party models/datasets may remain at their canonical immutable distribution
(for example an exact Hugging Face revision), while source-owned evidence may be
embedded or archived according to the selected publication repository. Execution
output collection is bounded only by the reviewed CWL/worker resource envelope;
bounded controller logs remain a separate operational safeguard.

None of those steps alone proves that a scientific conclusion is correct.

## Profiles

- `poc-v1` — historical package compatibility.
- `compiled-experiment-v1` — self-contained reproducibility package.
- `compiled-experiment-lifecycle-v1` — prospective plans, attempts, revisions, results, and interpretation using existing standards.

Historical artifacts remain immutable; new semantics require a new versioned identity.

Repository-agent evidence projections and reusable lifecycle actions are documented in
[repository-agent package profiles](docs/repository-agent-profiles.md). Their verification
preserves exact identities and disclosure boundaries without granting scientific acceptance,
training eligibility, or publication authority.

For the first real-study path from an authorized Muon attempt through retained raw results, source-owned interpretation and reviewed public promotion, see [the real-study walkthrough](docs/real-study-walkthrough.md). Its scientific compatibility and independent reproduction limits remain explicit.

The [second-study reuse handoff](docs/second-study-reuse.md) prepares the existing
frozen CPU fixture for a separately qualified Podman boundary. It pins the new
operational package and exact original plan without changing the science or
claiming a new execution.

Read the [architecture diagrams](docs/architecture.md), the [Wiki](https://github.com/pH34r-pH/experiment-compiler/wiki), and the [build recipe contract](docs/build-recipe.md) for the full lifecycle.

## Standards and closure

The project reuses Croissant, RO-Crate, Process Run Crate, Schema.org, PROV-O, and CWL rather than inventing a parallel ontology where an existing standard fits.

Required runtime inputs are explicitly classified as embedded, immutable public, host/ABI prerequisites, or unavailable. Unknown required resources remain unknown and block admission instead of silently becoming zero/default.

See [resources and closure](docs/resources-and-closure.md).

## Public compiler, private research

A private lab can invoke an exact pinned public compiler revision inside its own trust boundary. Public promotion builds a new artifact from an explicitly reviewed shareable closure; the public compiler never needs private-repository credentials.

This keeps packaging mechanics public and auditable without turning unfinished/private research inputs into public artifacts.

## Public catalog projection

The Pages build writes `/data/experiments.json` from the discovered authoritative recipes and lifecycle crates. Projection schema version 2 includes one stable detail route per record, exact ZIP SHA-256 and size, source repository and commit, plus any backlinks declared by the source record. The JSON Schema lives at [`site/data/experiments.schema.json`](site/data/experiments.schema.json) and ships beside the projection. The catalog contains no separately maintained experiment registry. Lifecycle records expose exact execution statuses and the full authoritative protocol when summary headings are absent; see [the projection contract](docs/catalog-projection.md).

## Archival publication layer

Compiler owns package identity and the live reproduction catalog. Compiled
Experiments preserves the reviewed archival copy and release identity.
[Cross-repository contracts and archival handoff](docs/integration-contracts.md#archive-handoff)

## Repository map

- `experiment_compiler/` — compiler, verifier, lifecycle, runner, and catalog implementation.
- `examples/` — compatibility, reproducibility, and lifecycle examples.
- `tests/` — executable contracts.
- `docs/` — authoritative package/standards/closure documentation.
- `docs/wiki/` — canonical source for the GitHub Wiki.
- `site/` — derived project/catalog presentation.
- `scripts/` — fixture and standards validation helpers.

Scoped maintainer maps and focused validation commands live in [`AGENTS.md`](AGENTS.md) and the directory-level maps linked there.

## Contributing, security, citation

Read [CONTRIBUTING.md](CONTRIBUTING.md), use [SECURITY.md](SECURITY.md) for sensitive reports, and cite research use with [CITATION.cff](CITATION.cff).

Apache-2.0. Copyright 2026 Tyler J.H.G. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

Native handoff preparation and the controller-reported started/terminal receipt
API are documented in [Offline native Actions projection](docs/native-actions-projection.md).
The optional controller consumer requires an explicitly supplied trusted Fleet
authority; no native executor, dispatch route, or worker qualification is supplied.
