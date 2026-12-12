---
schema_version: 1
document_id: experiment-compiler/archive-linkage
role: feature
feature_id: archive-linkage
revision: 1
target_status: mature-complete-product
approval_status: proposed
artifact_acceptance: candidate-review
delivery_status: designed-only
delivery_evidence: []
qualifiers: [living-spec-paradigm]
---

# Archive linkage

## Product description

A reader can check a local ZIP, identify the scientific records it contains
and follow a finalization to the exact selected attempt and plan. The
publisher separately reviews the recipe, replay evidence and disclosure.

## Actors and acceptance scenarios

| Story | Actor and outcome | Independent acceptance scenarios |
| --- | --- | --- |
| AL-US1 | A source owner rebuilds an exported recipe. | AS1: The same toolchain reproduces the same ZIP for every supported pin combination. A wrong pin fails before publication. |
| AL-US2 | A catalog reader connects displayed results to retained bytes. | AS1: Source drift or an absent local file prevents pinned publication. A prospective description has no ZIP identity. |
| AL-US3 | An archivist checks a release candidate. | AS1: A selected attempt resolves to its plan and outputs. Wrong or missing relationships stay visible. Omitted attempts remain distinguishable from successful measurements. |

## Functional requirements

| ID | Requirement |
| --- | --- |
| AL-FR-001 | Within one DEFLATE implementation and runtime, the sorted ZIP encoding must be independent of payload size thresholds and of complete, manifest, combined or absent pins. The compiler checks each supplied pin and retains both observed digests. |
| AL-FR-002 | A pinned legacy or lifecycle catalog entry must project payload facts from a verified build of the exact reviewed recipe. Unpinned lifecycle previews must expose a null package. |
| AL-FR-003 | Lifecycle publication must resolve local root hasPart files, the protocol, execution results and projected scientific decision records against the package inventory. Remote references never trigger retrieval. Byte integrity remains independently observable. |
| AL-FR-004 | An offline lineage query must start at an independently supplied whole ZIP SHA-256. It must distinguish a recipe identity from a study identifier and check the selected parent, action, retained outputs and embedded plan before reporting verified ancestry. A revision must resolve to the declared prior plan or attempt in the same study, bind its revised component to the prior bytes, and survive inheritance from plan to attempt to finalization. An absent revision is missing. An unresolved or inconsistent claim is conflicting. |
| AL-FR-005 | The query must preserve declared campaign coverage, including omitted or unreported outcomes and the unknown denominator for partial inventories. Missing coverage stays unassessed. Neither publication authority nor scientific acceptance follows from these checks. |

## Success criteria

| ID | Observable measure |
| --- | --- |
| AL-SC-001 | All independent archive linkage cases pass, including the historical ZIP checks, source drift, missing local file, wrong parent and campaign cases. |

## Boundaries

The query never launches a packaged process or contacts a service. The
Archive consumer owns replay receipt validation and publication policy.
Scientific decisions remain source-authored. Archive read budgets have a
separate [specification](../archive-read-policy/index.md).
