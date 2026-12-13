import pytest

from packages.core.enums import Language, ParseStatus, ReferenceKind
from packages.parsers.ecmascript import ECMAScriptParser


@pytest.mark.parametrize("language", [Language.JAVASCRIPT, Language.TYPESCRIPT])
def test_ecmascript_uses_byte_offsets_for_unicode_and_nested_calls(language: Language) -> None:
    source = (
        "export function café({x}, value = 1) {\n"
        "    const invoke = () => café({x}, value);\n"
        "    return invoke();\n"
        "}\n"
    )
    file = ECMAScriptParser(language).parse(source, "fixture.js")
    assert file.parse_status is ParseStatus.SUCCESS
    assert [symbol.name for symbol in file.symbols] == ["fixture", "café", "invoke"]
    calls = [ref for ref in file.references if ref.reference_kind is ReferenceKind.CALL]
    assert [(ref.text, ref.location.start_line, ref.location.start_column) for ref in calls] == [
        ("café", 2, 25), ("invoke", 3, 11),
    ]
    assert calls[0].location.end_column == 42
