---
artifact: implementation-plan
revision: 1
acceptance: candidate-review
---

# Archive linkage implementation plan

## Implementation targets and direct path

AL-FR-001 uses the standard library ZIP writer in `zip_encoding.py` for
every size and pin combination. The caller verifies the temporary file
before atomic publication. The manifest and parsed JSON still need memory.

For AL-FR-002 and AL-FR-003, `catalog.py` projects through one member
reader. A pinned recipe reads the verified temporary ZIP. A prospective
recipe reads only its declared display sources. `publication.py` joins
RO-Crate file references to inventory without modifying integrity checks.

For AL-FR-004 and AL-FR-005, `lineage.py` consumes a pinned local package
and optional reviewed recipe. It checks retained parent and plan bytes,
the selected runner receipt and source-authored coverage through existing
verification, revision and coverage code. Revision inspection joins the
digest-addressed File to a verified same-study package, checks the prior
protocol for attempt revisions or the original runner and unchanged protocol
for the retained plan revision, and compares the inherited evidence on each
selected graph. The check covers the immediate revision parent. It does not
recursively traverse an unbounded history. No database, network service,
runner or mutable pointer participates.

## Public interface

The existing `compile`, `verify`, `describe` and `catalog` formats stay stable.
`inspect-lineage PACKAGE --expected-sha256 HEX [--recipe PATH]` returns
schema version 1 JSON with package identity and scoped relationships.
Callers must check the individual relationships they rely on. A successful
query may report missing or conflicting evidence. Invalid package pins fail
before a report is issued. See [integration contracts](../../docs/integration-contracts.md).
