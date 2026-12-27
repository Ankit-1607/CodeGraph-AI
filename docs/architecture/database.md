# Database schema

PostgreSQL is the source of truth (SQLAlchemy 2.x, Alembic). UUID primary keys, timezone-aware
timestamps, JSON (`JSONB` on PostgreSQL) for metadata. All analysis tables are revision-scoped
with cascading deletes from `revisions`. SQLite is used only by the test suite.

## Migrations

| Revision | Tables or schema changes |
|---|---|
| `0001_initial` | `repositories`, `revisions`, `analysis_runs`, `files`, `symbols`, `symbol_versions`, `symbol_references`, `edges` |
| `0002_analysis_tables` | `code_chunks`, `embeddings`, `findings`, `git_commits`, `git_file_changes`, `llm_requests` |
| `0003_scan_selection` | Adds nullable `analysis_runs.selection` for partial-refresh file and folder paths |

```bash
uv run alembic upgrade head        # DATABASE_URL from .env; ALEMBIC_DATABASE_URL overrides
uv run alembic downgrade base
```

CI applies `upgrade head → downgrade base → upgrade head` against PostgreSQL 18 (pgvector image)
and then runs a full scan to verify the ORM matches the migrated schema.

## Core tables

| Table | Purpose | Key constraints / indexes |
|---|---|---|
| `repositories` | registered repositories (`remote_url` or dev-only `local_path`) | — |
| `revisions` | immutable analyzed states: `commit_sha`, `branch_name`, `state ∈ BUILDING/ACTIVE/FAILED/SUPERSEDED`, `analysis_run_id` | `(repository_id, state)` |
| `analysis_runs` | job lifecycle: `status`, `stage`, timestamps, sanitized `error_code/message`, `stats` JSON, optional refresh `selection` | `(repository_id, status)` |
| `files` | per-revision files: normalized `path`, `language`, `content_hash`, `parse_status`, `package`, bounded `content`, `diagnostics` | unique `(revision_id, path)` |
| `symbols` | stable identity: `stable_key = language:kind:qualified_name[#n]` | unique `(repository_id, stable_key)` |
| `symbol_versions` | per-revision declaration: names, `signature`, `kind`, `visibility`, line/column range, `content_hash`, bounded `source_text`, `metadata` (modifiers, types, annotations) | unique `(revision_id, symbol_id)`; indexes on qualified name, kind, name, file |
| `symbol_references` | every syntactic reference with `reference_kind`, `resolution_status`, `confidence`, `target_symbol_version_id` (nullable), resolver provenance, `evidence` | `(revision_id, source)`, `(revision_id, status)` |
| `edges` | resolved relationships: `edge_type`, `resolution_status`, `confidence`, `reference_id` provenance | `(revision_id, source)`, `(revision_id, target)`, `(revision_id, edge_type)` |

`references` is a reserved word in SQL, hence `symbol_references`.

## Analysis tables

| Table | Purpose |
|---|---|
| `code_chunks` | structure-aware chunks (`chunk_type`, `content`, `content_hash`, `chunker_version`, metadata with package/class/signature/dependencies) per symbol version |
| `embeddings` | vectors per chunk: `embedding_model`, `dimensions`, `vector` (JSON array), `content_hash` for reuse across revisions |
| `findings` | normalized analyzer output: `source ∈ CUSTOM_RULE/STATIC_ANALYZER/AI_REVIEW`, `tool_name`, `tool_version`, `rule_id`, `severity`, location, `evidence`, `suggestion` |
| `git_commits` | per-repository commit metadata (`commit_sha`, parents, author identity as recorded by Git, timestamp, subject) |
| `git_file_changes` | per-commit file changes: `path`, `old_path`, `change_type`, `insertions`, `deletions` |
| `llm_requests` | telemetry only: task type, provider, model, prompt version, retrieval strategy, status, error code, tokens, latencies, evidence/tool counts, validation summary. **No prompts, evidence, or secrets.** |

## Storage policies

- `files.content` and `symbol_versions.source_text` are stored to make source retrieval
  revision-correct; both are bounded (`MAX_FILE_SIZE_BYTES`, `MAX_SYMBOL_SOURCE_CHARS`).
- Absolute filesystem paths are never canonical; `files.path` is repository-relative with `/`.
- Content hashes (`files`, `symbol_versions`, `code_chunks`) are the basis for incremental
  work; embeddings already reuse vectors for identical `(content_hash, model)`.
