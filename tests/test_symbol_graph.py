"""Comprehensive tests for cross-file AST/regex SymbolGraph and ToolExecutor/IssueAgent wiring."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from app.agent import IssueAgent
from app.config import Settings
from app.models import IssueData, SourceFile
from app.repo_map import build_symbol_graph
from app.symbol_graph import SymbolGraph
from app.tools import ToolExecutor


def test_python_ast_symbol_graph_definitions_imports_callers_callees() -> None:
    files = {
        "src/auth/tokens.py": (
            "def validate_token(raw: str) -> bool:\n"
            "    return bool(raw.strip())\n"
            "\n"
            "class TokenStore:\n"
            "    def lookup(self, key: str) -> str:\n"
            "        return key\n"
        ),
        "src/auth/service.py": (
            "from .tokens import validate_token, TokenStore\n"
            "import json as json_mod\n"
            "\n"
            "def authenticate(raw: str) -> bool:\n"
            "    store = TokenStore()\n"
            "    checked = store.lookup(raw)\n"
            "    return validate_token(checked)\n"
        ),
        "src/routes/login.py": (
            "from auth.service import authenticate\n"
            "\n"
            "async def handle_login(header: str) -> dict:\n"
            "    ok = authenticate(header)\n"
            "    return {'ok': ok}\n"
        ),
    }

    graph = build_symbol_graph(files, known_paths=list(files.keys()))
    assert graph.indexed_files == ["src/auth/service.py", "src/auth/tokens.py", "src/routes/login.py"]

    # Definitions
    defs = graph.definitions("validate_token")
    assert len(defs) == 1
    assert defs[0].path == "src/auth/tokens.py"
    assert defs[0].start_line == 1
    assert graph.definitions("TokenStore.lookup")[0].qualified_name == "TokenStore.lookup"
    assert len(graph.definitions("src/auth/tokens.py")) == 3

    # Imports (both outgoing from file and incoming by symbol/module)
    svc_imports = graph.imports("src/auth/service.py")
    assert any(imp.resolved_path == "src/auth/tokens.py" for imp in svc_imports)
    assert any(imp.module == "json" for imp in svc_imports)
    tok_imports = graph.imports("validate_token")
    assert any(imp.source_path == "src/auth/service.py" for imp in tok_imports)

    # 1-hop callers & callees
    callers = graph.callers("validate_token")
    assert len(callers) == 1
    assert callers[0].caller_path == "src/auth/service.py"
    assert callers[0].caller_symbol == "authenticate"
    assert callers[0].target_path == "src/auth/tokens.py"

    callees = graph.callees("authenticate")
    callee_names = {c.callee_name for c in callees}
    assert {"TokenStore", "lookup", "validate_token"} <= callee_names

    # Full query & bounded formatting
    res = graph.query("authenticate", relation="all")
    dumped = res.to_dict()
    assert dumped["query"] == "authenticate"
    assert len(dumped["definitions"]) == 1
    assert len(dumped["callers"]) == 1
    assert dumped["callers"][0]["caller_symbol"] == "handle_login"
    formatted = res.format(max_chars=2_000)
    assert "Definitions (1):" in formatted
    assert "Callers (1):" in formatted
    assert "Callees (" in formatted
    assert len(res.format(max_chars=120)) <= 120
    assert res.format(max_chars=0) == ""


def test_python_syntax_error_fallback_and_reindex() -> None:
    broken = (
        "from .helper import do_work\n"
        "import os\n"
        "def broken_entry():\n"
        "    do_work(123\n"  # syntax error
    )
    graph = SymbolGraph.from_files(
        {"pkg/broken.py": broken, "pkg/helper.py": "def do_work(x):\n    return x\n"},
    )
    assert any(imp.resolved_path == "pkg/helper.py" for imp in graph.imports("pkg/broken.py"))
    assert any(c.caller_symbol == "broken_entry" for c in graph.callers("do_work"))

    # Re-indexing replaces previous edges without duplicating
    graph.add_file("pkg/broken.py", "def fixed_entry():\n    return 1\n")
    assert graph.callers("do_work") == []
    assert graph.definitions("fixed_entry")[0].path == "pkg/broken.py"


def test_js_ts_and_go_regex_symbol_graph() -> None:
    js_files = {
        "web/utils.ts": ("export function sanitize(input: string): string {\n  return input.trim();\n}\n"),
        "web/auth.ts": (
            "import { sanitize as clean } from './utils';\n"
            "import DefaultLogger, { warn } from './logger';\n"
            "import * as crypto from 'crypto';\n"
            "const { decode } = require('./jwt');\n"
            "export class AuthClient {\n"
            "  verify(raw: string): boolean {\n"
            "    const cleaned = sanitize(raw);\n"
            "    if (cleaned) {\n"
            "      return Boolean(decode(cleaned));\n"
            "    }\n"
            "    return false;\n"
            "  }\n"
            "}\n"
        ),
    }
    js_graph = SymbolGraph.from_files(js_files, known_paths=list(js_files.keys()))
    assert js_graph.definitions("sanitize")[0].path == "web/utils.ts"
    assert any(imp.resolved_path == "web/utils.ts" for imp in js_graph.imports("web/auth.ts"))
    assert any(c.caller_symbol == "AuthClient.verify" for c in js_graph.callers("sanitize"))
    assert any(c.callee_name == "decode" for c in js_graph.callees("AuthClient.verify"))
    # Control keyword 'if' is excluded
    assert all(c.callee_name != "if" for c in js_graph.callees("AuthClient.verify"))

    go_files = {
        "pkg/store/store.go": ("package store\nfunc LoadUser(id string) string {\n    return id\n}\n"),
        "cmd/server/main.go": (
            "package main\n"
            "import (\n"
            '    "fmt"\n'
            '    st "acme/pkg/store"\n'
            ")\n"
            'import "net/http"\n'
            "func HandleReq(id string) {\n"
            "    user := st.LoadUser(id)\n"
            "    fmt.Println(user)\n"
            "}\n"
        ),
    }
    go_graph = SymbolGraph.from_files(go_files, known_paths=list(go_files.keys()))
    assert any(imp.resolved_path == "pkg/store/store.go" for imp in go_graph.imports("cmd/server/main.go"))
    assert any(c.caller_symbol == "HandleReq" for c in go_graph.callers("LoadUser"))
    assert any(c.callee_name == "Println" for c in go_graph.callees("HandleReq"))


async def test_tool_executor_and_agent_query_symbol_graph_helper() -> None:
    files = {
        "src/core.py": "def compute(x):\n    return helper(x)\n",
        "src/helper.py": "def helper(v):\n    return v + 1\n",
    }
    github = MagicMock()

    async def _get_file(_issue, path):
        return SourceFile(path=path, content=files[path])

    github.get_file = AsyncMock(side_effect=_get_file)
    settings = Settings(openai_api_key="test-key")
    issue = IssueData(
        owner="acme", repo="widget", number=1, title="Bug", body="", labels=[], comments=[], default_branch="main"
    )
    executor = ToolExecutor(github, settings, issue, list(files.keys()), max_files=1)

    # Query with explicit path indexes without consuming full-read quota
    out1 = await executor.execute(
        "query_symbol_graph",
        {"symbol": "compute", "relation": "callees", "path": "src/core.py"},
    )
    assert "compute -> helper" in out1
    assert executor.files_read == []

    # Read helper.py, then query callers across both files
    await executor.execute("read_file", {"path": "src/helper.py"})
    out2 = await executor.execute("query_symbol_graph", {"symbol": "helper", "relation": "callers"})
    assert "src/core.py:L2 compute -> helper" in out2

    # Missing symbol returns concise message
    out_none = await executor.execute("query_symbol_graph", {"symbol": "does_not_exist"})
    assert "No symbol graph matches" in out_none

    # Path traversal rejected
    bad = await executor.execute("query_symbol_graph", {"symbol": "helper", "path": "../secret.py"})
    assert bad.startswith("Error:")

    # IssueAgent static helper works standalone
    agent_res = IssueAgent.query_symbol_graph(files, "helper", relation="callers")
    assert len(agent_res.callers) == 1
    assert agent_res.callers[0].caller_symbol == "compute"


def test_symbol_graph_edge_cases_and_resolution_rules() -> None:
    files = {
        "a/one.py": (
            "from ..nonexistent import ghost\n"
            "from . import submod\n"
            "def shared():\n"
            "    return local_fn()\n"
            "def local_fn():\n"
            "    return 1\n"
        ),
        "a/submod.py": "def shared():\n    return 2\n",
        "b/caller.py": "def run():\n    return shared()\n",
        "web/app.js": (
            "const cfg = require('./raw.json');\nimport './side-effect';\nfunction start() { return cfg(); }\n"
        ),
        "web/raw.json": '{"ok": true}',
        "notes/readme.md": "# ignored extension\n",
    }
    graph = SymbolGraph.from_files(files, known_paths=list(files.keys()))
    graph.add_file("", "")

    # Empty queries return empty lists
    assert graph.definitions("  ") == []
    assert graph.imports("  ") == []
    assert graph.callers("  ") == []
    assert graph.callees("  ") == []

    # Dotted short-name fallback & path filter
    assert len(graph.definitions("Alias.local_fn", path="a/one.py")) == 1
    assert graph.definitions("local_fn", path="a/submod.py") == []

    # Same-file call resolution & ambiguous multi-file resolution (target_path=None)
    one_callees = graph.callees("shared", path="a/one.py")
    assert one_callees[0].target_path == "a/one.py"
    b_callers = graph.callers("shared", path="a/one.py")
    assert any(c.caller_path == "b/caller.py" and c.target_path is None for c in b_callers)
    assert graph.callers("local_fn", path="a/submod.py") == []
    assert graph.callees("shared", path="b/caller.py") == []

    # JS direct file resolution (require('./raw.json')) and re-index keeping other classes intact
    assert any(imp.resolved_path == "web/raw.json" for imp in graph.imports("web/app.js"))
    graph.add_file("a/cls.py", "class Box:\n    def open(self):\n        return 1\n")
    graph.add_file("b/caller.py", "def run():\n    return 0\n")
    assert graph.definitions("Box.open")[0].path == "a/cls.py"
