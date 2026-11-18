# REST API

Base path: `/api/v1`. Interactive documentation with full request/response schemas is served at
`/docs` (OpenAPI). All ids are UUIDs. Errors use one shape:

```json
{"error": {"code": "SYMBOL_NOT_FOUND", "message": "..."}}
```

| Status | Codes |
|---|---|
| 400 | `INGESTION_ERROR`, `UNSAFE_PATH`, `TOOL_INPUT_INVALID`, other domain errors |
| 401 | `UNAUTHORIZED` (when `API_KEYS` is configured and `X-API-Key` is missing/invalid) |
| 404 | `REPOSITORY_NOT_FOUND`, `REVISION_NOT_FOUND`, `SYMBOL_NOT_FOUND`, `NOT_FOUND` |
| 422 | request validation (FastAPI) |
| 429 | `RATE_LIMITED` (reasoning endpoints) |
| 502 | `LLM_PROVIDER_ERROR`, `LLM_TIMEOUT`, `LLM_RATE_LIMITED`, `LLM_AUTH_ERROR`, `LLM_INVALID_OUTPUT`, `LLM_REFUSED` |
| 503 | `LLM_DISABLED` (deterministic endpoints keep working) |
| 500 | `INTERNAL_ERROR` (details only in server logs) |

Every response carries an `X-Request-Id` header (echoed if supplied).

## Revision scoping

Endpoints that read analysis data accept an optional `revision_id`. Without it the repository's
`ACTIVE` revision is used; an unknown or foreign revision returns 404 — there is no silent fallback.
Responses include `repository_id` and `revision_id` (and `commit_sha` where relevant).

## Repositories and scans

| Method | Path | Notes |
|---|---|---|
| `POST` | `/repositories` | `{url, branch}` (HTTPS only, no credentials) **or** `{local_path, folders?}` (requires `ALLOW_LOCAL_REPOSITORY_PATHS=true`). Nonempty repository-relative `folders` create/reuse a separate scoped index. 201. |
| `POST` | `/repositories/local-folders` | `{local_path, folder?, offset?}` lists one level of eligible child directories in pages, under the same local-path policy. |
| `POST` | `/repositories/{id}/local-folders` | `{folder?, offset?}` browses a registered local checkout under the same policy. |
| `GET` | `/repositories` · `/repositories/{id}` | includes `active_revision_id` and `scan_folders` |
| `DELETE` | `/repositories/{id}` | 204; permanently deletes only this index and its history. Leaves other indexes and source files untouched. Rejected while a scan is queued or running. |
| `GET` | `/repositories/{id}/revisions` | newest first; `state ∈ BUILDING/ACTIVE/FAILED/SUPERSEDED` |
| `POST` | `/repositories/{id}/scans` | 202 `{analysis_run_id, status: "QUEUED"}`; executed by background task or Celery. Optionally pass `{files?, folders?}` for a partial refresh of a previously published local index. |
| `GET` | `/repositories/{id}/analysis-runs` · `/analysis-runs/{run_id}` | `status`, `stage`, sanitized error, `stats` (files, symbols by kind, call resolution counts, edges by type, findings, chunks, embeddings reused, git commits) |

The scan ID returned by `POST` is the one attached to the revision. A claimed scan becomes
`RUNNING` before source preparation. A second API scan for the same repository is rejected while
one is queued or running. Stage updates during indexing are committed with the scan. With the
in-process background executor, polling the same API process can also return transient `progress`
with elapsed time, counts, last reported file, and a parsing-stage estimate when available.
Partial-refresh paths are relative to the checkout and must stay inside the original index
scope. Unselected files come from the active snapshot, not disk. The completed revision
contains a rebuilt dependency graph and does not claim to represent a single Git commit.

## Symbols (deterministic)

| Method | Path | Notes |
|---|---|---|
| `GET` | `/repositories/{id}/symbols` | filters `q` (name/qualified-name substring), `kind` (repeatable), `file_path`, pagination `limit/offset` |
| `GET` | `/repositories/{id}/symbols/{symbol_id}` | `symbol_id` may be a stable symbol id or a symbol-version id |
| `GET` | `…/symbols/{symbol_id}/source` | stored source, `context_lines ≤ 50` |
| `GET` | `…/symbols/{symbol_id}/dependencies` | `callers`, `callees` (CALLS), `dependencies`, `dependents` (dependency policy), `reference_status_counts`, `edge_policy` |
| `GET` | `…/symbols/{symbol_id}/transitive` | `direction=OUTGOING|INCOMING`, `depth ≤ 6`, `edge_types`, `limit ≤ 500`, `truncated`; `include_focus_coverage=true` adds status counts for references recorded on the selected symbol (not the entire neighborhood) |
| `GET` | `…/symbols/{symbol_id}/path?to={symbol_id}` | shortest dependency path |
| `GET` | `…/symbols/{symbol_id}/impact` | `depth ≤ 6`; `direct` / `transitive` affected symbols with the introducing edge and path; disclaimer |

