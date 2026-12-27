# CodeGraph AI

AI-powered codebase intelligence and architecture analysis platform.

Deterministic code intelligence first (parsing, semantic resolution, dependency graph,
PostgreSQL persistence); retrieval second; evidence-grounded LLM reasoning last.

```text
Repository → Tree-sitter → CCIM → PostgreSQL → Dependency graph → Retrieval
          → Evidence packet → LLM (typed tools, strict schema) → Citation validation → Answer
```

- Architecture: [docs/architecture/overview.md](docs/architecture/overview.md),
  [graph model & metrics](docs/architecture/graph-model.md), [database](docs/architecture/database.md),
  [LLM layer](docs/architecture/llm-layer.md)
- API reference: [docs/api/README.md](docs/api/README.md)
- Specifications (kept outside this tree): `CODEGRAPH_AI_MASTER_PROJECT_SPEC.md`,
  `CODEGRAPH_AI_LLM_IMPLEMENTATION_ROADMAP.md`

## Capabilities

| Area | What works today |
|---|---|
| Ingestion | Local repositories (CLI / dev API), remote `https` Git clones (validated URL, shallow, no hooks), ignore rules, size/count limits, symlink and path-traversal protection |
| Parsing | Java, Python, C, C++, JavaScript/JSX, and TypeScript/TSX, including mixed repositories; symbols, source locations, use sites, and parse diagnostics |
| Resolution | JavaParser worker with lexical fallback for Java; Python AST bindings, libclang for C/C++, and explicit relative ES module bindings for JavaScript/TypeScript. Uncertain targets are not added as graph edges. |
| Storage | PostgreSQL (pgvector image) via SQLAlchemy 2 + Alembic; revision-scoped files, symbols, symbol versions, references, edges, findings, chunks, embeddings, Git history, LLM telemetry |
| Graph | Callers/callees, direct/transitive dependencies and dependents, shortest dependency path, bounded impact analysis, fan-in/out, PageRank, betweenness, Ca/Ce/instability, cycles (type and package level) |
| Retrieval | Lexical + vector search fused with Reciprocal Rank Fusion, graph expansion, structure-aware chunks, deterministic local embeddings (or OpenAI) |
| Static analysis | Custom Tree-sitter Java rules (complexity, method length, parameters, empty catch, god class, cyclic dependency, syntax errors) normalized into findings |
| Git intelligence | Commit/file-change indexing, change frequency, churn, hotspots |
| LLM reasoning | Dependency, symbol, architecture, impact, discovery, review and history explanations — configurable hosted, local, VS Code Copilot, or offline demo provider; typed read-only tools, bounded evidence, validated citations, source-transmission policy, and telemetry |
| Operations | Request ids, optional API-key auth, rate limiting on reasoning endpoints, Dockerfile + Compose (API, worker, PostgreSQL, Redis), CI (lint, tests, migrations against PostgreSQL) |

## Prerequisites

