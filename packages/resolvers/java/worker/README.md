# CodeGraph Java semantic resolver

This standalone Java worker uses JavaParser Symbol Solver for source-grounded call resolution.
It reads a versioned JSON request from stdin and writes one JSON response to stdout. It never
runs repository code, build scripts, tests, or hooks.

## Build

Requires JDK 17+ and Maven 3.9+. From this directory:

```bash
mvn -DskipTests package
```

The shaded jar is `target/codegraph-java-resolver.jar`. Set `JAVA_RESOLVER_MODE=javaparser`
and `JAVA_RESOLVER_JAR` to select it. With `JAVA_RESOLVER_MODE=auto` (default), the Python
orchestrator uses the worker when the jar exists and otherwise falls back to the lexical resolver.
Worker inputs are bounded by `JAVA_RESOLVER_MAX_FILES` (default 5,000),
`JAVA_RESOLVER_MAX_SOURCE_BYTES` (128 MiB), and `JAVA_RESOLVER_TIMEOUT_SECONDS` (120 s); the
JVM heap is capped at 1 GiB. In `auto` mode, a limit/timeout failure falls back to lexical results.

## Protocol v1

Request fields:

- `protocol_version`: `1`
- `source_root`: temporary staging directory containing only selected Java source files
- `files[]`: `file_path` (original repository-relative path), `staged_path`, and `references[]`
- Each reference: parser reference index, kind, 1-based source line, 0-based column, member name,
  argument count, constructor flag

Response fields:

- `protocol_version`, `worker_version`, `status` (`OK` / `ERROR`)
- `results[]`: original file path, reference index, status, target owner/name/parameter types,
  confidence and resolver provenance

Only call references are semantically resolved in this version. Other reference kinds stay with
the Python resolver. A successfully resolved target is mapped back to a CCIM declaration by
owner, member, and parameter types; calls to JDK/external declarations remain `EXTERNAL`, never
fabricated graph edges.
