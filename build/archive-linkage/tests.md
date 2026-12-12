---
artifact: independent-test-contract
revision: 1
acceptance: candidate-review
---

# Archive linkage independent test contract

The cases use frozen historical digests, externally specified identities
and deliberately inconsistent inputs. Run the standard unittest suite.

| Case | Requirements | Stimulus | Expected observable result |
| --- | --- | --- | --- |
| AL-001 | AL-FR-001, AL-SC-001 | Export and rebuild below, at and above 64 MiB with each pin kind. Rebuild #164. | Every valid pin yields the original bytes. The #164 ZIP is 15,296 bytes with SHA-256 `45ab246ccfd4ca636e1ad50e8edf068125a111b46b6bcb2b86ac1d811f523341`. |
| AL-002 | AL-FR-002, AL-SC-001 | Change a result or protocol after pinning its ZIP. Preview an unpinned plan with an absent unused source. | Both pinned descriptions fail. The preview succeeds with null package. |
| AL-003 | AL-FR-003, AL-SC-001 | Hash a graph that declares a missing local File, then one with a remote dependency. | Ordinary integrity succeeds. Publication refuses the absent local file and never retrieves the remote dependency. |
| AL-004 | AL-FR-004, AL-SC-001 | Query the frozen Muon finalization, retained Podman revision and a generated revision from a prior attempt. Rehash cases with an absent or unrelated declared parent, wrong path, altered prior component, or changed inherited edge. | The frozen chain resolves to attempt `87409154e60d` with no revision. Both genuine revision forms identify their exact superseded package. Inconsistent declarations remain conflicting even when package integrity passes. |
| AL-005 | AL-FR-005, AL-SC-001 | Inspect a partial source campaign and a package without coverage. | Omitted and unreported attempts remain visible. No campaign denominator is inferred. Absent evidence stays unassessed. |
