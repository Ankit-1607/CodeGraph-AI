import json

from packages.core.enums import Language, ParseStatus, ReferenceKind, ResolutionStatus
from packages.parsers.native import NativeProject
from packages.resolvers.bindings import resolve_bindings


def test_native_fallback_does_not_guess_linkage_or_read_outside_the_snapshot(tmp_path):
    root = tmp_path / "repository"
    stage = tmp_path / "staged"
    root.mkdir()
    stage.mkdir()
    outside = root / "unselected.h"
    outside.write_text("#define OUTSIDE_DEFINED 1\n", encoding="utf-8")
    sources = {
        "app.c": (
            '#include "api.h"\nstatic int local(void) { return 1; }\nint entry(void) { return local() + external(); }\n'
        ),
        "api.h": "int external(void);\n",
        "api.c": "int external(void) { return 2; }\n",
        "restricted.c": (
            f'#include "{outside.as_posix()}"\n'
            "#ifdef OUTSIDE_DEFINED\nint not_in_snapshot(void) { return 3; }\n#endif\n"
        ),
    }
    project = NativeProject(root, stage, sources.items())
    files = [project.parse(text, path, Language.C) for path, text in sources.items()]
    resolved = {
        files[0].references[ref.reference_index].text: ref.status
        for ref in resolve_bindings(files).references
        if ref.file_path == "app.c" and files[0].references[ref.reference_index].reference_kind is ReferenceKind.CALL
    }
    assert resolved == {"local": ResolutionStatus.RESOLVED, "external": ResolutionStatus.UNRESOLVED}
    assert files[-1].parse_status is ParseStatus.PARTIAL
    assert not any(symbol.name == "not_in_snapshot" for symbol in files[-1].symbols)
    assert any("No compile_commands.json" in warning for warning in project.warnings)


def test_compile_database_does_not_expand_response_files(tmp_path):
    root = tmp_path / "repository"
    stage = tmp_path / "staged"
    root.mkdir()
    stage.mkdir()
    response = tmp_path / "compiler.rsp"
    response.write_text("-DENABLED", encoding="utf-8")
    database = [{"directory": str(root), "file": "app.c", "arguments": ["clang", f"@{response}", "app.c"]}]
    (root / "compile_commands.json").write_text(json.dumps(database), encoding="utf-8")
    code = "#ifdef ENABLED\nint enabled(void) { return 1; }\n#endif\n"
    project = NativeProject(root, stage, [("app.c", code)])
    assert [symbol.name for symbol in project.parse(code, "app.c", Language.C).symbols] == ["app.c"]
    assert any("unsupported compile flags" in warning for warning in project.warnings)
