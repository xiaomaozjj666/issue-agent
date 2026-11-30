"""Regression tests for HTTP security/caching, DB pragmas, health checks, reliability, and frontend contracts."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import aiosqlite
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("SESSION_DB_PATH", ":memory:")

import app.main as main_module
import app.patch_validation as patch_validation_module
import app.routes.chat as chat_routes
import app.services as services_module
import app.sessions as sessions_module
from app.circuit_breaker import CircuitBreaker
from app.config import Settings
from app.db import get_db
from app.main import SecurityHeadersMiddleware, app
from app.services import InvestigationGate
from app.sessions import MemoryStore, SessionManager, SqliteStore
from app.task_queue import Batch, BatchTask, TaskQueue

ROOT = Path(__file__).resolve().parent.parent


def test_security_headers_and_root_cache_control() -> None:
    client = TestClient(app)

    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert root_resp.headers["cache-control"] == "no-cache"
    assert root_resp.headers["x-content-type-options"] == "nosniff"
    assert root_resp.headers["x-frame-options"] == "SAMEORIGIN"
    assert root_resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"

    # Anti-FOUC theme-init script and theme-color meta appear before stylesheets
    html = root_resp.text
    assert 'meta name="color-scheme" content="dark light"' in html
    assert 'meta name="theme-color" content="#0d1117"' in html
    assert html.index('localStorage.getItem("ds-theme")') < html.index("/static/css/primer.css")
    for blocked in ("fonts.googleapis.com", "cdn.jsdelivr.net", "unpkg.com"):
        assert blocked not in html


def test_favicon_route_returns_cached_branded_svg() -> None:
    resp = TestClient(app).get("/favicon.ico")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/svg+xml")
    assert resp.headers["cache-control"] == "public, max-age=86400"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "<svg" in resp.text


async def test_security_headers_middleware_passes_through_non_http_scopes() -> None:
    called = False

    async def dummy_app(scope, receive, send):
        nonlocal called
        called = True

    middleware = SecurityHeadersMiddleware(dummy_app)
    await middleware({"type": "lifespan"}, AsyncMock(), AsyncMock())
    assert called is True


def test_gzip_middleware_uses_balanced_compresslevel() -> None:
    gzip_entries = [m for m in app.user_middleware if m.cls.__name__ == "GZipMiddleware"]
    assert len(gzip_entries) == 1
    assert gzip_entries[0].kwargs.get("compresslevel") == 5


async def test_memory_and_sqlite_health_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mem = MemoryStore()
    assert await mem.health_check() == {"backend": "memory", "ok": True}

    db_file = tmp_path / "health.db"
    store = SqliteStore(str(db_file))
    try:
        assert await store.health_check() == {"backend": "sqlite", "ok": True}

        monkeypatch.setattr(sessions_module.os, "access", lambda *_args, **_kwargs: False)
        unwritable = await store.health_check()
        assert unwritable["ok"] is False
        assert "writable" in str(unwritable["error"])
        monkeypatch.undo()

        async def _broken_acquire():
            raise RuntimeError("disk offline")

        monkeypatch.setattr(store._get_pool(), "acquire", _broken_acquire)
        broken = await store.health_check()
        assert broken == {"backend": "sqlite", "ok": False, "error": "database unavailable"}
    finally:
        await store.close()


async def test_health_endpoint_reports_db_ok_and_503_when_degraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SessionManager(db_path=str(tmp_path / "endpoint-health.db"))
    previous = getattr(app.state, "session_manager", None)
    app.state.session_manager = manager
    try:
        ok_resp = TestClient(app).get("/health")
        assert ok_resp.status_code == 200
        ok_body = ok_resp.json()
        assert ok_body["status"] == "ok"
        assert ok_body["db"] == {"backend": "sqlite", "ok": True}

        monkeypatch.setattr(
            manager,
            "health_check",
            AsyncMock(return_value={"backend": "sqlite", "ok": False, "error": "database unavailable"}),
        )
        degraded_resp = TestClient(app).get("/health")
        assert degraded_resp.status_code == 503
        degraded_body = degraded_resp.json()
        assert degraded_body["status"] == "degraded"
        assert degraded_body["db"]["ok"] is False
    finally:
        app.state.session_manager = previous
        await manager.close()


async def test_get_db_configures_concurrency_pragmas(tmp_path: Path) -> None:
    db_file = tmp_path / "pragmas.db"
    conn = await get_db(str(db_file))
    try:
        busy = await (await conn.execute("PRAGMA busy_timeout")).fetchone()
        journal = await (await conn.execute("PRAGMA journal_mode")).fetchone()
        sync = await (await conn.execute("PRAGMA synchronous")).fetchone()
        fk = await (await conn.execute("PRAGMA foreign_keys")).fetchone()
        assert busy is not None and busy[0] == 5000
        assert journal is not None and str(journal[0]).lower() == "wal"
        assert sync is not None and sync[0] == 1  # NORMAL
        assert fk is not None and fk[0] == 1
    finally:
        await conn.close()


async def test_get_db_and_task_queue_connect_close_connection_on_setup_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed_db = False

    class _FailingConn:
        row_factory = None

        async def execute(self, _sql: str):
            raise RuntimeError("pragma boom")

        async def close(self) -> None:
            nonlocal closed_db
            closed_db = True

    monkeypatch.setattr("app.db.aiosqlite.connect", AsyncMock(return_value=_FailingConn()))
    with pytest.raises(RuntimeError, match="pragma boom"):
        await get_db(str(tmp_path / "broken.db"))
    assert closed_db is True

    closed_tq = False

    class _FailingTqConn:
        row_factory = None

        async def execute(self, _sql: str):
            raise RuntimeError("tq pragma boom")

        async def close(self) -> None:
            nonlocal closed_tq
            closed_tq = True

    monkeypatch.setattr("app.task_queue.aiosqlite.connect", AsyncMock(return_value=_FailingTqConn()))
    settings = Settings(openai_api_key="test-key", session_db_path=str(tmp_path / "broken-tq.db"))
    queue = TaskQueue(settings, CircuitBreaker(), db_path=str(tmp_path / "broken-tq.db"))
    with pytest.raises(RuntimeError, match="tq pragma boom"):
        await queue._connect()
    assert closed_tq is True


def test_dockerfile_enables_proxy_headers() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert '"--proxy-headers"' in dockerfile


async def test_chat_stream_closes_underlying_iterator_on_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = SessionManager()
    session = await manager.create("https://github.com/octocat/hello-world/issues/1")
    session.status = "completed"
    await manager.save(session)

    closed = asyncio.Event()

    class _FakeAgent:
        async def chat_stream(self, _session, _message):
            try:
                yield {"type": "delta", "content": "chunk-1"}
                await asyncio.sleep(60)
            finally:
                closed.set()

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(chat_routes, "build_issue_agent", lambda *_args, **_kwargs: _FakeAgent())
    body = chat_routes.ChatRequest(session_id=session.session_id, message="hi")
    response = await chat_routes.chat_stream(
        body=body,
        clients=None,
        session_mgr=manager,
        breaker=CircuitBreaker(threshold=5, recovery=30),
        slots=InvestigationGate(2),
    )
    gen = response.body_iterator
    first = await anext(gen)
    assert "chunk-1" in str(first)
    await gen.aclose()
    assert closed.is_set()


async def test_mark_stream_interrupted_tracks_and_cleans_detached_task(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = SessionManager()
    session = await manager.create("https://github.com/octocat/hello-world/issues/2")
    claimed = await manager.try_claim_running(session.session_id, phase="exploring")
    assert claimed is not None

    real_save = manager.save
    first_call = True

    async def _cancel_first_save(sess):
        nonlocal first_call
        if first_call:
            first_call = False
            raise asyncio.CancelledError()
        await real_save(sess)

    monkeypatch.setattr(manager, "save", _cancel_first_save)
    with pytest.raises(asyncio.CancelledError):
        await services_module.mark_stream_interrupted(manager, session.session_id, 0.0)

    # Wait for the detached task tracked in _detached_tasks to finish and discard itself
    pending = list(services_module._detached_tasks)
    assert len(pending) >= 1
    await asyncio.gather(*pending)
    assert not any(t in services_module._detached_tasks for t in pending)

    updated = await manager.get(session.session_id)
    assert updated is not None
    assert updated.phase == "interrupted"
    assert updated.status == "failed"


async def test_run_command_terminates_subprocess_on_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    terminated = False
    real_terminate = patch_validation_module._terminate_process

    async def _spy_terminate(proc):
        nonlocal terminated
        terminated = True
        await real_terminate(proc)

    monkeypatch.setattr(patch_validation_module, "_terminate_process", _spy_terminate)

    cmd = f'"{sys.executable}" -c "import time; time.sleep(30)"'
    task = asyncio.create_task(
        patch_validation_module._run_command(
            cmd,
            cwd=tmp_path,
            phase="test",
            timeout_seconds=30.0,
            max_output_bytes=4096,
        )
    )
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert terminated is True


async def test_task_queue_preserves_batch_created_at_and_handles_aclose_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "batch-opt.db"
    settings = Settings(openai_api_key="test-key", session_db_path=str(db_file))
    queue = TaskQueue(settings, CircuitBreaker(), db_path=str(db_file))
    await queue.start()
    try:
        batch = Batch(
            batch_id="b-preserve-01",
            tasks=[BatchTask(task_id="t-1", issue_url="https://github.com/octocat/hello-world/issues/1")],
        )
        queue._batches[batch.batch_id] = batch
        await queue._persist_state(batch, batch.tasks[0])

        async with aiosqlite.connect(str(db_file)) as conn:
            await conn.execute(
                "UPDATE batches SET created_at = '2025-01-01T00:00:00+00:00' WHERE batch_id = ?",
                (batch.batch_id,),
            )
            await conn.commit()

        batch.status = "running"
        await queue._persist_state(batch, batch.tasks[0])

        async with aiosqlite.connect(str(db_file)) as conn:
            row = await (
                await conn.execute("SELECT created_at, status FROM batches WHERE batch_id = ?", (batch.batch_id,))
            ).fetchone()
            assert row is not None
            assert row[0] == "2025-01-01T00:00:00+00:00"
            assert row[1] == "running"

        # Simulate cancellation during investigate AND aclose raising CancelledError
        class _CancellingAgent:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            async def investigate(self, _url: str):
                raise asyncio.CancelledError()

            async def aclose(self) -> None:
                raise asyncio.CancelledError()

        monkeypatch.setattr("app.task_queue.IssueAgent", _CancellingAgent)
        with pytest.raises(asyncio.CancelledError):
            await queue._run_task(batch.batch_id, "t-1")

        assert batch.tasks[0].status == "cancelled"
        assert batch.tasks[0].finished_at is not None
        assert batch.status == "partial"
    finally:
        await queue.stop()


def test_frontend_china_reachability_ime_and_css_contracts() -> None:
    export_js = (ROOT / "app/static/js/export.js").read_text(encoding="utf-8")
    for blocked in ("cdn.jsdelivr.net", "fonts.googleapis.com", "unpkg.com"):
        assert blocked not in export_js

    markdown_js = (ROOT / "app/static/js/markdown.js").read_text(encoding="utf-8")
    assert "IA.checkCdnFailures" in markdown_js
    assert "else checkCdnFailures()" not in markdown_js

    app_js = (ROOT / "app/static/js/app.js").read_text(encoding="utf-8")
    assert "event.keyCode !== 229" in app_js
    assert "navigator.clipboard.writeText" not in app_js

    enhancements_js = (ROOT / "app/static/js/enhancements.js").read_text(encoding="utf-8")
    assert "e.isComposing || e.keyCode === 229" in enhancements_js

    primer_css = (ROOT / "app/static/css/primer.css").read_text(encoding="utf-8")
    assert "var(--textDim)" not in primer_css

    assert main_module.app.title == "GitHub Issue Agent"
