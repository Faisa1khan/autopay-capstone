"""Static guard for the request path (W2, 2026-11-14).

The gate for this sitting is "no sync DB calls left on the request path". A runtime test cannot prove
an absence — there is no DB call to observe — so this parses the two request-path modules and asserts
the shapes that would reintroduce blocking.
"""
from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
REQUEST_PATH = [APP / "main.py", APP / "engine.py"]

FORBIDDEN_IMPORTS = {"sqlite3", "requests", "time"}
FORBIDDEN_CALLS = {("time", "sleep")}


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _imports(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_request_path_has_no_blocking_imports() -> None:
    for path in REQUEST_PATH:
        bad = _imports(_tree(path)) & FORBIDDEN_IMPORTS
        assert not bad, f"{path.name} imports blocking modules: {sorted(bad)}"


def test_request_path_calls_no_sleep() -> None:
    for path in REQUEST_PATH:
        for node in ast.walk(_tree(path)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                owner = node.func.value
                if isinstance(owner, ast.Name) and (owner.id, node.func.attr) in FORBIDDEN_CALLS:
                    raise AssertionError(f"{path.name} calls {owner.id}.{node.func.attr}")


def test_request_path_never_calls_sync_graph_methods() -> None:
    for path in REQUEST_PATH:
        for node in ast.walk(_tree(path)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {"invoke", "get_state"}, (
                    f"{path.name} calls the sync graph method .{node.func.attr}()"
                )


def test_every_route_is_declared_async() -> None:
    tree = _tree(APP / "main.py")
    routes: list[str] = []
    sync: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        decorators = [ast.unparse(d) for d in node.decorator_list]
        if not any(d.startswith("app.") for d in decorators):
            continue
        routes.append(node.name)
        if isinstance(node, ast.FunctionDef):
            sync.append(node.name)
    assert routes, "no routes found — the guard is vacuous"
    assert not sync, f"sync route handlers: {sync}"


def test_engine_uses_the_async_checkpointer() -> None:
    imports = _imports(_tree(APP / "engine.py"))
    assert "aiosqlite" in imports
    source = (APP / "engine.py").read_text(encoding="utf-8")
    assert "AsyncSqliteSaver" in source
    assert "ainvoke(" in source and "aget_state(" in source
    assert "await asyncio.wait_for" in source


def test_graph_module_no_longer_opens_a_connection_at_import() -> None:
    source = (APP / "graph.py").read_text(encoding="utf-8")
    assert "payroll_graph = build_payroll_graph" not in source, (
        "the module-level compiled graph is back; it opens a blocking connection on import"
    )
