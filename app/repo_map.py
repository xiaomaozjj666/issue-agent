"""Zero-dependency AST and regex symbol outline extraction for repository files.

Provides compact structural visibility (classes, functions, methods, interfaces,
structs, traits, etc.) with exact 1-based line ranges so the investigation agent
can navigate large files before spending full-read slots or context budget.

Design constraints:
- Pure Python stdlib only (``ast``, ``re``, ``posixpath``, ``dataclasses``).
- Linear-time line-anchored regexes for non-Python languages (zero nested
  quantifiers or catastrophic backtracking).
- Strict character bounds on all formatted outputs.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.symbol_graph import SymbolGraph

_MAX_SIGNATURE_CHARS = 120

_JS_TS_EXTS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})
_GO_EXTS = frozenset({".go"})
_RUST_EXTS = frozenset({".rs"})
_JVM_CS_EXTS = frozenset({".java", ".kt", ".kts", ".cs"})
_C_CPP_EXTS = frozenset({".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh"})
_PYTHON_EXTS = frozenset({".py", ".pyi"})

_CONTROL_KEYWORDS = frozenset(
    {
        "if",
        "else",
        "for",
        "while",
        "switch",
        "catch",
        "return",
        "throw",
        "new",
        "delete",
        "sizeof",
        "typeof",
        "case",
        "default",
        "do",
        "try",
        "finally",
        "synchronized",
        "using",
        "lock",
        "foreach",
        "when",
        "match",
    }
)

# ── Linear-time line-anchored regexes (no nested quantifiers) ────────

_PY_FALLBACK_CLASS_RE = re.compile(r"^([ \t]*)class\s+([A-Za-z_][A-Za-z0-9_]*)\b([^\n:]*)")
_PY_FALLBACK_DEF_RE = re.compile(r"^([ \t]*)(async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*(\([^\n]*)?")

_JS_CLASS_RE = re.compile(r"^[ \t]*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)\b")
_JS_INTERFACE_RE = re.compile(r"^[ \t]*(?:export\s+)?(interface|type|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b")
_JS_FUNC_RE = re.compile(
    r"^[ \t]*(?:export\s+(?:default\s+)?)?(async\s+)?function\s*\*?\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*\("
)
_JS_ARROW_RE = re.compile(
    r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*"
    r"(async\s+)?(?:\(|[A-Za-z_$][A-Za-z0-9_$]*\s*=>|function\b)"
)
_JS_METHOD_RE = re.compile(
    r"^[ \t]{2,}(?:(?:public|private|protected|static|readonly|override)[ \t]+){0,4}"
    r"(async[ \t]+)?([A-Za-z_$][A-Za-z0-9_$]*)[ \t]*\([^)]*\)[ \t]*(?::[^{;]+)?\{"
)

_GO_FUNC_RE = re.compile(r"^func[ \t]+(?:\(([^)]+)\)[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*\(")
_GO_TYPE_RE = re.compile(r"^type[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]+(struct|interface|\S+)")

_RUST_FN_RE = re.compile(
    r"^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?(?:const[ \t]+)?(?:unsafe[ \t]+)?"
    r"(async[ \t]+)?fn[ \t]+([A-Za-z_][A-Za-z0-9_]*)\b"
)
_RUST_TYPE_RE = re.compile(
    r"^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?(struct|enum|trait|mod|type)[ \t]+([A-Za-z_][A-Za-z0-9_]*)\b"
)
_RUST_IMPL_RE = re.compile(r"^[ \t]*(?:unsafe[ \t]+)?impl(?:<[^>{]+>)?[ \t]+([^{]+?)[ \t]*\{")

_JVM_TYPE_RE = re.compile(
    r"^[ \t]*(?:(?:public|private|protected|internal|abstract|final|sealed|static|data|open|partial)[ \t]+){0,5}"
    r"(class|interface|enum|record|struct|object)[ \t]+([A-Za-z_][A-Za-z0-9_]*)\b"
)
_KT_FUN_RE = re.compile(
    r"^[ \t]*(?:(?:public|private|protected|internal|override|open|final|abstract|suspend|inline)[ \t]+){0,5}"
    r"fun[ \t]+(?:<[^>]+>[ \t]+)?([A-Za-z_][A-Za-z0-9_.]*)[ \t]*\("
)
_JVM_METHOD_RE = re.compile(
    r"^[ \t]+(?:(?:public|private|protected|internal|static|final|abstract|"
    r"synchronized|override|virtual|async)[ \t]+){1,4}"
    r"(?:[A-Za-z0-9_<>\[\],.?]+[ \t]+){1,3}([A-Za-z_][A-Za-z0-9_]*)[ \t]*\([^)]*\)"
    r"[ \t]*(?:throws[ \t]+[^{;]+)?[{;]"
)

_C_TYPE_RE = re.compile(r"^[ \t]*(?:typedef[ \t]+)?(struct|class|enum|union|namespace)[ \t]+([A-Za-z_][A-Za-z0-9_]*)\b")
_C_FUNC_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_:*&<>]*[ \t]+){1,5}([A-Za-z_][A-Za-z0-9_:~]*)"
    r"[ \t]*\([^;{}]*\)[ \t]*(?:const[ \t]*)?(?:noexcept[ \t]*)?\{"
)


@dataclass(frozen=True)
class SymbolInfo:
    """One structural symbol extracted from a repository source file."""

    kind: str
    name: str
    signature: str
    start_line: int
    end_line: int
    parent: str | None = None

    @property
    def qualified_name(self) -> str:
        return f"{self.parent}.{self.name}" if self.parent else self.name


def _compact_signature(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= _MAX_SIGNATURE_CHARS:
        return collapsed
    return collapsed[: _MAX_SIGNATURE_CHARS - 1].rstrip() + "…"


def _extension(path: str) -> str:
    _, ext = posixpath.splitext((path or "").strip().lower())
    return ext


def _format_python_func_sig(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    try:
        args_text = ast.unparse(node.args)
    except Exception:  # pragma: no cover - defensive fallback
        args_text = "..."
    ret_text = ""
    if node.returns is not None:
        try:
            ret_text = f" -> {ast.unparse(node.returns)}"
        except Exception:  # pragma: no cover - defensive fallback
            ret_text = ""
    return _compact_signature(f"{prefix} {node.name}({args_text}){ret_text}")


def _format_python_class_sig(node: ast.ClassDef) -> str:
    bases: list[str] = []
    for base in node.bases:
        try:
            bases.append(ast.unparse(base))
        except Exception:  # pragma: no cover - defensive fallback
            continue
    base_part = f"({', '.join(bases)})" if bases else ""
    return _compact_signature(f"class {node.name}{base_part}")


def _extract_python_ast(content: str, max_symbols: int) -> list[SymbolInfo]:
    tree = ast.parse(content)
    symbols: list[SymbolInfo] = []

    def _visit_body(body: list[ast.stmt], parent: str | None) -> None:
        for node in body:
            if len(symbols) >= max_symbols:
                return
            if isinstance(node, ast.ClassDef):
                end_line = node.end_lineno or node.lineno
                symbols.append(
                    SymbolInfo(
                        kind="class",
                        name=node.name,
                        signature=_format_python_class_sig(node),
                        start_line=node.lineno,
                        end_line=max(node.lineno, end_line),
                        parent=parent,
                    )
                )
                child_parent = f"{parent}.{node.name}" if parent else node.name
                _visit_body(node.body, child_parent)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                is_async = isinstance(node, ast.AsyncFunctionDef)
                if parent:
                    kind = "async_method" if is_async else "method"
                else:
                    kind = "async_function" if is_async else "function"
                end_line = node.end_lineno or node.lineno
                symbols.append(
                    SymbolInfo(
                        kind=kind,
                        name=node.name,
                        signature=_format_python_func_sig(node),
                        start_line=node.lineno,
                        end_line=max(node.lineno, end_line),
                        parent=parent,
                    )
                )

    _visit_body(tree.body, None)
    return symbols


def _extract_python_regex_fallback(content: str, max_symbols: int) -> list[SymbolInfo]:
    """Best-effort outline when a Python file fails ``ast.parse``."""
    lines = content.splitlines()
    raw: list[tuple[int, int, str, str, str, str | None]] = []
    class_stack: list[tuple[int, str]] = []

    for lineno, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        while class_stack and indent <= class_stack[-1][0]:
            class_stack.pop()
        parent = ".".join(name for _, name in class_stack) if class_stack else None

        if match := _PY_FALLBACK_CLASS_RE.match(line):
            name = match.group(2)
            raw.append((lineno, indent, "class", name, _compact_signature(line.rstrip(":")), parent))
            class_stack.append((indent, name))
        elif match := _PY_FALLBACK_DEF_RE.match(line):
            is_async = bool(match.group(2))
            name = match.group(3)
            if parent:
                kind = "async_method" if is_async else "method"
            else:
                kind = "async_function" if is_async else "function"
            raw.append((lineno, indent, kind, name, _compact_signature(line.rstrip(":")), parent))
        if len(raw) >= max_symbols:
            break

    total_lines = max(len(lines), 1)
    symbols: list[SymbolInfo] = []
    for idx, (lineno, indent, kind, name, sig, parent) in enumerate(raw):
        end_line = total_lines
        for next_lineno, next_indent, *_ in raw[idx + 1 :]:
            if next_indent <= indent:
                end_line = max(lineno, next_lineno - 1)
                break
        symbols.append(
            SymbolInfo(kind=kind, name=name, signature=sig, start_line=lineno, end_line=end_line, parent=parent)
        )
    return symbols


def _find_brace_block_end(lines: list[str], start_idx: int) -> int:
    """Estimate closing line (1-based) for a brace-delimited block in O(remaining)."""
    depth = 0
    seen_open = False
    for idx in range(start_idx, len(lines)):
        line = lines[idx]
        for ch in line:
            if ch == "{":
                depth += 1
                seen_open = True
            elif ch == "}" and seen_open:
                depth -= 1
                if depth == 0:
                    return idx + 1
        # One-line declarations without braces (e.g. TS type alias / abstract signature)
        if not seen_open and line.rstrip().endswith(";"):
            return idx + 1
    return len(lines) if seen_open else start_idx + 1


def _extract_brace_language(path: str, content: str, max_symbols: int) -> list[SymbolInfo]:
    ext = _extension(path)
    lines = content.splitlines()
    symbols: list[SymbolInfo] = []
    container_stack: list[tuple[int, str]] = []  # (end_line, name)

    for idx, line in enumerate(lines):
        if len(symbols) >= max_symbols:
            break
        lineno = idx + 1
        while container_stack and lineno > container_stack[-1][0]:
            container_stack.pop()
        parent = ".".join(name for _, name in container_stack) if container_stack else None

        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "/*", "*", "#")):
            continue

        kind: str | None = None
        name: str | None = None
        is_container = False

        if ext in _JS_TS_EXTS:
            if match := _JS_CLASS_RE.match(line):
                kind, name, is_container = "class", match.group(1), True
            elif match := _JS_INTERFACE_RE.match(line):
                kind, name = match.group(1), match.group(2)
                is_container = kind in {"interface", "enum"}
            elif match := _JS_FUNC_RE.match(line):
                kind = "async_function" if match.group(1) else "function"
                name = match.group(2)
            elif match := _JS_ARROW_RE.match(line):
                kind = "async_function" if match.group(2) else "function"
                name = match.group(1)
            elif parent and (match := _JS_METHOD_RE.match(line)):
                candidate = match.group(2)
                if candidate not in _CONTROL_KEYWORDS:
                    kind = "async_method" if match.group(1) else "method"
                    name = candidate
        elif ext in _GO_EXTS:
            if match := _GO_FUNC_RE.match(line):
                recv = match.group(1)
                name = match.group(2)
                if recv:
                    recv_type = recv.strip().split()[-1].lstrip("*")
                    parent = recv_type
                    kind = "method"
                else:
                    kind = "function"
            elif match := _GO_TYPE_RE.match(line):
                name = match.group(1)
                raw_kind = match.group(2)
                kind = raw_kind if raw_kind in {"struct", "interface"} else "type"
        elif ext in _RUST_EXTS:
            if match := _RUST_TYPE_RE.match(line):
                kind, name = match.group(1), match.group(2)
                is_container = kind in {"struct", "enum", "trait", "mod"}
            elif match := _RUST_IMPL_RE.match(line):
                kind, name, is_container = "impl", match.group(1).strip(), True
            elif match := _RUST_FN_RE.match(line):
                is_async = bool(match.group(1))
                name = match.group(2)
                if parent:
                    kind = "async_method" if is_async else "method"
                else:
                    kind = "async_function" if is_async else "function"
        elif ext in _JVM_CS_EXTS:
            if match := _JVM_TYPE_RE.match(line):
                kind, name, is_container = match.group(1), match.group(2), True
            elif ext in {".kt", ".kts"} and (match := _KT_FUN_RE.match(line)):
                name = match.group(1)
                kind = "method" if parent else "function"
            elif match := _JVM_METHOD_RE.match(line):
                candidate = match.group(1)
                if candidate not in _CONTROL_KEYWORDS:
                    kind = "method" if parent else "function"
                    name = candidate
        elif ext in _C_CPP_EXTS:
            if match := _C_TYPE_RE.match(line):
                kind, name, is_container = match.group(1), match.group(2), True
            elif match := _C_FUNC_RE.match(line):
                candidate = match.group(1)
                base_name = candidate.rsplit("::", 1)[-1]
                if base_name not in _CONTROL_KEYWORDS:
                    kind = "method" if ("::" in candidate or parent) else "function"
                    name = candidate

        if kind and name:
            end_line = _find_brace_block_end(lines, idx)
            sig = _compact_signature(stripped.rstrip("{").rstrip())
            symbols.append(
                SymbolInfo(
                    kind=kind,
                    name=name,
                    signature=sig,
                    start_line=lineno,
                    end_line=max(lineno, end_line),
                    parent=parent,
                )
            )
            if is_container and end_line > lineno:
                container_stack.append((end_line, name))

    return symbols


def extract_file_outline(path: str, content: str, *, max_symbols: int = 80) -> list[SymbolInfo]:
    """Extract structural symbols with 1-based line ranges from a source file."""
    if not content or max_symbols <= 0:
        return []
    ext = _extension(path)
    if ext in _PYTHON_EXTS:
        try:
            return _extract_python_ast(content, max_symbols)
        except (SyntaxError, ValueError):
            return _extract_python_regex_fallback(content, max_symbols)
    if ext in (_JS_TS_EXTS | _GO_EXTS | _RUST_EXTS | _JVM_CS_EXTS | _C_CPP_EXTS):
        return _extract_brace_language(path, content, max_symbols)
    return []


def _format_symbol_line(symbol: SymbolInfo, *, include_signature: bool = True) -> str:
    span = (
        f"L{symbol.start_line}-L{symbol.end_line}" if symbol.end_line > symbol.start_line else f"L{symbol.start_line}"
    )
    if include_signature and symbol.signature:
        return f"  {span} [{symbol.kind}] {symbol.qualified_name}: {symbol.signature}"
    return f"  {span} [{symbol.kind}] {symbol.qualified_name}"


def format_outline(
    path: str,
    symbols: list[SymbolInfo],
    *,
    max_chars: int = 3_000,
    total_lines: int | None = None,
) -> str:
    """Format an extracted file outline within a strict character bound."""
    if max_chars <= 0:
        return ""
    if not symbols:
        return f"No symbols extracted for {path}."[:max_chars]

    line_note = f", {total_lines} lines" if total_lines is not None else ""
    header = f"Outline for {path} ({len(symbols)} symbols{line_note}):"
    if len(header) >= max_chars:
        return header[:max_chars]

    lines = [header]
    used = len(header)
    remaining_symbols = len(symbols)
    for idx, symbol in enumerate(symbols):
        rendered = _format_symbol_line(symbol, include_signature=True)
        left_after = len(symbols) - idx - 1
        reserve = len(f"\n  ... (+{left_after} more symbols)") if left_after > 0 else 0
        if used + 1 + len(rendered) + reserve > max_chars:
            more = f"  ... (+{remaining_symbols} more symbols)"
            if used + 1 + len(more) <= max_chars:
                lines.append(more)
            break
        lines.append(rendered)
        used += 1 + len(rendered)
        remaining_symbols -= 1
    return "\n".join(lines)[:max_chars]


def format_omitted_outline(
    path: str,
    content: str,
    omitted_ranges: list[tuple[int, int]],
    *,
    max_chars: int = 1_200,
) -> str:
    """List symbols residing inside omitted line ranges of a truncated file."""
    if not omitted_ranges or not content or max_chars <= 0:
        return ""
    symbols = extract_file_outline(path, content, max_symbols=120)
    if not symbols:
        return ""

    overlapping = [
        symbol
        for symbol in symbols
        if any(symbol.start_line <= o_end and symbol.end_line >= o_start for o_start, o_end in omitted_ranges)
    ]
    if not overlapping:
        return ""

    header = f"[Omitted-range symbols in {path} — call read_file(path, start_line, end_line) to inspect:]"
    if len(header) >= max_chars:
        return header[:max_chars]

    lines = [header]
    used = len(header)
    remaining = len(overlapping)
    for idx, symbol in enumerate(overlapping):
        rendered = _format_symbol_line(symbol, include_signature=False)
        left_after = len(overlapping) - idx - 1
        reserve = len(f"\n  ... (+{left_after} more symbols)") if left_after > 0 else 0
        if used + 1 + len(rendered) + reserve > max_chars:
            more = f"  ... (+{remaining} more symbols)"
            if used + 1 + len(more) <= max_chars:
                lines.append(more)
            break
        lines.append(rendered)
        used += 1 + len(rendered)
        remaining -= 1
    return "\n".join(lines)[:max_chars]


def build_symbol_graph(
    files: Mapping[str, str],
    *,
    known_paths: Iterable[str] | None = None,
) -> SymbolGraph:
    """Build a cross-file call/import symbol graph extending the repository outline extractor."""
    from app.symbol_graph import SymbolGraph

    return SymbolGraph.from_files(files, known_paths=known_paths)
