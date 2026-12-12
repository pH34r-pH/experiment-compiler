# Lifecycle catalog source convention

The public catalog is a projection of recipes and their RO-Crate records, not a second scientific registry. Its additive version 2 fields preserve source facts without judging scientific acceptance or independent reproduction. Optional `isPartOf` publication metadata is copied unchanged from the authoritative recipe into each flat record. The site groups records only when their exact canonical `@id` matches; if one ID has conflicting names, catalog derivation fails. Equal names with different IDs remain separate groups. Records without `isPartOf` remain separate and are not collected into a shared unknown group.

Family membership is source-reviewed navigation metadata. It does not encode `wasDerivedFrom`, `wasRevisionOf`, iteration order, supersession, a latest record, or an aggregate scientific verdict. Every row retains its own experiment ID, result and lifecycle evidence, source repository/commit, package digest and size, detail route, and digest-addressed download. The generated index includes a semantic table as a no-JavaScript fallback; JavaScript adds text filtering and within-family sorting while leaving family membership and package identities intact.

Future lifecycle sources may use `## Hypothesis` in the experiment README and `## Question` and `## Method` in the protocol for concise display summaries. These exact headings are optional presentation conventions, not scientific requirements. Missing sections project as null. The `protocol` object provides the authoritative protocol member `record` and its full UTF-8 `text`, including when its structure differs. Text is never rewritten or inferred; display clients must escape it as untrusted source content. Frozen protocols are not edited to populate summaries.

`executionAttempts` projects every execution CreateAction as `id`, its exact Schema.org `actionStatus`, and `result` member paths. PotentialActionStatus describes a plan and is excluded. Active, failed and completed attempts remain distinct. Cancellation may be recorded as a failed action with explanatory retained receipt evidence; this projection does not invent a separate Schema.org status. Result references must resolve to described File entities in the recipe inventory; absent results remain an empty list and do not imply acceptance. Duplicate entities and result references are rejected.

The lifecycle record keeps the crate's `experimentIdentifier` when declared
and the recipe's own `id` for the detail route. Optional `lineage` entries
retain the root's PROV-O revision and derivation references. When a reference
resolves to a retained ZIP, its digest and byte size come from the package
inventory. An embedded parent preserves the original attempt's identity
without adding an execution to a prospective revision.

Completed execution, a retained interpretation summary, publication review and byte integrity establish different facts. None implies a successful scientific comparison or independent reproduction. Missing references, mismatched denominators and failed scientific checks retain their source-owned meaning in packaged records. Consumers must not synthesize a green scientific verdict from action status, package presence or workflow success.

Pinned legacy and lifecycle catalog records verify the deterministic package and every source member before projection. The reader takes payload facts from that verified ZIP. The recipe still supplies its own ID, title, family and article links. A changed result cannot inherit an earlier package digest. Unpinned prospective lifecycle descriptions read only declared display sources and expose `package: null`. They carry no integrity assurance.

The lifecycle publication profile requires the main protocol, every local root `hasPart` File, execution results and scientific decision Files to resolve to actual inventory members. HTTP(S) references and graph fragments in `hasPart` remain external or contextual. They cannot substitute for retained results. The reader performs no network requests. Plain `verify` checks the graph and the member inventory independently. Use [the lineage query](integration-contracts.md#offline-lineage-query) to check the publication relationship against a delivered ZIP.

## Exact article reference contract v1

An article stores only `compiled_experiment: {ref: <immutable experiment ID>}`.
The reference schema is `/data/article-reference-v1.schema.json`; it consumes
`/data/experiments.json` schemaVersion 2. IDs are exact ASCII recipe identities,
not URLs, patterns, aliases, or `latest` selectors. The matching canonical detail
route is `https://experiments.tyharbin.com/experiments/{id}/`. Require exactly one
record, reject duplicate IDs across the projection before lookup, and reject a
route whose ID differs. Unknown IDs fail publication rather than selecting a
similar or newest record.

Optional `expected` assertions contain `sha256`, `profile`, and/or `source`.
Source assertions require both repository and full commit. These assertions
check identity; display metadata still comes from the projection. Missing or
mismatched asserted fields fail. The checked-in
`tests/fixtures/article-reference-v1.json` contains a real deterministic package
identity and a synthetic article assertion for cross-repository contract tests.
Its envelope `contractVersion: 1` versions the fixture, not article frontmatter.
`resolve_article_reference` demonstrates the executable checks without parsing
MyST or executing experiment members.

Backlinks project optional source-owned recipe `relatedArticles` publication
metadata; they are navigation relations, not scientific evidence or a new
ontology. The enclosing record binds each relation to that experiment ID.
`sourceCommit` identifies the article's source revision, not the experiment's
scientific source commit. Canonical URLs use the existing exact
`https://tyharbin.com/articles/{slug}/` convention without credentials, query,
or fragment. An article build claiming reciprocal linkage must explicitly
require its canonical URL and article source commit in the selected record's
backlinks. A different URL or revision, missing backlink, or unsafe URL fails
that strict check. Titles may change without changing the relation; multiple
article revisions may reference the same package, but reciprocal provenance
must match each declared revision. Historical records with an empty backlink
list remain valid projections; they cannot claim verified reciprocal linkage.

Adding reviewed recipe publication metadata changes the derived presentation,
not package member bytes. It must retain the package digest and source identity.
Optional `archivalRelease` metadata may record an exact immutable release tag in
`pH34r-pH/compiled-experiments` (`repository`, `releaseTag`, `releaseUrl`, and
optional `doi` and `zenodoRecordUrl`). Mutable `latest` tags are rejected. This
citation/archive metadata is not a lifecycle state, scientific acceptance, or
independent reproduction; its absence remains explicitly `Not archived / no DOI
declared` and does not affect package validity.
No family or article relation is inferred from titles, package hashes, article
slugs, or successful execution. Family membership requires the exact source-owned
`isPartOf` value described above. The generated index and detail pages expose
`<link rel="canonical">` and `<link rel="alternate" type="application/json" href="/data/experiments.json">`
for external article and machine consumers. The current projection declares no public qualification or publication
verdict. Those fields remain absent/unknown: package availability, `acceptance`,
completed CreateActions, and CI success do not establish independent reproduction.
Clients may show the exact inspect detail route, obtain the digest-addressed ZIP,
and offer local byte verification; they must not fabricate qualification actions.

Cache the static catalog as a mutable derived publication, with normal HTTP
revalidation. Pin the immutable experiment ID and optionally its digest/source;
never pin a catalog position or assume the catalog URL is immutable. Package
URLs `/packages/{sha256}.zip` address exact bytes. A changed digest for a pinned
reference fails its expected assertion and requires explicit review, not a
silent update. Incompatible reference or projection changes require a new
versioned schema and shared fixture update. No live service, private access, or
cross-repository write credentials are required for these tests.
