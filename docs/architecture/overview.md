# Architecture overview

CodeGraph AI is organised in three layers with enforced boundaries. The LLM never becomes the
source of truth; it explains what the deterministic layers established.

```text
┌──────────────────────────── Layer A — Truth ────────────────────────────┐
│ ingestion ─► language parsers ─► resolvers ─► CCIM ─► storage (PG)       │
│                                   static_analysis ─┘   git_intelligence  │
│                                   graph (NetworkX, rebuilt per revision) │
└─────────────────────────────────────────────────────────────────────────┘
┌──────────────────────────── Layer B — Retrieval ────────────────────────┐
│ symbol lookup · lexical search · vector search · RRF fusion · graph      │
│ expansion · chunking/embeddings · evidence packet builder               │
└─────────────────────────────────────────────────────────────────────────┘
┌──────────────────────────── Layer C — Reasoning ────────────────────────┐
│ query router · typed read-only tool registry · provider abstraction ·   │
│ versioned prompts · strict JSON schema output · citation validation     │
└─────────────────────────────────────────────────────────────────────────┘
```

## Package map

| Package | Layer | Responsibility |
|---|---|---|
| `packages/core` | shared | CCIM Pydantic models (`ParsedFile`, `ParsedSymbol`, `ParsedReference`, `GraphNode`, `GraphEdge`), enums, exceptions, settings, logging. No framework imports. |
| `packages/ingestion` | A | `scanner` (safe walk, hashing, limits), `git` (HEAD/branch/remote via subprocess), `remote` (validated `https` clone), `pipeline` (full scan + revision publication), `service` (register/queue/execute scans). |
| `packages/parsers` | A | Language adapters emit shared declarations and reference facts. Java, JavaScript, and TypeScript use Tree-sitter; Python uses the standard-library AST; C and C++ use libclang. |
| `packages/resolvers` | A | Language-specific resolution produces shared graph relationships. Java can use the JavaParser Symbol Solver worker or lexical resolution; Python uses static bindings, JavaScript and TypeScript use explicit relative module bindings, and C/C++ use available compile commands or conservative fallback behavior. |
| `packages/storage` | A | SQLAlchemy 2 models (`models/core.py`, `models/analysis.py`, `models/llm.py`), store classes (`repositories/core.py`), engine/session factory. SQLite is supported for tests only. |
| `packages/graph` | A | `RevisionGraph` (MultiDiGraph keyed by edge id), queries (callers/callees/dependencies/dependents/path/impact), metrics, cached `GraphService`. |
| `packages/static_analysis` | A | Custom rules emit `findings` rows. Some rules use language-neutral metadata; Java-specific syntax rules apply only to Java. |
| `packages/git_intelligence` | A | `git log --numstat` indexing → `git_commits`/`git_file_changes`; hotspots; history explanation packet. |
| `packages/chunking`, `packages/embeddings` | B | Symbol-level chunks with graph metadata; `EmbeddingProvider` (`hashing` local, `openai` remote) with content-hash reuse across revisions. |
| `packages/retrieval` | B | Hybrid search (`hybrid-rrf-v2`), graph expansion, code discovery packet. |
| `packages/llm` | C | Provider adapters, typed tools, evidence and output schemas, versioned prompts, orchestration, validation, and evaluation. |
| `packages/graph_ml` | research | Type-level feature matrix + edge index export and a non-learned similarity baseline. Not in the query path. |
| `apps/api` | delivery | Thin FastAPI routes, response schemas, middleware (request id, API key, rate limit). |
| `apps/worker` | delivery | Optional Celery app running the same `execute_scan` code path. |

Dependency direction: `apps → packages.* → packages.core`. `packages/core` imports nothing from
its siblings; `packages/llm` reaches repository data only through registered tools.

## Scan pipeline

```text
resolve root ─► inspect git ─► [session 1] repository, analysis_run, revision(BUILDING)
    ─► [session 2] discover files ─► parse ─► persist files/symbols/versions
    ─► resolve ─► persist references + edges (CONTAINS, IMPORTS, CALLS, USES, EXTENDS,
       IMPLEMENTS, OVERRIDES) ─► static analysis ─► chunks + embeddings ─► git history
    ─► publish: previous ACTIVE → SUPERSEDED, this → ACTIVE; run SUCCEEDED
on failure ─► [session 3] revision FAILED, run FAILED (previous ACTIVE untouched)
```

Edges are created only for `RESOLVED` targets; unresolved/ambiguous/external call sites remain
as `symbol_references` rows with provenance (`resolver_name`, `resolver_version`, `evidence`).

Selected-file or folder refreshes read the selected paths from disk and retain stored source
for the other files. The combined snapshot is resolved again so dependencies from unchanged
files reflect edits and deletions. Candidate graphs stay unpublished until the scan succeeds.

## Revision model

- `Revision` is immutable once published; `commit_sha` is captured when the root is a Git checkout.
- Every artifact (files, symbol versions, references, edges, findings, chunks, embeddings,
  LLM telemetry) carries `revision_id`. Queries without an explicit revision resolve to the
  `ACTIVE` one; explicit unknown revisions fail with `REVISION_NOT_FOUND` rather than falling back.
- `Symbol` is the stable identity (`language:kind:qualified_name`, suffixed `#n` on collision);
  `SymbolVersion` is the per-revision representation. API `symbol_id` accepts either id.
- Published graphs are cached in-process (`GraphService`, LRU of 8 revisions).

## Security posture

- Analyzed repositories are untrusted: no code execution, no symlink following, path-traversal
  checks, size/count limits, binary detection, bounded Git subprocesses without a shell, hooks
  disabled on clone, `https` only, no embedded credentials, loopback/`.local` hosts rejected.
- The LLM sees only the evidence packet; repository text is flagged `untrusted_content`.
  Tools are read-only, schema-validated, revision-scoped and call-budgeted. Output is strict JSON
  validated against Pydantic, and every citation is checked against the packet.
- Source transmission policy: `DISABLED` / `METADATA_ONLY` (default; snippets redacted) /
  `SOURCE_ALLOWED` (required for outbound source snippets and hosted embeddings).
- Secrets live in environment variables; settings are masked in logs; prompts are never logged
  unless `LLM_LOG_PROMPTS=true`.
- Optional `API_KEYS` enforcement and per-key rate limiting on reasoning endpoints.

## Operational modes

| Concern | Default | Alternative |
|---|---|---|
| Database | PostgreSQL (pgvector image) | In-memory or file-backed SQLite for tests |
| Scan executor | FastAPI `BackgroundTasks` (`SCAN_EXECUTOR=background`) | Celery worker over Redis (`SCAN_EXECUTOR=celery`) |
| Embeddings | `hashing` (local, deterministic, 256-d) | `openai` embeddings via the same `EmbeddingProvider` interface |
| LLM | disabled | `fake` (offline), `openai`, `anthropic`, `gemini`, `ollama`, or `copilot` (VS Code bridge) |
| Java resolver | `auto` (worker jar when built, otherwise lexical fallback) | `lexical` or strict `javaparser`; Docker builds the jar with Maven/JDK and includes a headless JRE to run it |

Vector search streams stored vectors in batches and ranks them by exact cosine similarity.
Embeddings are reused by content hash. See the [language coverage guide](../setup-and-commands.md#dependency-coverage-by-language)
for resolver behavior and which calls may remain unresolved.
