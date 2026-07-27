# Graph model and metric definitions

## Nodes and edges

Nodes are `symbol_versions` of one revision. Edges are typed and directed; parallel edges between
the same nodes are preserved (keyed by edge id).

| Edge | Direction (`source → target`) | Produced by |
|---|---|---|
| `CONTAINS` | container → member | declaration structure |
| `IMPORTS` | each top-level type in the importing file → imported type | resolved import |
| `CALLS` | caller method/constructor → callee method/constructor | resolved call site (`reference_id` set) |
| `USES` | declaring symbol → referenced type (field/param/return types, `new T()` without an explicit constructor) | resolved type reference |
| `EXTENDS` | subtype → supertype | resolved `extends` |
| `IMPLEMENTS` | class → interface | resolved `implements` |
| `OVERRIDES` | overriding method → overridden method (name + arity match in the supertype chain) | derived |

Only `RESOLVED` targets produce edges. `AMBIGUOUS`, `UNRESOLVED`, `EXTERNAL` and
`NOT_ATTEMPTED` references are stored in `symbol_references` with `evidence.strategy`
(and candidate ids for ambiguous overloads) and surfaced to users and to the LLM as uncertainty.

## Edge policies

| Policy | Edge types | Used by |
|---|---|---|
| Calls | `CALLS` | callers / callees |
| Dependency (`DEPENDENCY_EDGE_TYPES`) | `CALLS`, `USES`, `IMPORTS`, `EXTENDS`, `IMPLEMENTS` | dependencies, dependents, paths, all metrics |
| Impact (`IMPACT_EDGE_TYPES`) | dependency policy + `OVERRIDES` | impact analysis (implementations depend on their contract) |

### Type-level traversal

When the start node is a class/interface/enum, `dependencies`/`dependents` seed the traversal
with the type **and all symbols it contains**, because Java dependencies are expressed at member
level. Relationships whose other end is inside the same type are skipped at depth 1. Depth is
recorded per relationship so direct (depth 1) and transitive (depth > 1) results are never mixed
unlabelled. Traversals are bounded by `depth ≤ 6` and `limit ≤ 500`; `truncated` is reported.

### Dependency path

Shortest path over the dependency policy plus `CONTAINS` so a path from a class reaches through
its methods (e.g. `OrderController.submit → OrderService.processOrder → OrderRepository.save`).
Maximum length 8.

### Impact analysis

Reverse BFS from the target and its contained members over the impact policy, up to `depth`
hops (default 3, max 6), excluding seeds. Each affected node records its depth, the edge that
introduced it and the path. Output is split into `direct` and `transitive`. Documented caveat:
a **potentially affected set** under static analysis, not a guarantee of runtime breakage.

## Metrics (`algorithm_version = "1"`)

All metrics are computed on the **type-level graph**: member edges are collapsed onto their
owning top-level type, self-loops dropped, edge weight = number of member edges. Package-level
metrics collapse further onto `files.package`.

| Metric | Definition |
|---|---|
| `fan_in` | distinct top-level types with a dependency edge into the type |
| `fan_out` | distinct top-level types the type has a dependency edge to |
| `pagerank` | unweighted PageRank, damping 0.85, power iteration (pure Python; no scipy) |
| `betweenness` | `networkx.betweenness_centrality`, normalized |
| `afferent_coupling` (Ca) | types outside the package that depend on types inside it |
| `efferent_coupling` (Ce) | types inside the package that depend on types outside it |
| `instability` (I) | `Ce / (Ca + Ce)`; `null` when `Ca + Ce = 0` |
| `in_cycle` | member of a strongly connected component of size > 1 (type or package level) |

Cycles are reported at both levels with members; the API also returns `definitions` with every
response so numbers are never shown without their meaning.

## Guarantees

- Edges referencing nodes outside the loaded revision are dropped at load time.
- Reverse queries traverse incoming edges; stored direction never changes.
- Results for a published revision are deterministic (sorted traversal order).
