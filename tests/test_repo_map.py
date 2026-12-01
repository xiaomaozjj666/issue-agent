"""Unit tests for pure-stdlib AST/symbol repo map extraction and formatting."""

from __future__ import annotations

from app.repo_map import (
    SymbolInfo,
    extract_file_outline,
    format_omitted_outline,
    format_outline,
)


def test_extract_python_ast_nested_classes_and_async_methods() -> None:
    source = "\n".join(
        [
            "class Outer(Base):",
            "    class Inner:",
            "        async def fetch(self, url: str) -> bytes:",
            "            return b''",
            "",
            "    def compute(self, x: int) -> int:",
            "        return x + 1",
            "",
            "async def top_async(flag: bool) -> None:",
            "    pass",
            "",
            "def helper(a, b):",
            "    return a + b",
        ]
    )

    symbols = extract_file_outline("app/service.py", source)
    by_qname = {s.qualified_name: s for s in symbols}

    assert list(by_qname) == ["Outer", "Outer.Inner", "Outer.Inner.fetch", "Outer.compute", "top_async", "helper"]
    assert by_qname["Outer"].kind == "class"
    assert by_qname["Outer"].start_line == 1
    assert by_qname["Outer"].end_line == 7
    assert by_qname["Outer"].signature == "class Outer(Base)"
    assert by_qname["Outer.Inner.fetch"].kind == "async_method"
    assert by_qname["Outer.Inner.fetch"].parent == "Outer.Inner"
    assert by_qname["Outer.Inner.fetch"].start_line == 3
    assert by_qname["Outer.Inner.fetch"].end_line == 4
    assert "async def fetch(self, url: str) -> bytes" in by_qname["Outer.Inner.fetch"].signature
    assert by_qname["Outer.compute"].kind == "method"
    assert by_qname["top_async"].kind == "async_function"
    assert by_qname["helper"].kind == "function"


def test_extract_python_syntax_error_falls_back_gracefully() -> None:
    broken = "\n".join(
        [
            "# comment line",
            "class Broken:",
            "    def ok_method(self):",
            "        return 1",
            "    async def async_method(self):",
            "        return (  # unclosed syntax error",
            "def trailing_fn():",
            "    pass",
            "async def trailing_async():",
            "    pass",
        ]
    )

    symbols = extract_file_outline("src/broken.py", broken)
    names = [(s.kind, s.qualified_name, s.start_line) for s in symbols]
    assert ("class", "Broken", 2) in names
    assert ("method", "Broken.ok_method", 3) in names
    assert ("async_method", "Broken.async_method", 5) in names
    assert ("function", "trailing_fn", 7) in names
    assert ("async_function", "trailing_async", 9) in names
    assert all(s.end_line >= s.start_line for s in symbols)


def test_extract_ts_and_js_symbols_ignore_control_flow() -> None:
    source = "\n".join(
        [
            "// header comment",
            "export interface AuthConfig {",
            "  secret: string;",
            "}",
            "export type TokenId = string;",
            "export class AuthService {",
            "  async verifyToken(raw: string): Promise<boolean> {",
            "    if (raw) {",
            "      return true;",
            "    }",
            "    return false;",
            "  }",
            "}",
            "export async function loadSession(id: string) {",
            "  return id;",
            "}",
            "export const parseHeader = (v: string) => {",
            "  return v.trim();",
            "};",
        ]
    )

    symbols = extract_file_outline("web/auth.ts", source)
    summary = [(s.kind, s.qualified_name, s.start_line, s.end_line) for s in symbols]

    assert ("interface", "AuthConfig", 2, 4) in summary
    assert ("type", "TokenId", 5, 5) in summary
    assert ("class", "AuthService", 6, 13) in summary
    assert ("async_method", "AuthService.verifyToken", 7, 12) in summary
    assert ("async_function", "loadSession", 14, 16) in summary
    assert ("function", "parseHeader", 17, 19) in summary
    assert all(s.name != "if" for s in symbols)


