"""Lightweight cross-file call and import symbol graph (pure Python stdlib).

Extends ``app.repo_map`` with fast AST extraction for Python and linear-time
regex extraction for JS/TS and Go, supporting 1-hop ``definitions``,
``imports``, ``callers``, and ``callees`` queries across inspected files.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.repo_map import _CONTROL_KEYWORDS, _GO_EXTS, _JS_TS_EXTS, _PYTHON_EXTS, extract_file_outline

RelationKind = Literal["all", "definitions", "imports", "callers", "callees"]

_CALL_SKIP = _CONTROL_KEYWORDS | frozenset(
    {
        "function",
        "class",
        "def",
        "async",
        "func",
        "type",
        "struct",
        "interface",
        "select",
        "defer",
        "go",
        "range",
        "chan",
        "import",
        "from",
        "export",
        "const",
        "let",
        "var",
        "await",
        "yield",
        "super",
    }
)

# ── Linear-time line-anchored regexes (no nested quantifiers) ────────

_PY_FALLBACK_IMPORT_RE = re.compile(r"^[ \t]*import[ \t]+([A-Za-z0-9_., \t]+)")
_PY_FALLBACK_FROM_RE = re.compile(r"^[ \t]*from[ \t]+(\.*[A-Za-z0-9_.]*)[ \t]+import[ \t]+([A-Za-z0-9_.*, \t]+)")

_JS_IMPORT_FROM_RE = re.compile(
    r"^[ \t]*import[ \t]+(?:(?:\*\s+as\s+([A-Za-z_$][\w$]*))|"
    r"(?:\{([^}]+)\})|"
    r"([A-Za-z_$][\w$]*)(?:\s*,\s*\{([^}]+)\})?)"
    r"[ \t]+from[ \t]+['\"]([^'\"]+)['\"]"
)
_JS_REQUIRE_RE = re.compile(
    r"^[ \t]*(?:const|let|var)[ \t]+(?:\{([^}]+)\}|([A-Za-z_$][\w$]*))[ \t]*=[ \t]*require\(\s*['\"]([^'\"]+)['\"]\s*\)"
)
_GO_SINGLE_IMPORT_RE = re.compile(r'^[ \t]*import[ \t]+(?:([A-Za-z_][\w]*|\.)[ \t]+)?"([^"]+)"')
_GO_GROUP_IMPORT_START_RE = re.compile(r"^[ \t]*import[ \t]*\(")
_GO_GROUP_IMPORT_ITEM_RE = re.compile(r'^[ \t]*(?:([A-Za-z_][\w]*|\.)[ \t]+)?"([^"]+)"')

_CALL_EXPR_RE = re.compile(r"\b(?:([A-Za-z_$][A-Za-z0-9_$]*)\.)?([A-Za-z_$][A-Za-z0-9_$]*)[ \t]*\(")


@dataclass(frozen=True)
class SymbolDefinition:
    """One symbol definition located in a repository source file."""

    symbol: str
    qualified_name: str
    path: str
    kind: str
    start_line: int
    end_line: int
    signature: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "qualified_name": self.qualified_name,
            "path": self.path,
            "kind": self.kind,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "signature": self.signature,
        }


@dataclass(frozen=True)
class ImportEdge:
    """One file-level import dependency edge."""

    source_path: str
    module: str
    imported_names: tuple[str, ...]
    resolved_path: str | None
    line: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_path": self.source_path,
            "module": self.module,
            "imported_names": list(self.imported_names),
            "resolved_path": self.resolved_path,
            "line": self.line,
        }


@dataclass(frozen=True)
class CallEdge:
    """One 1-hop call site from a caller symbol to a callee symbol."""

    caller_path: str
    caller_symbol: str
    callee_name: str
    line: int
    target_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "caller_path": self.caller_path,
            "caller_symbol": self.caller_symbol,
            "callee_name": self.callee_name,
            "line": self.line,
            "target_path": self.target_path,
        }


@dataclass(frozen=True)
class SymbolQueryResult:
    """Result bundle for a 1-hop symbol graph query."""

    query: str
    relation: RelationKind
    definitions: list[SymbolDefinition]
    imports: list[ImportEdge]
    callers: list[CallEdge]
    callees: list[CallEdge]

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "relation": self.relation,
            "definitions": [d.to_dict() for d in self.definitions],
            "imports": [e.to_dict() for e in self.imports],
            "callers": [c.to_dict() for c in self.callers],
            "callees": [c.to_dict() for c in self.callees],
        }

    def format(self, *, max_chars: int = 3_000) -> str:
        """Render a compact, strictly bounded text summary for LLM tool output."""
        if max_chars <= 0:
            return ""
        has_any = bool(self.definitions or self.imports or self.callers or self.callees)
        if not has_any:
            return f"No symbol graph matches for '{self.query}' (relation={self.relation})."[:max_chars]

        lines: list[str] = [f"Symbol graph for '{self.query}' (relation={self.relation}):"]

        if self.relation in {"all", "definitions"} and self.definitions:
            lines.append(f"Definitions ({len(self.definitions)}):")
            for item in self.definitions:
                span = (
                    f"L{item.start_line}-L{item.end_line}" if item.end_line > item.start_line else f"L{item.start_line}"
                )
                sig = f": {item.signature}" if item.signature else ""
                lines.append(f"  - {item.path}:{span} [{item.kind}] {item.qualified_name}{sig}")

        if self.relation in {"all", "imports"} and self.imports:
            lines.append(f"Imports ({len(self.imports)}):")
            for imp in self.imports:
                names = f" ({', '.join(imp.imported_names)})" if imp.imported_names else ""
                resolved = f" -> {imp.resolved_path}" if imp.resolved_path else ""
                lines.append(f"  - {imp.source_path}:L{imp.line} imports {imp.module}{names}{resolved}")

        if self.relation in {"all", "callers"} and self.callers:
            lines.append(f"Callers ({len(self.callers)}):")
            for edge in self.callers:
                lines.append(f"  - {edge.caller_path}:L{edge.line} {edge.caller_symbol} -> {edge.callee_name}")

        if self.relation in {"all", "callees"} and self.callees:
            lines.append(f"Callees ({len(self.callees)}):")
            for edge in self.callees:
                target = f" ({edge.target_path})" if edge.target_path else ""
                lines.append(f"  - {edge.caller_path}:L{edge.line} {edge.caller_symbol} -> {edge.callee_name}{target}")

        rendered = "\n".join(lines)
        if len(rendered) <= max_chars:
            return rendered
        suffix = "\n  ... (truncated)"
        return rendered[: max(max_chars - len(suffix), 0)].rstrip() + suffix


def _extension(path: str) -> str:
    _, ext = posixpath.splitext((path or "").strip().lower())
    return ext


def _resolve_python_import(source_path: str, module: str, level: int, known_paths: set[str]) -> str | None:
    """Resolve a Python import specifier to a known repository file path if present."""
    source_dir = posixpath.dirname(source_path)
    if level > 0:
        base_parts = [p for p in source_dir.split("/") if p]
        up = level - 1
        if up > len(base_parts):
            return None
        prefix = "/".join(base_parts[: len(base_parts) - up])
        mod_rel = module.replace(".", "/") if module else ""
        stem = posixpath.normpath(f"{prefix}/{mod_rel}".strip("/")) if mod_rel else prefix
    else:
        stem = module.replace(".", "/")

    if not stem or stem == ".":
        return None

    candidates = [f"{stem}.py", f"{stem}/__init__.py", f"{stem}.pyi"]
    for cand in candidates:
        if cand in known_paths:
            return cand
    # Support repos using src/ layout (e.g., import foo.bar -> src/foo/bar.py)
    for cand in candidates:
        src_cand = f"src/{cand}"
        if src_cand in known_paths:
            return src_cand
    return None


def _resolve_js_import(source_path: str, spec: str, known_paths: set[str]) -> str | None:
    """Resolve a JS/TS relative import specifier against known repository paths."""
    if not spec.startswith("."):
        return None
    base_dir = posixpath.dirname(source_path)
    joined = posixpath.normpath(posixpath.join(base_dir, spec))
    if joined in known_paths:
        return joined
    for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", "/index.ts", "/index.tsx", "/index.js", "/index.jsx"):
        cand = joined + ext
        if cand in known_paths:
            return cand
    return None


def _resolve_go_import(spec: str, known_paths: set[str]) -> str | None:
    """Best-effort match for a Go package import path against repository files."""
    tail = spec.strip("/").split("/")[-1]
    if not tail:
        return None
    for path in sorted(known_paths):
        if not path.endswith(".go") or path.endswith("_test.go"):
            continue
        parent = posixpath.dirname(path)
        if parent in (spec, tail) or parent.endswith(f"/{tail}"):
            return path
    return None


def _call_target_name(node: ast.expr) -> str | None:
    """Extract the called symbol name from an ``ast.Call.func`` expression."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _extract_python_edges(
    path: str, content: str, known_paths: set[str]
) -> tuple[list[ImportEdge], list[tuple[str, str, int]]]:
    """Extract Python imports and 1-hop calls via AST, falling back to regex on SyntaxError."""
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return _extract_python_regex_edges(path, content, known_paths)

    imports: list[ImportEdge] = []
    raw_calls: list[tuple[str, str, int]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                resolved = _resolve_python_import(path, alias.name, 0, known_paths)
                imports.append(
                    ImportEdge(
                        source_path=path,
                        module=alias.name,
                        imported_names=(alias.asname or alias.name,),
                        resolved_path=resolved,
                        line=node.lineno,
                    )
                )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            names = tuple(alias.name for alias in node.names if alias.name != "*")
            resolved = _resolve_python_import(path, mod, node.level, known_paths)
            if resolved is None and len(names) == 1:
                sub_mod = f"{mod}.{names[0]}" if mod else names[0]
                resolved = _resolve_python_import(path, sub_mod, node.level, known_paths)
            display_mod = ("." * node.level) + mod
            imports.append(
                ImportEdge(
                    source_path=path,
                    module=display_mod or ".",
                    imported_names=names,
                    resolved_path=resolved,
                    line=node.lineno,
                )
            )

    def _visit_scope(body: list[ast.stmt], scope_name: str) -> None:
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                cls_scope = f"{scope_name}.{stmt.name}" if scope_name != "<module>" else stmt.name
                _visit_scope(stmt.body, cls_scope)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_scope = f"{scope_name}.{stmt.name}" if scope_name != "<module>" else stmt.name
                _visit_scope(stmt.body, fn_scope)
            else:
                for sub in ast.walk(stmt):
                    if isinstance(sub, ast.Call):
                        target = _call_target_name(sub.func)
                        if target and target not in _CALL_SKIP:
                            raw_calls.append((scope_name, target, getattr(sub, "lineno", 1)))

    _visit_scope(tree.body, "<module>")
    return imports, raw_calls


def _extract_python_regex_edges(
    path: str, content: str, known_paths: set[str]
) -> tuple[list[ImportEdge], list[tuple[str, str, int]]]:
    """Linear-time fallback import/call extractor when Python source has a SyntaxError."""
    imports: list[ImportEdge] = []
    for lineno, line in enumerate(content.splitlines(), 1):
        if match := _PY_FALLBACK_FROM_RE.match(line):
            raw_mod = match.group(1)
            level = len(raw_mod) - len(raw_mod.lstrip("."))
            mod = raw_mod.lstrip(".")
            names = tuple(part.strip().split(" as ")[0].strip() for part in match.group(2).split(",") if part.strip())
            resolved = _resolve_python_import(path, mod, level, known_paths)
            imports.append(
                ImportEdge(
                    source_path=path,
                    module=raw_mod or ".",
                    imported_names=names,
                    resolved_path=resolved,
                    line=lineno,
                )
            )
        elif match := _PY_FALLBACK_IMPORT_RE.match(line):
            for chunk in match.group(1).split(","):
                mod = chunk.strip().split(" as ")[0].strip()
                if mod:
                    resolved = _resolve_python_import(path, mod, 0, known_paths)
                    imports.append(
                        ImportEdge(
                            source_path=path,
                            module=mod,
                            imported_names=(mod,),
                            resolved_path=resolved,
                            line=lineno,
                        )
                    )
    return imports, _extract_regex_calls(path, content)


def _extract_js_imports(path: str, content: str, known_paths: set[str]) -> list[ImportEdge]:
    imports: list[ImportEdge] = []
    for lineno, line in enumerate(content.splitlines(), 1):
        if match := _JS_IMPORT_FROM_RE.match(line):
            ns, brace_a, default_name, brace_b, spec = match.groups()
            names_list: list[str] = []
            if ns:
                names_list.append(ns)
            if default_name:
                names_list.append(default_name)
            for group in (brace_a, brace_b):
                if group:
                    for part in group.split(","):
                        cleaned = part.strip().split(" as ")[0].strip()
                        if cleaned:
                            names_list.append(cleaned)
            imports.append(
                ImportEdge(
                    source_path=path,
                    module=spec,
                    imported_names=tuple(names_list),
                    resolved_path=_resolve_js_import(path, spec, known_paths),
                    line=lineno,
                )
            )
        elif match := _JS_REQUIRE_RE.match(line):
            braces, single, spec = match.groups()
            names_list = []
            if single:
                names_list.append(single)
            if braces:
                for part in braces.split(","):
                    cleaned = part.strip().split(":")[0].strip()
                    if cleaned:
                        names_list.append(cleaned)
            imports.append(
                ImportEdge(
                    source_path=path,
                    module=spec,
                    imported_names=tuple(names_list),
                    resolved_path=_resolve_js_import(path, spec, known_paths),
                    line=lineno,
                )
            )
    return imports


def _extract_go_imports(path: str, content: str, known_paths: set[str]) -> list[ImportEdge]:
    imports: list[ImportEdge] = []
    in_group = False
    for lineno, line in enumerate(content.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        if in_group:
            if stripped.startswith(")"):
                in_group = False
                continue
            if match := _GO_GROUP_IMPORT_ITEM_RE.match(line):
                alias, spec = match.groups()
                pkg_name = alias or spec.rsplit("/", 1)[-1]
                imports.append(
                    ImportEdge(
                        source_path=path,
                        module=spec,
                        imported_names=(pkg_name,),
                        resolved_path=_resolve_go_import(spec, known_paths),
                        line=lineno,
                    )
                )
            continue
        if _GO_GROUP_IMPORT_START_RE.match(line):
            in_group = True
            continue
        if match := _GO_SINGLE_IMPORT_RE.match(line):
            alias, spec = match.groups()
            pkg_name = alias or spec.rsplit("/", 1)[-1]
            imports.append(
                ImportEdge(
                    source_path=path,
                    module=spec,
                    imported_names=(pkg_name,),
                    resolved_path=_resolve_go_import(spec, known_paths),
                    line=lineno,
                )
            )
    return imports


def _enclosing_symbol(lineno: int, spans: list[tuple[int, int, str]]) -> str:
    """Find the innermost symbol span covering *lineno*, or ``<module>``."""
    best_name = "<module>"
    best_width = 10**9
    for start, end, qname in spans:
        if start <= lineno <= end:
            width = end - start
            if width <= best_width:
                best_width = width
                best_name = qname
    return best_name


def _extract_regex_calls(path: str, content: str) -> list[tuple[str, str, int]]:
    """Extract call expressions for JS/TS, Go, or syntax-broken Python using linear-time regex."""
    symbols = extract_file_outline(path, content, max_symbols=200)
    spans = [(s.start_line, s.end_line, s.qualified_name) for s in symbols]
    def_lines = {(s.start_line, s.name) for s in symbols}

    calls: list[tuple[str, str, int]] = []
    for lineno, line in enumerate(content.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "/*", "*", "#")):
            continue
        caller = _enclosing_symbol(lineno, spans)
        for match in _CALL_EXPR_RE.finditer(line):
            callee = match.group(2)
            if callee in _CALL_SKIP:
                continue
            if (lineno, callee) in def_lines:
                continue
            calls.append((caller, callee, lineno))
    return calls


class SymbolGraph:
    """Lightweight cross-file symbol definition, import, and 1-hop call graph."""

    def __init__(self, *, known_paths: Iterable[str] | None = None) -> None:
        self._known_paths: set[str] = set(known_paths or ())
        self._indexed_files: set[str] = set()
        self._definitions: list[SymbolDefinition] = []
        self._imports: list[ImportEdge] = []
        self._raw_calls: list[tuple[str, str, str, int]] = []  # (caller_path, caller_symbol, callee_name, line)
        self._defs_by_file: dict[str, list[SymbolDefinition]] = defaultdict(list)
        self._defs_by_name: dict[str, list[SymbolDefinition]] = defaultdict(list)
        self._imports_by_file: dict[str, list[ImportEdge]] = defaultdict(list)

    @classmethod
    def from_files(
        cls,
        files: Mapping[str, str],
        *,
        known_paths: Iterable[str] | None = None,
    ) -> SymbolGraph:
        """Build a graph from a mapping of ``path -> source_content``."""
        all_paths = set(known_paths or ()) | set(files.keys())
        graph = cls(known_paths=all_paths)
        for path, content in files.items():
            graph.add_file(path, content)
        return graph

    @property
    def indexed_files(self) -> list[str]:
        return sorted(self._indexed_files)

    def add_file(self, path: str, content: str) -> None:
        """Index (or re-index) one source file into the cross-file graph."""
        if not path or not content:
            return
        self._known_paths.add(path)
        if path in self._indexed_files:
            self._remove_file(path)
        self._indexed_files.add(path)

        for sym in extract_file_outline(path, content, max_symbols=200):
            defn = SymbolDefinition(
                symbol=sym.name,
                qualified_name=sym.qualified_name,
                path=path,
                kind=sym.kind,
                start_line=sym.start_line,
                end_line=sym.end_line,
                signature=sym.signature,
            )
            self._definitions.append(defn)
            self._defs_by_file[path].append(defn)
            self._defs_by_name[defn.symbol].append(defn)
            if defn.qualified_name != defn.symbol:
                self._defs_by_name[defn.qualified_name].append(defn)

        ext = _extension(path)
        file_imports: list[ImportEdge] = []
        file_calls: list[tuple[str, str, int]] = []
        if ext in _PYTHON_EXTS:
            file_imports, file_calls = _extract_python_edges(path, content, self._known_paths)
        elif ext in _JS_TS_EXTS:
            file_imports = _extract_js_imports(path, content, self._known_paths)
            file_calls = _extract_regex_calls(path, content)
        elif ext in _GO_EXTS:
            file_imports = _extract_go_imports(path, content, self._known_paths)
            file_calls = _extract_regex_calls(path, content)

        for imp in file_imports:
            self._imports.append(imp)
            self._imports_by_file[path].append(imp)
        for caller_sym, callee_name, line in file_calls:
            self._raw_calls.append((path, caller_sym, callee_name, line))

    def _remove_file(self, path: str) -> None:
        self._definitions = [d for d in self._definitions if d.path != path]
        self._imports = [e for e in self._imports if e.source_path != path]
        self._raw_calls = [c for c in self._raw_calls if c[0] != path]
        self._defs_by_file.pop(path, None)
        self._imports_by_file.pop(path, None)
        self._defs_by_name = defaultdict(list)
        for d in self._definitions:
            self._defs_by_name[d.symbol].append(d)
            if d.qualified_name != d.symbol:
                self._defs_by_name[d.qualified_name].append(d)

    def _resolve_call_target(self, caller_path: str, callee_name: str) -> str | None:
        """Resolve which file defines *callee_name* (prioritizing imports, then same file, then repo)."""
        imported_paths = {imp.resolved_path for imp in self._imports_by_file.get(caller_path, []) if imp.resolved_path}
        candidates = self._defs_by_name.get(callee_name, [])
        if not candidates:
            return None
        for cand in candidates:
            if cand.path in imported_paths:
                return cand.path
        for cand in candidates:
            if cand.path == caller_path:
                return cand.path
        if len({cand.path for cand in candidates}) == 1:
            return candidates[0].path
        return None

    def definitions(self, symbol: str, *, path: str | None = None) -> list[SymbolDefinition]:
        """Return all definitions matching *symbol* (or all definitions in *symbol* if it is a file path)."""
        key = symbol.strip()
        if not key:
            return []
        if key in self._defs_by_file:
            return list(self._defs_by_file[key])
        matches = list(self._defs_by_name.get(key, []))
        if not matches and "." in key:
            short = key.rsplit(".", 1)[-1]
            matches = list(self._defs_by_name.get(short, []))
        if path:
            matches = [d for d in matches if d.path == path]
        return matches

    def imports(self, target: str) -> list[ImportEdge]:
        """Return 1-hop import edges for a file path, module name, or defined symbol."""
        key = target.strip()
        if not key:
            return []
        # Collect target file paths associated with the query (either direct path or symbol's defining files)
        target_paths: set[str] = set()
        if key in self._indexed_files:
            target_paths.add(key)
        for defn in self.definitions(key):
            target_paths.add(defn.path)

        matched: list[ImportEdge] = []
        seen: set[tuple[str, str, int]] = set()
        for imp in self._imports:
            is_match = (
                imp.source_path in target_paths
                or (imp.resolved_path is not None and imp.resolved_path in target_paths)
                or imp.module == key
                or key in imp.imported_names
            )
            sig = (imp.source_path, imp.module, imp.line)
            if is_match and sig not in seen:
                seen.add(sig)
                matched.append(imp)
        return matched

    def callers(self, symbol: str, *, path: str | None = None) -> list[CallEdge]:
        """Return 1-hop call sites invoking *symbol*."""
        key = symbol.strip()
        if not key:
            return []
        short = key.rsplit(".", 1)[-1]
        edges: list[CallEdge] = []
        seen: set[tuple[str, str, str, int]] = set()
        for caller_path, caller_sym, callee_name, line in self._raw_calls:
            if callee_name not in {key, short}:
                continue
            target_path = self._resolve_call_target(caller_path, callee_name)
            if path and target_path is not None and target_path != path:
                continue
            sig = (caller_path, caller_sym, callee_name, line)
            if sig not in seen:
                seen.add(sig)
                edges.append(
                    CallEdge(
                        caller_path=caller_path,
                        caller_symbol=caller_sym,
                        callee_name=callee_name,
                        line=line,
                        target_path=target_path,
                    )
                )
        return edges

    def callees(self, symbol: str, *, path: str | None = None) -> list[CallEdge]:
        """Return 1-hop symbols called from inside *symbol*."""
        key = symbol.strip()
        if not key:
            return []
        short = key.rsplit(".", 1)[-1]
        edges: list[CallEdge] = []
        seen: set[tuple[str, str, str, int]] = set()
        for caller_path, caller_sym, callee_name, line in self._raw_calls:
            if path and caller_path != path:
                continue
            caller_short = caller_sym.rsplit(".", 1)[-1]
            if caller_sym != key and caller_short != short and caller_path != key:
                continue
            target_path = self._resolve_call_target(caller_path, callee_name)
            sig = (caller_path, caller_sym, callee_name, line)
            if sig not in seen:
                seen.add(sig)
                edges.append(
                    CallEdge(
                        caller_path=caller_path,
                        caller_symbol=caller_sym,
                        callee_name=callee_name,
                        line=line,
                        target_path=target_path,
                    )
                )
        return edges

    def query(
        self,
        symbol: str,
        *,
        relation: RelationKind = "all",
        path: str | None = None,
    ) -> SymbolQueryResult:
        """Execute a 1-hop symbol graph lookup for *symbol*."""
        rel: RelationKind = relation if relation in {"all", "definitions", "imports", "callers", "callees"} else "all"
        return SymbolQueryResult(
            query=symbol,
            relation=rel,
            definitions=self.definitions(symbol, path=path) if rel in {"all", "definitions"} else [],
            imports=self.imports(symbol) if rel in {"all", "imports"} else [],
            callers=self.callers(symbol, path=path) if rel in {"all", "callers"} else [],
            callees=self.callees(symbol, path=path) if rel in {"all", "callees"} else [],
        )
