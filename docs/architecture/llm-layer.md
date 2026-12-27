# LLM reasoning layer

The LLM is a core capability, but it works exclusively on evidence produced by Layers A and B.

```text
question ─► router (rules) ─► QueryService ─► ContextBuilder ─► tools (registry, read-only)
        ─► EvidencePacket (bounded, revision-scoped) ─► LLMProvider.generate_structured
        ─► parse (strict Pydantic) ─► validate citations ─► Answer + EvidenceReferences
        ─► llm_requests telemetry
```

## Provider abstraction

`packages/llm/interfaces.py` defines `LLMRequest`, `LLMResult`, the `LLMProvider` protocol and a
normalized error hierarchy (`LLMDisabledError`, `LLMConfigurationError`, `LLMAuthError`,
`LLMRateLimitError` ↻, `LLMTimeoutError` ↻, `LLMProviderError` ↻, `LLMInvalidOutputError`,
`LLMRefusalError`; ↻ = retryable with bounded backoff).

| Provider | Module | Notes |
|---|---|---|
| `fake` | `providers/fake.py` | Deterministic; builds grounded, schema-valid output from the packet. Supports scripted outputs/errors for tests. |
| `openai` | `providers/openai_provider.py` | Responses API over `httpx` (no SDK), `text.format = json_schema (strict)`, `store: false`, retries on 429/5xx/timeouts, `LLM_BASE_URL` for compatible gateways/local models. |
| `anthropic`, `gemini` | `providers/model_provider.py` | Hosted Claude and Gemini APIs using provider-specific structured requests. |
| `ollama` | `providers/model_provider.py` | Local model served by Ollama on a loopback address. |
| `copilot` | `providers/copilot_provider.py` | Local VS Code bridge forwards requests to the model selected in VS Code. |

`providers/factory.py` builds the provider from settings; `LLM_ENABLED=false` or
`LLM_SOURCE_POLICY=DISABLED` yields `LLMDisabledError` → HTTP 503 with a hint that deterministic
endpoints remain available. See the [README](../../README.md) for provider setup and source-sharing controls.

## Tool registry

`packages/llm/tools/registry.py` — every tool has a name, typed Pydantic request/response models,
and a handler; only read-only tools can be registered. `ToolContext` binds every call to one
repository and revision and enforces a call budget (default 32). Unknown tools, invalid input and
exhausted budgets raise typed errors.

| Tool | Source of truth |
|---|---|
| `resolve_symbol`, `search_symbols`, `get_symbol_source` | symbol store / file content |
| `get_callers`, `get_callees`, `get_dependencies`, `get_dependents`, `find_dependency_path`, `get_impact_analysis`, `get_graph_metrics` | graph service |
| `search_code` | hybrid retrieval (`hybrid-rrf-v2`) |
| `get_static_findings` | findings table |
| `get_git_history` | Git intelligence tables |

## Evidence packet (`schema_version = "1"`)

`packages/llm/schemas/evidence.py`. Fields: `packet_id`, `task_type`, `repository`
(`repository_id`, `repository_name`, `revision_id`, `commit_sha`), `target`, `secondary_target`,
`question`, `evidence[]`, `limitations[]`, `context_budget`, `retrieval_strategy_version`,
`source_policy`.

Evidence item types: `SYMBOL`, `SOURCE_SNIPPET`, `DEPENDENCY_EDGE`, `DEPENDENCY_PATH`,
`UNRESOLVED_REFERENCE`, `GRAPH_METRIC`, `CYCLE`, `IMPACT_NODE`, `STATIC_FINDING`, `GIT_CHANGE`,
`RETRIEVAL_RESULT`, `TEST_REFERENCE`. Each has a stable `evidence_id`, authoritative location
fields, `untrusted_content` (repository-authored text) and `redacted` flags.

`EvidenceBuilder` enforces `LLM_MAX_EVIDENCE_ITEMS`, `LLM_CONTEXT_BUDGET_TOKENS` and
`LLM_MAX_SNIPPET_LINES`, deduplicates, and records omitted items in `context_budget`.
`DEPENDENCY_EDGE.data` always carries `relationship`, `resolution_status`, `depth`, `direct`.

## Prompts and schemas

Prompts live in `packages/llm/prompts/*.md` and are versioned
(`dependency_explanation_v1+shared_system_v1`, `symbol_explanation_v1`, `architecture_explanation_v1`,
`impact_explanation_v1`, `code_discovery_v1`, `code_review_v1`, `git_explanation_v1`).
The shared system prompt states the grounding rules; task prompts list the expected sections.

Output schemas (`schemas/responses.py`, `RESPONSE_SCHEMA_VERSION = "1"`):

- `ExplanationOutput`: `task_type`, `summary`, `sections[{heading, content, evidence_ids, kind ∈ FACT|INTERPRETATION}]`, `limitations`, `confidence ∈ HIGH|MEDIUM|LOW|INSUFFICIENT_EVIDENCE`, `suggested_followups`.
- `ReviewOutput`: `summary`, `findings[{title, severity, file_path, start_line, end_line, symbol, evidence_ids, reasoning, suggestion, confidence, hypothesis}]`, `limitations`, `confidence`.

`json_schema_for()` emits strict schemas (`additionalProperties: false`, all properties required).

## Validation (application-enforced)

- Output must parse against the schema; otherwise `LLM_INVALID_OUTPUT` (logged as FAILED).
- Explanations: unknown `evidence_ids` are dropped. All model-written sections are labeled
  `INTERPRETATION` and confidence is capped at `MEDIUM`. A valid citation does not verify a
  claim; use the evidence packet or deterministic API for the underlying facts.
- Reviews: findings without valid evidence are rejected; findings whose location is not inside
  a cited item are re-anchored to the evidence. Model-written findings are hypotheses even when
  they cite a static analyzer. Use `/findings` for the analyzer's original output.
- `evidence_references` returned to clients are derived from the packet (authoritative
  locations), never from model text.

## Routing

`orchestration/query_router.py` classifies with rules (no model call). Intents that need a target
symbol (dependency, symbol, impact, review) fall back to `CODE_DISCOVERY` when none is given so
the user can pick a symbol; empty questions return `NEEDS_CLARIFICATION`.

## Policies and limits

| Setting | Effect |
|---|---|
| `LLM_SOURCE_POLICY` | `METADATA_ONLY` (default) redacts repository snippets, unresolved reference text, syntax diagnostic excerpts, and commit subjects. `DISABLED` blocks reasoning. Both reject hosted embeddings; `SOURCE_ALLOWED` opts in to sending source. Identifiers, paths, and user questions may still reach a configured reasoning provider. |
| `LLM_RATE_LIMIT_PER_MINUTE` | per API key / client IP on `/explanations/*`, `/questions`, `/reviews` (HTTP 429) |
| `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` | provider timeout and bounded retry |
| `LLM_MAX_OUTPUT_TOKENS` | passed to the provider |
| `LLM_LOG_PROMPTS` | debug-only prompt logging (off by default) |

## Telemetry

`llm_requests` records answer id, task, provider, model, prompt version, retrieval strategy,
status, error code, token counts, provider and total latency, evidence/tool counts, retries and a
validation summary with per-stage timings (`evidence`, `provider`, `validation`).

## Evaluation

`packages/llm/evaluation/` holds a labelled case set for the fixture repository (expected task,
symbols, relationships, abstention) and a runner measuring citation coverage, citation validity,
dependency accuracy, abstention, latency and token usage — reported per component.
`scripts/evaluate_llm.py --repository-id <uuid>` runs it against the configured provider
(`LLM_PROVIDER=fake` for an offline dry run). Real-provider runs are opt-in.
