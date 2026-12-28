# CodeGraph AI

CodeGraph AI turns a repository into a searchable map of its code. Find the method
you need, see what calls it, and understand what a change might affect before you
start editing.

## Features

- **Explore mixed-language repositories.** Index Java, Python, C, C++, JavaScript,
  and TypeScript in one checkout. Scan the whole project or just selected folders.
- **Follow dependencies.** See callers, callees, source locations, dependency
  paths, cycles, and potential change impact. Unresolved calls are not guessed.
- **Find code by name or purpose.** Search for `processPayment` or describe what
  you're looking for, such as “process an order payment.”
- **Review code and history.** Inspect static analysis findings, Git churn, and
  frequently changed files.
- **Ask questions with evidence.** Optional AI explanations link back to indexed
  source and graph facts. Search and dependency exploration work without an AI key.

## Tech stack

| Area | Tools |
| --- | --- |
| App | Python, FastAPI, and a browser-based Explorer |
| Code analysis | Tree-sitter, Python AST, libclang, and optional JavaParser |
| Storage and graph | PostgreSQL, SQLAlchemy, Alembic, and NetworkX |
| Search | Keyword and vector search, with local hashing embeddings by default |
| Local infrastructure | `uv` and optional Docker Compose; Redis and Celery for queued scans |

## Architecture

```text
Repository -> Parse and resolve -> PostgreSQL snapshot -> Graph and search
                                                         |
                                                         v
                                         Browser Explorer / API / Optional AI
```

Parsing and resolution establish the facts. The Explorer and API query a
published snapshot. When AI is enabled, it explains retrieved evidence rather
than inventing relationships. See the [architecture overview](docs/architecture/overview.md),
[graph model](docs/architecture/graph-model.md), and [API reference](docs/api/README.md).

## Usage

1. Follow the [local setup guide](docs/setup-and-commands.md#run-the-local-explorer-and-index-from-the-browser).
   The simplest setup runs PostgreSQL in Docker and CodeGraph on your machine.
   If you already have PostgreSQL, you can skip Docker.
2. Open <http://127.0.0.1:8000/> and choose **Index a local checkout**. Use your own project
   or the [bundled Java example](tests/fixtures/fixture-java-project).
3. Search for a symbol. In the example, open `PaymentService.processPayment(Order)`
   and use **Callers** to see how `OrderService.processOrder` reaches it.

See [Setup and commands](docs/setup-and-commands.md) for prerequisites, AI providers,
the full Docker stack, tests, and benchmarks.

## In the Explorer

Select an edge in the call graph to see the exact line where the call happens.

![Callers of processPayment in the Java demo, with the call from OrderService highlighted](docs/screenshots/explorer-call-graph.png)

[Preview an AI explanation with evidence links](docs/screenshots/explorer-ai-evidence.png)
from the offline demo provider.

**Follow the calls, not your hunches.**
