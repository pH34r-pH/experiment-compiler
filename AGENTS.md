# Working in Experiment Compiler

Read README.md, ORIGINS.md and docs/poc-scope.md first.

- Preserve the initial POC member bytes and checksum. Never edit frozen inputs to make a failing test green.
- Keep experiment IDs, hypotheses and evidence selections in recipes/standards documents, not generic compiler code.
- Compiler and verifier perform no network calls, dependency installs, training or execution of package members.
- Treat package paths/JSON as untrusted. Keep exact inventory/digest validation and hostile-input tests.
- Do not invent normative artifact constraints from local implementation convenience. A format/publication requirement must trace to an adopted external standard/profile, a venue/repository rule, or an explicit historical compatibility contract. Local safety/resource ceilings belong to runner/controller policy and must not be presented as properties of a scientifically valid Compiled Experiment.
- Do not copy credentials, private source trees, deployment logic or non-public datasets into this repository.
- Preserve open-standard provenance and distinguish integrity checks from standards conformance and scientific reproduction.
- One .github/workflows/lifecycle.yml is the build operator entrypoint. Do not add one-off workflows.
- Run python -m unittest discover -s tests -v and build/verify the documented POC before proposing a merge.
- Package receipts must not claim a new execution is historical evidence. Retain important verified outcomes in Git documentation, not only expiring CI artifacts.

## Repository map

| Boundary | Responsibility | Read with |
| --- | --- | --- |
| `experiment_compiler/` | Recipe loading, deterministic assembly, integrity verification, lifecycle validation, bounded execution handoff, revision/finalization, and catalog projection. | [`experiment_compiler/AGENTS.md`](experiment_compiler/AGENTS.md) |
| `examples/` | Source-owned recipes and package members, including the frozen #164/AdamW compatibility fixture and current lifecycle fixtures. | [`examples/AGENTS.md`](examples/AGENTS.md) |
| `tests/` | Offline contracts for packaging, hostile inputs, lifecycle identity, runner boundaries, and site projection. | [`tests/AGENTS.md`](tests/AGENTS.md) |
| `docs/` | Normative package, standards, evidence-boundary, and lifecycle explanations; `docs/wiki/` is the wiki source. | [`docs/AGENTS.md`](docs/AGENTS.md) |
| `scripts/` | Fixture generation, RO-Crate profile checks, documentation/artifact hygiene, mutation-report validation, and static-site build helpers. | [`scripts/AGENTS.md`](scripts/AGENTS.md) |
| `site/` | Hand-authored presentation assets and schemas consumed by the derived Pages build; catalog data is generated. | [`site/AGENTS.md`](site/AGENTS.md) |
| `.github/workflows/` | Existing lifecycle, structural-audit, and wiki-sync entrypoints. | [`docs/architecture.md`](docs/architecture.md) |

## Architecture and data flow

```text
recipe + declared source members
        -> core.load_recipe / manifest_for
        -> assembly.compile_package
        -> deterministic ZIP + manifest
        -> core.verify_bytes

verified lifecycle plan
        -> runner_cli + runner admission
        -> bounded attempt/result package + receipt
        -> revision or finalization
        -> catalog.describe_catalog / scripts/build_pages_site.py
        -> derived public site
```

`__main__.py` is the CLI dispatcher. `core.py` owns recipe, package, and lifecycle integrity; `assembly.py` owns source-closure packaging; `runner.py` is the explicit execution boundary; `revision.py` and `finalization.py` create new immutable lifecycle identities; `catalog.py` derives display records. The full trust-boundary model is in [`docs/architecture.md`](docs/architecture.md) and the package contract is in [`docs/build-recipe.md`](docs/build-recipe.md).

## Specified Development specification

The archive read policy is onboarded under the [Specified Development](https://github.com/pH34r-pH/specified-development) paradigm. Its living, present-tense specification is [`spec/features/archive-read-policy/index.md`](spec/features/archive-read-policy/index.md); its plan, public interface and independent test contract are under `build/archive-read-policy/`, and the executable cases are `tests/test_spec_archive_read_policy.py`. Change that behavior spec-first: edit the specification in present tense as if the change were done, then the plan and test contract, then the code. Expected results never come from the implementation's output. Every other part of the repository is explicitly unspecified until it is onboarded, and `docs/` remains descriptive guidance. `onboarding.json` records the onboarding, and lifecycle CI checks the layout and the record.

The [archive linkage candidate](spec/features/archive-linkage/index.md) has a separate [plan](build/archive-linkage/plan.md), [test contract](build/archive-linkage/tests.md) and `onboarding-archive-linkage.json`. Lifecycle CI validates its mapping independently. The candidate leaves the accepted archive read policy record unchanged.

## Agent-first onboarding

The onboarding, doctor, and repair skills live under [`.agents/skills/`](.agents/skills/). Keep those files and their bundled template/scripts as the canonical mode definitions. The [agent onboarding guide](docs/agent-onboarding.md) records client-specific installation/discovery paths and scientific/evidence boundaries. Skills guide work; they do not grant permission to execute an experiment, install dependencies, spend money, publish, or change access.

## Change routing and invariants

- Change recipe semantics or package identity rules in `experiment_compiler/core.py`, then update the relevant profile documentation and tests.
- Route admission, receipts, bounded collection, and signal handling through the runner modules listed in [the implementation map](experiment_compiler/AGENTS.md). Keep `compile` and `verify` non-executing.
- Change public presentation through `catalog.py`, `scripts/build_pages_site.py`, or `site/`; do not hand-maintain generated catalog records.
- Change historical compatibility only with explicit evidence review. `examples/issue-164/` and its recorded hashes are immutable regression inputs; current AdamW package work must remain intact.
- A plan revision, attempt, or finalization is a new artifact with provenance. Never edit an archived package to attach later results.
- Process success, package integrity, scientific interpretation, publication, and independent reproduction remain separate claims.

## Focused validation

Run from the repository root. Use the narrowest command covering the changed boundary, and run the full workflow before merge:

- Documentation/maps: `git diff --check`.
- Compiler, verifier, lifecycle, or tests: `python -m unittest discover -s tests -v`.
- Historical POC contract: `python -m experiment_compiler compile examples/issue-164/experiment.json --output /tmp/experiment-compiler-issue-164.zip` followed by `python -m experiment_compiler verify /tmp/experiment-compiler-issue-164.zip --recipe examples/issue-164/experiment.json`.
- Current lifecycle profile: run `python scripts/validate_current_ro_profiles.py` on a generated `result.source` crate as in [`.github/workflows/lifecycle.yml`](.github/workflows/lifecycle.yml); the frozen plan fixture alone is not a Process Run Crate.
- Derived site: `python scripts/build_pages_site.py --output /tmp/experiment-compiler-site`.
- Documentation/artifact hygiene: `python scripts/test_docs_hygiene.py`; the existing `.github/workflows/structural-quality-audit.yml` is the single changed-Markdown/artifact integration.
- CI source of truth: `.github/workflows/lifecycle.yml` for package behavior and `.github/workflows/structural-quality-audit.yml` for structural/docs checks; do not create another guard.