- Python 3.12+ (3.14 is used for development; see `.python-version`)
- [uv](https://docs.astral.sh/uv/) — `python -m pip install --user uv`
- Git
- PostgreSQL 16+ (Docker Compose provided; a native install also works). Tests use in-memory SQLite.
- Docker (optional; needed for `docker compose`)
- JDK 17+ and Maven 3.9+ (optional; required only to build the JavaParser Symbol Solver worker; Docker builds it and includes a headless JRE)

## Quick start

```bash
uv sync                                   # creates .venv, installs the project (editable)
cp .env.example .env                      # set DATABASE_URL (and LLM_* if you want explanations)
docker compose up -d postgres redis       # or point DATABASE_URL at your own PostgreSQL
uv run alembic upgrade head               # create the schema

# Optional: enable compiler-backed Java call resolution
mvn -f packages/resolvers/java/worker/pom.xml -DskipTests package
# Default JAVA_RESOLVER_MODE=auto uses the worker when the jar exists; otherwise lexical fallback.
# JAVA_RESOLVER_MAX_FILES / JAVA_RESOLVER_MAX_SOURCE_BYTES bound worker staging; strict mode errors, auto falls back.

# Index a local repository and print the scan summary
uv run python scripts/scan_local_repo.py ./path/to/project

# Run the API
uv run uvicorn apps.api.main:app --reload
```

- `http://127.0.0.1:8000/` → repository explorer
- `GET http://127.0.0.1:8000/health` → `{"status":"ok"}`
- `http://127.0.0.1:8000/docs` → OpenAPI UI for API development

If `uv` is not on your `PATH`, use `python -m uv <command>`.

### Run the local explorer and index from the browser

From the CodeGraph AI checkout in PowerShell, with Python, `uv`, and Docker available:

```powershell
uv sync
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Set DATABASE_URL in .env to your local PostgreSQL connection.
docker compose up -d postgres             # skip for a native PostgreSQL instance
uv run alembic upgrade head
$env:ALLOW_LOCAL_REPOSITORY_PATHS = "true"
$env:SCAN_EXECUTOR = "background"
$env:LLM_ENABLED = "false"
$env:EMBEDDING_PROVIDER = "hashing"
uv run uvicorn apps.api.main:app --host 127.0.0.1 --port 8000
```

Leave `API_KEYS` unset and open <http://127.0.0.1:8000/>. Expand **Index a local checkout**
and enter its path on the machine running CodeGraph AI. To try the fixture, get its path with
`(Resolve-Path .\tests\fixtures\fixture-java-project).Path`. Click **Index entire checkout**, or
use **Browse folders** and check one or more repository-relative folders (for example,
`src/main/java/com/example/service` and `src/main/java/com/example/model`). A scoped index has
its own entry in the repository selector and never replaces the full index. Selected folders
are analyzed together; calls to excluded source may remain unresolved. The scanner still
applies its normal file limits and ignore rules.

The Repository section shows the current stage, elapsed time, and, when the scanner reports
them, file counts and the last reported file. After enough parsing samples it shows a rough
**parsing-only** ETA; there is no reliable full-scan ETA. Live file and stage details are
best-effort for a single API process using `SCAN_EXECUTOR=background`; another process or a
Celery worker will show the persisted scan status instead. A previous successful snapshot
remains usable while a rescan runs or if it fails.

To pick up local edits, select an existing local index and click **Update selected files or
folders**. Enter checkout-relative source paths, use the open symbol's file, or select folders
in the picker. A scoped index only accepts paths inside its original scope. To remove a
deleted file or folder from the index, enter its former path. Unselected files keep their
stored contents, even if they have changed on disk. CodeGraph AI reparses the combined
snapshot and rebuilds dependencies so calls from unchanged files stay accurate. This is a
selective disk refresh, not a guarantee of a fast incremental build.

To remove indexed data, select an index and click **Delete index**. Confirm the deletion to
remove its revisions, scan history, and other indexed data from CodeGraph AI. This does not
delete checkout files or other full or scoped indexes. Deletion is blocked while that index
has a queued or running scan.

Once the fixture scan completes, search for `processPayment`. Open **PaymentService.processPayment(Order)**, not the overload
with `String`, then select **OrderService.processOrder** under **Callers**. **Callees** lists
outgoing resolved calls; **Impact** lists known code that could be affected by a change.

In **Callers** or **Callees**, the graph starts one hop from the selected symbol. Arrows
point from caller to callee. Select a node to refocus, or select an arrow to inspect its
call-site locations and stored source. **Expand one level** goes up to three hops, with a
limit of 24 recorded calls per neighborhood; the explorer flags truncated results.
Switch to **List** for the same endpoints and call sites in a keyboard-friendly view.
The graph only shows resolved internal calls. Direct self-calls at the focus are omitted.
For types, edges attach to the actual calling or called members, and calls within the
selected type are omitted.

Focus the search box to open the suggestions dropdown. Name search matches anywhere in the
name, ignoring case (for example, `yment` matches `processPayment`). Click a suggestion or
use the arrow keys and Enter to fill the search box. Press **Search** to see results, then
choose a result to open it. Press Escape to close the dropdown. **Feature description** shows example
queries and accepts free text for ranked retrieval; try `process an order payment`.
There is no LLM requirement. Keep `LLM_ENABLED=false` and `EMBEDDING_PROVIDER=hashing` for
offline use. Source shown in the explorer comes from the stored snapshot, not arbitrary
filesystem paths.

The browser explorer is for local loopback use with `API_KEYS` unset and does not bypass
existing API authentication. Do not expose this configuration on a shared network; shared
deployments need repository-scoped authorization.

### Dependency coverage by language

Index a mixed checkout the same way as Java. Search, source, call sites, dependency
graphs, impact, and selected-file refresh use the same snapshot for all languages.
The completed scan reports resolver coverage and limitations.

- **Python:** Direct calls, explicit imports and aliases, and class bases in
  repository-root or `src` layouts. Dynamic dispatch, star imports, and runtime
  `sys.path` changes are not inferred.
- **C and C++:** Place an existing `compile_commands.json` in the checkout root or
  its `build` folder for configured resolution, including C++ overload selection.
  CodeGraph does not execute compile commands. It accepts language standards,
  macro flags, and checkout-relative include paths from supported commands. Clang
  reads only indexed sources, not system headers or unindexed generated headers.
  Without usable settings, CodeGraph still indexes symbols and source, and links
  only confirmed local static calls and indexed includes. Bare `.h` files are
  indexed as C; use `.hpp`, `.hh`, or `.hxx` for C++ headers.
- **JavaScript and TypeScript:** Direct calls and explicit relative ES module
  bindings. CommonJS, package/path aliases, dynamic imports, re-exports, and
  runtime dispatch are not resolved.

Java-specific static rules remain Java-only. Shared metadata-based checks and
parse diagnostics are still available where applicable.

### Ask the first question

In the explorer, open a symbol and expand **Ask about this**. Pick a starter or type a
question, then press **Ask**. The request uses the selected repository, snapshot, and
symbol. The panel separates AI interpretation from indexed evidence; a citation does
not prove a claim. Select an evidence link to inspect the source, call, or finding behind
it. Missing or withheld evidence is listed under **Limitations**.

#### Choose a reasoning provider

From the application directory, copy `reasoning.example.xml` to `reasoning.local.xml`
(`Copy-Item reasoning.example.xml reasoning.local.xml` in PowerShell). Replace the
`<reasoning>` element with **one** of these examples and restart the API:

```xml
<reasoning enabled="true" provider="fake" />
<reasoning enabled="true" provider="openai" model="gpt-4.1-mini" apiKeyEnv="OPENAI_API_KEY" />
<reasoning enabled="true" provider="anthropic" model="claude-sonnet-4-6" apiKeyEnv="ANTHROPIC_API_KEY" />
<reasoning enabled="true" provider="gemini" model="gemini-2.5-flash" apiKeyEnv="GEMINI_API_KEY" />
<reasoning enabled="true" provider="ollama" model="qwen2.5:7b" baseUrl="http://127.0.0.1:11434" />
<reasoning enabled="true" provider="copilot" apiKeyEnv="CODEGRAPH_COPILOT_TOKEN" />
```

| XML attribute | Accepted values and defaults |
| --- | --- |
| `enabled` | `true` or `false`. Defaults to `false`. |
| `provider` | `fake` (offline demo), `openai`, `anthropic` (Claude API), `gemini`, `ollama`, or `copilot` (VS Code bridge). |
| `model` | Required for OpenAI, Anthropic, Gemini, and Ollama. Use an exact model ID available to your account or installed in Ollama. Optional for `fake`; omit for Copilot and choose a model in VS Code. |
| `apiKeyEnv` | Name of a server-side variable. Recommended: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, or `CODEGRAPH_COPILOT_TOKEN`, respectively. Omit for Ollama and `fake`. |
| `baseUrl` | Optional for Ollama (default `http://127.0.0.1:11434`) and Copilot (default `http://127.0.0.1:8769`) only. Use a loopback HTTP address with an explicit port and no path or credentials. The hosted adapters use their official endpoints. |
| `sourcePolicy` | `METADATA_ONLY` (default), `SOURCE_ALLOWED`, or `DISABLED`. |

For hosted providers, set the named variable in the API process environment or in
the private `.env` next to the app (for example, `ANTHROPIC_API_KEY=your-key`).
The XML contains the variable **name**, never the key, and neither file should be
shared. Pick a model your account can use that supports structured JSON output.
For Ollama, run Ollama locally and pull the configured model first
(`ollama pull qwen2.5:7b`). Ollama accepts only a loopback address; run the API
directly on the same host. There is no automatic fallback to a hosted provider.

The default `sourcePolicy="METADATA_ONLY"` sends the question and indexed context
such as names and relationships, but not indexed source snippets. Add
`sourcePolicy="SOURCE_ALLOWED"` only if you intend to send bounded source snippets
to the configured model. Don't paste sensitive data into a hosted question.
`sourcePolicy="DISABLED"` or `enabled="false"` turns reasoning off without
affecting search or the dependency graph. The fake provider works offline.

Without XML, `LLM_ENABLED`, `LLM_PROVIDER`, `LLM_MODEL`, `LLM_BASE_URL`, and
`LLM_SOURCE_POLICY` still work. Use `REASONING_API_KEY` for reasoning credentials;
OpenAI also accepts the legacy `LLM_API_KEY`. XML takes precedence for provider selection, model,
endpoint, key and source policy as a group. To use another XML path, set
`CODEGRAPH_REASONING_CONFIG` in the API process environment. The XML API key is
for reasoning only and doesn't change embedding settings. `LLM_TIMEOUT_SECONDS`,
`LLM_MAX_OUTPUT_TOKENS`, and `LLM_MAX_RETRIES` are still environment settings, not XML
attributes. Copilot requests aren't automatically retried, and the VS Code model
controls its actual output budget.

For a containerized API with a hosted provider or `fake`, use Docker Compose 2.24+
and run `docker compose -f docker-compose.yml -f docker-compose.reasoning.yml --profile app up -d --build`.
The override mounts `reasoning.local.xml` read-only and passes keys from `.env`
to the API. Recreate the API after changing the XML or `.env` (use the same
command with `--force-recreate api`).

#### Use your VS Code Copilot sign-in

The optional bridge lets you ask from the browser using a model available to your
signed-in VS Code Copilot account. It doesn't open a coding-agent session,
read editor files, execute tools, or reuse a GitHub PAT. Copilot may process
prompts remotely; the same source policy applies.

1. In desktop VS Code 1.95 or later, open **Extensions → … → Install from VSIX…**
   and select the CodeGraph AI bridge `.vsix` included with the build. Opening a
   checkout alone does not install a VS Code extension. If VS Code requests a
   reload, reload the window.
2. Open a trusted workspace and run **CodeGraph AI: Open with Copilot** from the
   Command Palette. The extension uses an open CodeGraph checkout or asks for the
   CodeGraph installation folder (not the repository you want to index).
   If the installation has no `.venv`, pick an existing interpreter with CodeGraph
   dependencies in the file dialog. Approve access and choose a model.
3. The extension starts the local bridge and API, then opens the correct browser
   tab. Use **Ask about this** there. No port configuration, token copying, Copilot
   key, or manual XML edit is needed.

The extension passes a fresh token directly to its own API process and uses
`vscode-bridge/copilot.launch.xml` (`METADATA_ONLY`) instead of `reasoning.local.xml`.
It uses local hashing embeddings, and the bridge listens on `127.0.0.1:8769`.
The launcher prefers <http://127.0.0.1:8000/> and automatically picks a free local
port if another process owns it. It doesn't stop or switch an existing standalone
API, so use the tab opened by the Copilot launcher rather than an older tab.
Use the same `DATABASE_URL` (including any schema options) to keep the existing
indexes available. Use **CodeGraph AI: Stop Copilot Session** or close the
Extension Development Host to stop the extension-managed instance. This workflow
is for local use, not the Compose app profile or a shared deployment.
The Anthropic adapter uses an API key; it does not reuse a Claude Code login.
Antigravity sign-in is not supported.

**For build maintainers:** Run `npm --prefix vscode-bridge run package` to produce
the `.vsix` in `vscode-bridge`. Ship it alongside the CodeGraph application files.
A future installer should provision the Python dependencies into the app's `.venv`
and configure PostgreSQL. It can offer to install the VSIX with user consent
(`code --install-extension <path-to-vsix>`), or give users the VS Code menu instructions
above. The VSIX is the bridge only; it does not bundle the database or the Python app.

To rerun the offline checks from the application directory:

```powershell
uv run pytest tests\unit\test_config.py tests\unit\test_llm_providers.py tests\integration\test_llm_dependency_explanation.py tests\api\test_explorer.py
npm --prefix vscode-bridge test
```

The REST API remains available:

```bash
REPO=<repository_id from the scan output>
# find a symbol
curl "localhost:8000/api/v1/repositories/$REPO/symbols?q=OrderService&kind=CLASS"
# deterministic facts (no LLM involved)
curl "localhost:8000/api/v1/repositories/$REPO/symbols/<symbol_id>/dependencies"
# evidence-grounded explanation (requires LLM_ENABLED=true and a provider)
curl -X POST "localhost:8000/api/v1/repositories/$REPO/symbols/<symbol_id>/explanations/dependencies" \
     -H 'content-type: application/json' -d '{"include_evidence_packet": true}'
```

### Investigate a bug or feature and review a diff

After selecting a repository with a completed snapshot, open **Investigate a bug
or feature**. Choose **Bug report** or **Feature request**. Enter expected and
actual behavior, reproduction steps or a failing test; for a feature, describe
acceptance criteria and constraints. Open a relevant symbol or enter a class,
method, or search phrase to narrow the investigation.

You can import a text-based PDF (up to 2 MiB; first 10 pages and 6,000 characters).
Extraction happens on the CodeGraph server, not at the model provider. Review
and redact the editable preview before consenting to send the report to the
configured provider. Scanned/image-only and encrypted PDFs are not supported;
paste the relevant text instead. Jira import is not included.

The result distinguishes indexed evidence from model hypotheses, and lists
suggested checks or missing information. A proposed unified diff is restricted
to exact original lines in existing indexed source files. It requires
`sourcePolicy="SOURCE_ALLOWED"`; with a hosted provider that shares bounded
indexed source snippets. With `METADATA_ONLY`, you can still investigate but
cannot obtain a diff. The offline `fake` provider exercises the evidence UI;
it does not generate genuine fixes or feature implementations.

Generating a proposal doesn't edit, commit, execute, or benchmark anything.
Confirm the proposal against your current checkout, run the suggested tests
manually, and measure performance before making optimization claims.

Review changes file by file. Expand or collapse each file to see its hunks,
old and new line numbers, and additions and deletions. Open **Edit unified diff**
to make changes; the preview updates as you type. **Download .diff** saves
exactly the current draft. The preview does not validate whether a patch can
be applied. To ask the AI for a revision, enter a follow-up and approve sending
the original report and current draft, including your edits. The new proposal is still anchored to
the same indexed snapshot. You can restore the previous draft after a successful
revision. Download drafts you want to keep before switching repositories or
reloading the page.

The header's **Theme** picker offers **System** (the default), **Light**, and
**Dark**. Your choice is remembered in the same browser and app origin.

To enable **Apply reviewed diff to checkout**, run the API on loopback in
development with `ALLOW_LOCAL_REPOSITORY_PATHS=true` and `ALLOW_LOCAL_PATCH_APPLY=true`.
Review the exact draft and confirm before CodeGraph writes to the indexed Git
checkout. Only existing tracked supported source files from the active snapshot are eligible.
CodeGraph refuses staged, dirty or stale target files and requires the diff to
pass Git's check first. Don't edit or switch the checkout during application.
Changes are left unstaged and uncommitted. No tests or benchmarks run, and the
index is unchanged until you refresh it. Keep this setting off for shared servers.

Focused checks: `uv run pytest tests/api/test_explorer.py tests/integration/test_llm_dependency_explanation.py`.

### Verify a scan without an LLM (PowerShell)

From the project directory, copy the example environment file if you do not already have one.
Keep `LLM_ENABLED=false` and `EMBEDDING_PROVIDER=hashing` for local-only analysis.

```powershell
uv sync
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up -d postgres
uv run alembic upgrade head
uv run python .\scripts\scan_local_repo.py .\tests\fixtures\fixture-java-project
uv run uvicorn apps.api.main:app --host 127.0.0.1 --port 8000
```

If using native PostgreSQL instead of Docker, skip the Compose command. As a PostgreSQL
administrator, create a login role and database (skip these if they already exist):

```sql
CREATE ROLE codegraph LOGIN;
\password codegraph
CREATE DATABASE codegraph OWNER codegraph;
```

Run these in `psql -U postgres -d postgres`, then set `DATABASE_URL` in `.env` to
`postgresql+psycopg://codegraph:<password>@localhost:5432/codegraph` (URL-encode special
characters in the password). Redis is not needed for this smoke test.

Copy the **Repository id** printed by the scanner. In a second PowerShell window:

```powershell
$repo = '<repository id>'
$api = "http://127.0.0.1:8000/api/v1/repositories/$repo"
$symbols = Invoke-RestMethod "$api/symbols?q=processOrder&kind=METHOD"
$method = $symbols.items | Select-Object -First 1
Invoke-RestMethod "$api/symbols/$($method.symbol_id)/dependencies"
Invoke-RestMethod "$api/architecture"
```

The fixture scan should report `SUCCEEDED` (one deliberately broken file produces parse
diagnostics). The dependency response for `processOrder` should show a resolved call to
`PaymentService.processPayment`; the architecture response should report ten types. Repeat the
scan command with an absolute path to your Java checkout to analyze it.

Without an LLM, use typed endpoints for dependencies, paths, impact, cycles, findings, and
Git history. `POST /search` accepts text and returns ranked symbols, not a narrative answer.
`POST /questions` and `/explanations/*` require reasoning to be enabled. With a hosted provider,
the default `METADATA_ONLY` policy redacts snippets; `SOURCE_ALLOWED` explicitly permits sending
source chunks or snippets. Model explanations are interpretations, not verified facts.

### Full stack in Docker

```bash
docker compose --profile app up --build     # api (migrations + uvicorn) + celery worker + infra
```

## Development

```bash
uv run pytest                      # unit, integration (SQLite), API, LLM (fake provider)
uv run ruff check . && uv run ruff format --check .
uv run python scripts/test_parser.py path/to/File.java      # inspect parser output
uv run python scripts/evaluate_llm.py --repository-id <uuid> # LLM evaluation set (citation coverage, recall, latency)
```

Optional dependency groups: `uv sync --group worker` (Celery). Real-provider smoke tests are
opt-in: set `LLM_PROVIDER=openai`, `LLM_MODEL`, `LLM_API_KEY` and run the evaluation script.
The Java worker integration tests run when the worker jar exists; CI builds it with Maven first.
To exercise a scan with more than 65,535 resolved references and verify rollback after a
publication failure, set `CODEGRAPH_TEST_POSTGRES_URL` to a `postgresql+psycopg://` test
database whose user can create schemas, then run:

```powershell
uv run pytest tests\integration\test_large_postgres_scan.py
```

The tests use temporary schemas and generated Java sources; no private repository is needed.

### Browser end-to-end tests

Run the Chromium suite from the repository root with Node.js 22 or newer, Git, and `uv`:

```powershell
uv sync --locked
npm ci --prefix tests/e2e
npm exec --prefix tests/e2e -- playwright install chromium
npm test --prefix tests/e2e
```

On Linux, use `playwright install --with-deps chromium` to install browser system dependencies
too. Playwright starts its own loopback server on port 8765 (override with `CODEGRAPH_E2E_PORT`)
with temporary SQLite storage, generated Git checkouts, and a deterministic fake AI provider.
It does not use a running Explorer, private repository, or real provider credentials.

The suite covers mixed-language indexing, invalid checkout paths, folder selection and partial
refresh, search and dependency navigation, index deletion, themes, AI answers and provider
errors, PDF import, and reviewing, editing, downloading, and revising a diff. It checks that
applying a diff requires approval and does not overwrite local edits. CI runs it separately
from pytest; live Copilot and hosted AI are not part of this suite.
Open the HTML report and failure traces with
`npm exec --prefix tests/e2e -- playwright show-report tests/e2e/playwright-report`.
Expand a scenario in the report to see its **Given / When / Then** steps.

#### Writing Gherkin UI scenarios

1. Add a `Scenario` to a `.feature` file under [features/explorer](tests/e2e/features/explorer),
   or create a new `.feature` file there. Start with `Given` for setup, `When` for a user
   action, and `Then` for the expected result. Use `Scenario Outline` and `Examples` to
   run the same flow with different inputs, as in [theme.feature](tests/e2e/features/explorer/theme.feature).
2. Reuse an existing step by matching its wording from [explorer.steps.js](tests/e2e/steps/explorer.steps.js).
   Quoted arguments such as `"app"` can vary where the step uses `{string}`. Add a JavaScript
   step definition under [steps](tests/e2e/steps) only when none matches the behavior.
3. Run `npm run test:bdd --prefix tests/e2e`. To run one scenario, append
   `-- --grep "Only the selected folder is searchable"`.

The test command generates Playwright specs from the feature files with `playwright-bdd`.
Do not edit or commit `.features-gen`. The standard `npm test --prefix tests/e2e` command
runs both Gherkin scenarios and the existing JavaScript UI tests.

### Benchmarking Java ingestion

Set `CODEGRAPH_BENCH_POSTGRES_URL` to a `postgresql+psycopg://` test database whose user can
create schemas. Run the benchmark separately from the normal suite:

```powershell
uv run python -m scripts.benchmark_scan --files 1200
```

It generates Java files with cross-file calls and one deliberately unresolved call per file.
The benchmark uses a temporary database schema and measures a first scan, an unchanged rescan,
and a one-file edit that retargets a known call. It verifies active revisions and call sites
before removing the schema. Its JSON lines include total wall time (including setup), stage
times, workload counts, and the scan process's peak resident memory, excluding PostgreSQL and
child processes. Each scan runs in a fresh Python process. Static analysis, local hashing
embeddings, and Git history are enabled; Java resolution is explicitly lexical.

The 1,200-file workload used 3,523,920 source bytes (3,523,917 after the edit), 13,200
symbols, 80,400 references, and 91,200 edges. Each completed scan had 76,800 resolved calls
and 1,200 unresolved calls; the benchmark verified the edited call target and exact locations.
Measurements were taken on Windows 11, a Core i7-1365U with 32 GB RAM, Python 3.14.5,
psycopg 3.3.6, and local PostgreSQL 18.6. The baseline is commit `7158508`.

| Scan | Baseline wall | Tuned wall | Baseline graph stage | Tuned graph stage | Baseline peak RSS | Tuned peak RSS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First | 127.9 s | 83.0 s | 40.4 s | 28.7 s | 926 MiB | 587 MiB |
| Unchanged | Cancelled after >12 min | 61.0 s | — | 24.9 s | — | 588 MiB |
| Edited | Not reached | 71.6 s | — | 24.6 s | — | 596 MiB |

| Stage (seconds) | Baseline first | Tuned first | Tuned unchanged | Tuned edited |
| --- | ---: | ---: | ---: | ---: |
| Discovery | 33.524 | 14.481 | 0.704 | 1.589 |
| Parsing and symbol persistence | 11.378 | 12.919 | 8.445 | 9.871 |
| Resolution | 0.949 | 0.642 | 0.680 | 1.535 |
| Graph persistence | 40.399 | 28.710 | 24.872 | 24.578 |
| Static analysis | 6.888 | 8.218 | 12.815 | 15.576 |
| Indexing | 33.036 | 16.297 | 12.119 | 16.853 |
| Git history | 0.374 | 0.471 | 0.264 | 0.386 |
| Publishing | 0.091 | 0.014 | 0.010 | 0.011 |

First-scan graph time fell 29% and peak RSS fell 37%, exceeding the 25% targets. All
three tuned scans took 215.6 seconds total, more than 74% below even the elapsed time
of the two baseline attempts. There is no completed baseline aggregate: the unchanged
scan was cancelled in static analysis after a PostgreSQL cursor plan repeatedly scanned
references by revision instead of looking them up by reference primary key. Discovery
wall time varied on this host; no discovery optimization was made. The tuned path uses
bounded, transactional PostgreSQL `COPY` for graph writes and reuses the loaded graph
for static analysis and chunking. All three scans still perform full analysis.

To scan a local checkout without sending source to a remote embedding provider, use a
dedicated local PostgreSQL database upgraded with `uv run alembic upgrade head`, then run:

```powershell
$env:JAVA_RESOLVER_MODE = "lexical"
$env:LEXICAL_SCAN_BATCH_FILES = "128"
$env:EMBEDDING_PROVIDER = "hashing"
$env:MAX_REPOSITORY_FILES = "150000"  # adjust to cover the checkout
uv run python -m scripts.scan_local_repo 'C:\path\to\checkout'
```

The CLI prints stage, elapsed time, and counts to stderr. Discovery reports files inspected,
including skipped files, without a separate pass to count the checkout. Check the discovery skip reasons and
semantic resolver coverage before interpreting a successful scan as full coverage.
Programmatic callers can subscribe to structured events with `scan_local_repository(...,
on_progress=callback)`; the publishing completion event is sent after the transaction commits.

`LEXICAL_SCAN_BATCH_FILES` is opt-in (`0` uses the original path; set `1` to `500` to enable
batching). It requires `JAVA_RESOLVER_MODE=lexical`; `auto` and `javaparser` are not silently
downgraded. Mixed repositories use the same batching: Java uses its lexical resolver,
while the other languages keep their own resolution rules. The scanner parses and persists
each batch, spools parsed records to disk, and resolves references against repository-wide
declarations. For C/C++, it stages indexed source on disk before parsing so includes use
the same snapshot.
With PostgreSQL and psycopg, symbol and graph batches use transactional `COPY`.
Explorer refreshes read retained source from the previous revision in batches too.
They still re-resolve the combined snapshot, including callers outside the selected paths.
Static analysis builds only the type-level graph it needs; chunking and embeddings also run
in batches. The declaration index and type graph still grow with the repository, so this is
not a fixed RAM limit. Allow temporary disk space and keep the checkout unchanged during the
scan. The new revision is not published unless every stage succeeds.

Graph query endpoints still use the existing in-memory graph loader; ingestion batching
does not reduce their memory use.

During indexing, batched scans report files processed after each completed batch. Chunk
dependencies are fetched by source symbol, using bounded PostgreSQL index probes rather
than repeatedly joining the entire revision. Cross-file dependency names are still included.

Run `uv run pytest tests\integration\test_batched_lexical_scan.py` to compare a one-file
batch scan with the original path, including reference locations, overloaded and inherited
calls, findings, and chunk contents.

## Repository layout

```text
apps/api/             FastAPI app, routes (thin), schemas, middleware
apps/worker/          Celery app (optional executor; same scan code as the API background task)
packages/core/        CCIM domain models, enums, exceptions, config, logging — no framework deps
packages/parsers/     Language adapters for Tree-sitter, Python AST, and libclang
packages/resolvers/   Cross-file resolution with explicit resolution status
packages/ingestion/   File discovery, Git metadata, remote clone, scan pipeline, scan service
packages/storage/     SQLAlchemy models and data-access stores
packages/graph/       NetworkX revision graph, queries, metrics, graph service
packages/chunking/    Structure-aware chunks        packages/embeddings/  Embedding providers
packages/retrieval/   Hybrid retrieval (RRF) + code discovery
packages/static_analysis/  Custom Java rules, findings, AI review packet
packages/git_intelligence/ Commit indexing, hotspots, history explanation
packages/llm/         Providers, tools, evidence schemas, prompts, orchestration, evaluation
packages/graph_ml/    Experimental feature export + non-learned baseline
migrations/alembic/   Schema migrations          scripts/   Developer CLIs
tests/                unit/, integration/, api/, fixtures/fixture-java-project
docs/                 architecture/, api/, decisions/
```
