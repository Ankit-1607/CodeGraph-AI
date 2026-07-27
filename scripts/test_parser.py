"""Developer helper: parse a Java file and print normalized CCIM output."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from packages.parsers.java.parser import JavaParser


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", type=Path)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    parsed = JavaParser().parse(args.path.read_text(encoding="utf-8"), args.path.name)
    if args.json:
        print(json.dumps(parsed.model_dump(mode="json"), indent=2))
        return
    print(f"{parsed.path}: {parsed.parse_status} package={parsed.package}")
    for imp in parsed.imports:
        print(f"IMPORT {imp}")
    for sym in parsed.symbols:
        print(f"{sym.kind} {sym.qualified_name}  [{sym.location.start_line}-{sym.location.end_line}]")
    for ref in parsed.references:
        print(f"{ref.reference_kind} {ref.text!r} line {ref.location.start_line} ({ref.resolution_status})")
    for d in parsed.diagnostics:
        print(f"DIAG {d.message}")


if __name__ == "__main__":
    main()