Each relationship carries `edge_type`, `resolution_status`, `confidence`, `depth`, both
endpoints, and the call-site location (`site_file_path`, `site_start_line`, `site_end_line`).

## Architecture (deterministic)

| Method | Path | Notes |
|---|---|---|
| `GET` | `/repositories/{id}/architecture` | type metrics (`top`), package metrics, cycles, `edge_policy`, `definitions`, `algorithm_version` |
| `GET` | `/repositories/{id}/coupling` | same payload sorted by `fan_in + fan_out` |
| `GET` | `/repositories/{id}/cycles` | type- and package-level strongly connected components |

See [graph-model.md](../architecture/graph-model.md) for metric definitions.

## Search, findings, Git (deterministic)

| Method | Path | Notes |
|---|---|---|
| `POST` | `/repositories/{id}/search` | `{query, revision_id?, limit ≤ 50, expand_graph}` → ranked `hits` (lexical/vector provenance, RRF score) and graph `expansions`; `strategy_version` |
| `GET` | `/repositories/{id}/findings` | filters `symbol_id`, `severity` (repeatable); deterministic analyzer output only |
| `GET` | `/repositories/{id}/git-hotspots` | `since_days`, `limit`; change count, churn, authors, complexity findings, score + `definitions` |
| `GET` | `/repositories/{id}/git-history?path=` | commits touching a path |

## Reasoning (LLM; requires `LLM_ENABLED=true`)

All reasoning endpoints return the same `AnswerResponse`:

```json
{
  "answer_id": "...", "repository_id": "...", "revision_id": "...", "commit_sha": "...",
  "task_type": "DEPENDENCY_EXPLANATION", "status": "COMPLETED | INSUFFICIENT_EVIDENCE | NEEDS_CLARIFICATION",
  "routing": {"task_type": "...", "reason": "..."},
  "answer": {"summary": "...", "sections": [{"heading": "...", "content": "...", "evidence_ids": ["ev-edge-3"], "kind": "INTERPRETATION"}],
             "limitations": ["..."], "confidence": "MEDIUM"},
  "evidence_references": [{"evidence_id": "ev-edge-3", "type": "DEPENDENCY_EDGE", "symbol": "...", "file_path": "...", "start_line": 22, "end_line": 22}],
  "evidence_packet": null,
  "validation": {"valid": true, "warnings": [], "dropped_evidence_ids": [], "downgraded_sections": [], "rejected_findings": []},
  "model_metadata": {"provider": "openai", "model": "...", "prompt_version": "dependency_explanation_v1+shared_system_v1",
                     "input_tokens": 0, "output_tokens": 0, "provider_latency_ms": 0, "total_latency_ms": 0, "tool_calls": 6}
}
```

Set `include_evidence_packet: true` to receive the full packet the model saw.

| Method | Path | Body |
|---|---|---|
| `POST` | `…/symbols/{symbol_id}/explanations/dependencies` | `{revision_id?, secondary_symbol_id?, depth ≤ 4, include_callers, question?, include_evidence_packet}` |
| `POST` | `…/symbols/{symbol_id}/explanations/symbol` | `{revision_id?, question?, include_evidence_packet}` |
| `POST` | `…/symbols/{symbol_id}/explanations/impact` | `{revision_id?, depth ≤ 4, question?, include_evidence_packet}` |
| `POST` | `/repositories/{id}/explanations/architecture` | `{revision_id?, question?, include_evidence_packet}` |
| `POST` | `…/symbols/{symbol_id}/reviews` | `{revision_id?, question?, include_evidence_packet}` → `answer.findings[]` (evidence-linked, `hypothesis` flag) |
| `POST` | `/repositories/{id}/questions` | `{question, revision_id?, target_symbol_id?, secondary_symbol_id?, include_evidence_packet}`; routed to dependency / symbol / architecture / impact / review / discovery / history |

## Authentication and limits

- When `API_KEYS` is set, every `/api/v1` request must send `X-API-Key` (constant-time compare).
- Reasoning endpoints are rate limited per key/IP (`LLM_RATE_LIMIT_PER_MINUTE`, default 30).
- Traversal depth, result counts, snippet sizes and evidence budgets are capped server-side.
- No endpoint executes repository code or writes to analyzed repositories.