def test_extract_go_rust_jvm_and_cpp_symbols() -> None:
    go_src = "\n".join(
        [
            "package server",
            "type Config struct {",
            "    Port int",
            "}",
            "type Store interface {",
            "    Get(id string) error",
            "}",
            "func NewServer(cfg Config) *Server {",
            "    return nil",
            "}",
            "func (s *Server) Start() error {",
            "    return nil",
            "}",
        ]
    )
    go_syms = {(s.kind, s.qualified_name) for s in extract_file_outline("cmd/server.go", go_src)}
    assert ("struct", "Config") in go_syms
    assert ("interface", "Store") in go_syms
    assert ("function", "NewServer") in go_syms
    assert ("method", "Server.Start") in go_syms

    rs_src = "\n".join(
        [
            "pub struct Engine {",
            "    id: u32,",
            "}",
            "impl Engine {",
            "    pub async fn run(&self) {",
            "    }",
            "}",
            "pub fn init() {",
            "}",
        ]
    )
    rs_syms = {(s.kind, s.qualified_name) for s in extract_file_outline("src/lib.rs", rs_src)}
    assert ("struct", "Engine") in rs_syms
    assert ("impl", "Engine") in rs_syms
    assert ("async_method", "Engine.run") in rs_syms
    assert ("function", "init") in rs_syms

    java_src = "\n".join(
        [
            "public class Parser {",
            "    public String parse(String input) {",
            "        if (input == null) {",
            '            return "";',
            "        }",
            "        return input;",
            "    }",
            "}",
        ]
    )
    java_syms = {(s.kind, s.qualified_name) for s in extract_file_outline("src/Parser.java", java_src)}
    assert ("class", "Parser") in java_syms
    assert ("method", "Parser.parse") in java_syms

    kt_src = "class Repo {\n  suspend fun fetch(id: Int) {\n  }\n}"
    kt_syms = {(s.kind, s.qualified_name) for s in extract_file_outline("src/Repo.kt", kt_src)}
    assert ("class", "Repo") in kt_syms
    assert ("method", "Repo.fetch") in kt_syms

    cpp_src = "\n".join(
        [
            "namespace core {",
            "struct Packet {",
            "  int len;",
            "};",
            "}",
            "int decode_packet(const char *buf) {",
            "  return 0;",
            "}",
        ]
    )
    cpp_syms = {(s.kind, s.qualified_name) for s in extract_file_outline("src/net.cpp", cpp_src)}
    assert ("namespace", "core") in cpp_syms
    assert ("struct", "core.Packet") in cpp_syms
    assert ("function", "decode_packet") in cpp_syms


def test_extract_edge_cases_and_max_symbols_cap() -> None:
    assert extract_file_outline("README.md", "# Title\nbody") == []
    assert extract_file_outline("app/a.py", "") == []
    assert extract_file_outline("app/a.py", "def a(): pass\n", max_symbols=0) == []

    many_py = "\n".join(f"def fn_{i}():\n    return {i}" for i in range(20))
    assert len(extract_file_outline("app/many.py", many_py, max_symbols=5)) == 5

    many_js = "\n".join(f"function fn_{i}() {{\n  return {i};\n}}" for i in range(10))
    assert len(extract_file_outline("app/many.js", many_js, max_symbols=3)) == 3

    long_sig = f"def very_long({', '.join(f'arg_{i}: int' for i in range(30))}) -> None:\n    pass\n"
    syms = extract_file_outline("app/sig.py", long_sig)
    assert len(syms) == 1
    assert len(syms[0].signature) <= 120
    assert syms[0].signature.endswith("…")


def test_format_outline_strict_max_chars_and_empty() -> None:
    assert format_outline("a.py", [], max_chars=0) == ""
    assert "No symbols extracted" in format_outline("a.py", [], max_chars=200)

    symbols = [
        SymbolInfo(
            kind="function", name=f"fn_{i}", signature=f"def fn_{i}(x)", start_line=i * 10 + 1, end_line=i * 10 + 5
        )
        for i in range(25)
    ]
    full = format_outline("app/mod.py", symbols, max_chars=4_000, total_lines=250)
    assert "Outline for app/mod.py (25 symbols, 250 lines):" in full
    assert "L1-L5 [function] fn_0: def fn_0(x)" in full

    bounded = format_outline("app/mod.py", symbols, max_chars=240)
    assert len(bounded) <= 240
    assert "more symbols" in bounded

    tiny = format_outline("app/mod.py", symbols, max_chars=12)
    assert len(tiny) <= 12


def test_format_omitted_outline_filters_and_bounds() -> None:
    source = "\n".join(
        [
            "def head_fn():",
            "    return 1",
            "",
            "def middle_a():",
            "    return 2",
            "",
            "def middle_b():",
            "    return 3",
            "",
            "def tail_fn():",
            "    return 4",
        ]
    )

    assert format_omitted_outline("app/big.py", source, []) == ""
    assert format_omitted_outline("app/big.py", "", [(4, 8)]) == ""
    assert format_omitted_outline("README.md", "# text", [(1, 1)]) == ""
    assert format_omitted_outline("app/big.py", source, [(3, 3)]) == ""

    omitted = format_omitted_outline("app/big.py", source, [(4, 8)])
    assert "middle_a" in omitted
    assert "middle_b" in omitted
    assert "head_fn" not in omitted
    assert "tail_fn" not in omitted
    assert "read_file(path, start_line, end_line)" in omitted

    many_py = "\n".join(f"def hidden_fn_{i}():\n    return {i}" for i in range(40))
    bounded = format_omitted_outline("app/big.py", many_py, [(1, 80)], max_chars=260)
    assert len(bounded) <= 260
    assert "more symbols" in bounded
    assert len(format_omitted_outline("app/big.py", many_py, [(1, 80)], max_chars=20)) <= 20
