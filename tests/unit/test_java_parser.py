from __future__ import annotations

from packages.core.enums import ParseStatus, ReferenceKind, ResolutionStatus, SymbolKind
from packages.parsers.java.parser import JavaParser, erase_generics

SPEC_ACCEPTANCE_SOURCE = """\
import foo.Bar;

class UserService {
    void save() {
        repository.save();
    }
}
"""


def test_spec_acceptance_sample() -> None:
    parsed = JavaParser().parse(SPEC_ACCEPTANCE_SOURCE, "UserService.java")
    assert parsed.parse_status is ParseStatus.SUCCESS
    assert parsed.imports == ["foo.Bar"]
    kinds = {(s.kind, s.qualified_name) for s in parsed.symbols}
    assert (SymbolKind.CLASS, "UserService") in kinds
    assert (SymbolKind.METHOD, "UserService.save()") in kinds
    calls = [r for r in parsed.references if r.reference_kind is ReferenceKind.CALL]
    assert len(calls) == 1
    assert calls[0].text == "repository.save()"
    assert calls[0].receiver_text == "repository" and calls[0].member_name == "save"
    assert calls[0].resolution_status is ResolutionStatus.NOT_ATTEMPTED
    assert calls[0].location.start_line == 5
    save = next(s for s in parsed.symbols if s.name == "save")
    assert save.parent_local_id == next(s for s in parsed.symbols if s.name == "UserService").local_id


def test_signatures_erase_generics_and_keep_arrays() -> None:
    src = """
package p;
import java.util.List;
public class A {
    public List<String> f(List<Integer> xs, int[] ys, String... rest) { return null; }
    public A(Map<String, List<Integer>> m) {}
}
"""
    parsed = JavaParser().parse(src, "A.java")
    names = {s.qualified_name for s in parsed.symbols}
    assert "p.A.f(List,int[],String...)" in names
    assert "p.A.A(Map)" in names
    assert erase_generics("Map<String, List<Integer>>[]") == "Map[]"


def test_inheritance_fields_and_nested_types() -> None:
    src = """
package p;
public class Outer extends Base implements I1, I2 {
    private Helper helper = new Helper();
    enum Mode { ON, OFF }
    interface Inner { void run(); }
    static class Nested { void go() { helper(); } }
    void helper() {}
}
"""
    parsed = JavaParser().parse(src, "Outer.java")
    outer = next(s for s in parsed.symbols if s.name == "Outer")
    assert outer.extends == ["Base"] and outer.implements == ["I1", "I2"]
    qn = {s.qualified_name: s for s in parsed.symbols}
    assert qn["p.Outer.Mode"].kind is SymbolKind.ENUM
    assert qn["p.Outer.Mode.ON"].kind is SymbolKind.FIELD
    assert qn["p.Outer.Inner"].kind is SymbolKind.INTERFACE
    assert qn["p.Outer.Inner.run()"].kind is SymbolKind.METHOD
    assert qn["p.Outer.Nested.go()"].parent_local_id == qn["p.Outer.Nested"].local_id
    assert qn["p.Outer.helper"].type_text == "Helper"
    ref_kinds = {(r.reference_kind, r.member_name) for r in parsed.references}
    assert (ReferenceKind.EXTENDS, "Base") in ref_kinds
    assert (ReferenceKind.IMPLEMENTS, "I2") in ref_kinds
    ctor = next(r for r in parsed.references if r.metadata.get("constructor"))
    assert ctor.receiver_text == "Helper" and ctor.argument_count == 0


def test_local_variable_types_are_captured() -> None:
    src = """
class C {
    void m(Order o) {
        Payment p = new Payment();
        for (Item it : items) { it.ship(); }
        p.pay(); o.close();
    }
}
"""
    parsed = JavaParser().parse(src, "C.java")
    m = next(s for s in parsed.symbols if s.name == "m")
    assert m.metadata["local_types"] == {"o": "Order", "p": "Payment", "it": "Item"}


def test_syntax_error_yields_partial_with_diagnostics() -> None:
    parsed = JavaParser().parse("class X { void f( { } }", "X.java")
    assert parsed.parse_status is ParseStatus.PARTIAL
    assert any(s.name == "X" for s in parsed.symbols)
    assert parsed.diagnostics


def test_empty_file_is_success_with_no_symbols() -> None:
    parsed = JavaParser().parse("", "Empty.java")
    assert parsed.parse_status is ParseStatus.SUCCESS and parsed.symbols == [] and parsed.line_count == 0
