"""Session management with optional SQLite persistence.

Provides two storage backends:
- ``MemoryStore``: in-memory, for development and testing.
- ``SqliteStore``: durable, for production deployments.

``SessionManager`` is the public facade used by the rest of the application;
it selects the backend based on the configured ``db_path`` and manages
per-session asyncio locks for in-process mutual exclusion.
"""

from __future__ import annotations

import asyncio
import builtins
import copy
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

import aiosqlite

from app.models import AnalysisReport, IssueData, SessionStatus

if TYPE_CHECKING:
    from app.db import ConnectionPool

logger = logging.getLogger(__name__)


class SessionConflictError(RuntimeError):
    """Raised when another process updated a session first."""


@dataclass
class Session:
    session_id: str
    issue_url: str
    issue: IssueData | None = None
    tree: list[str] = field(default_factory=list)
    messages: list[dict] = field(default_factory=list)
    file_cache: dict[str, str] = field(default_factory=dict)
    files_read: list[str] = field(default_factory=list)
    report: AnalysisReport | None = None
    pending_pr: dict | None = None
    display_title: str | None = None
    status: SessionStatus = "queued"
    phase: str = "queued"
    version: int = 0
    metrics: dict[str, int | float] = field(default_factory=dict)
    cancel_requested: bool = False
    error_message: str | None = None
    archived_at: str | None = None
    created_at: str = field(default_factory=lambda: _now())
    updated_at: str = field(default_factory=lambda: _now())
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)


class MemoryStore:
    """In-memory session store (dev / testing)."""

    def __init__(self, max_sessions: int = 100) -> None:
        self._sessions: dict[str, Session] = {}
        self._events: dict[str, list[dict]] = {}
        self._max = max_sessions

    async def create(self, issue_url: str) -> Session:
        # 16 hex chars = 64 bit 熵：未配置 API_KEY 时会话 ID 是唯一的访问凭证，
        # 48 bit（12 hex）在可枚举性上偏弱
        sid = uuid.uuid4().hex[:16]
        session = Session(session_id=sid, issue_url=issue_url)
        self._sessions[sid] = session
        self._events[sid] = []
        self._evict()
        return session

    async def get(self, session_id: str) -> Session | None:
        """Return a *copy* of the stored session.

        Returning the live object made MemoryStore behave differently from
        SqliteStore (which deserializes a fresh object per call and relies on the
        optimistic-lock version), so concurrent-request bugs stayed invisible in
        ``:memory:``/dev mode.  The shared ``lock`` is preserved on purpose — it
        is what serializes writes for one session.
        """
        stored = self._sessions.get(session_id)
        if stored is None:
            return None
        clone = copy.copy(stored)
        clone.messages = copy.deepcopy(stored.messages)
        clone.metrics = dict(stored.metrics)
        clone.file_cache = dict(stored.file_cache)
        clone.files_read = list(stored.files_read)
        clone.tree = list(stored.tree)
        clone.issue = copy.deepcopy(stored.issue)
        clone.report = copy.deepcopy(stored.report)
        clone.pending_pr = copy.deepcopy(stored.pending_pr)
        return clone

    async def save(self, session: Session) -> None:
        stored = self._sessions.get(session.session_id)
        if stored is not None and stored is not session and stored.version != session.version:
            raise SessionConflictError(
                f"Session {session.session_id} was updated concurrently "
                f"(in memory v{session.version}, stored v{stored.version})"
            )
        session.updated_at = _now()
        session.version += 1
        self._sessions[session.session_id] = session

    async def try_claim_running(self, session_id: str, *, phase: str = "starting") -> Session | None:
        """Atomically flip a non-running session to ``running`` (investigation lease).

        Returns the refreshed session, or ``None`` when another request already owns
        the lease — mirrors ``SqliteStore.try_claim_running`` so ``:memory:`` behaves
        like the durable backend.
        """
        stored = self._sessions.get(session_id)
        if stored is None or stored.status == "running":
            return None
        stored.status = "running"
        stored.phase = phase
        stored.cancel_requested = False
        stored.error_message = None
        stored.updated_at = _now()
        stored.version += 1
        return await self.get(session_id)

    async def append_event(self, session_id: str, event: dict) -> dict:
        records = self._events.setdefault(session_id, [])
        record = {**event, "sequence": len(records) + 1, "created_at": _now()}
        records.append(record)
        return record

    async def append_events(self, session_id: str, events: list[dict]) -> int:
        """Bulk-append events (import path): one call instead of N round trips."""
        records = self._events.setdefault(session_id, [])
        for event in events:
            records.append({**event, "sequence": len(records) + 1, "created_at": _now()})
        return len(events)

    async def list_events(self, session_id: str) -> list[dict]:
        return list(self._events.get(session_id, []))

    async def request_cancel(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None or session.status != "running":
            return False
        session.cancel_requested = True
        session.updated_at = _now()
        session.version += 1
        return True

    async def is_cancel_requested(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        return bool(session and session.cancel_requested)

    async def recover_stale(self, cutoff: str) -> int:
        recovered = 0
        for session in self._sessions.values():
            if session.status == "running" and session.updated_at < cutoff:
                session.status = "failed"
                session.phase = "interrupted"
                session.error_message = "Investigation was interrupted before completion"
                session.updated_at = _now()
                session.version += 1
                recovered += 1
        return recovered

    async def save_pr_proposal(self, session_id: str, proposal: dict) -> None:
        if session := self._sessions.get(session_id):
            session.pending_pr = proposal

    async def get_pr_proposal(self, session_id: str) -> dict | None:
        if session := self._sessions.get(session_id):
            return session.pending_pr
        return None

    async def delete_pr_proposal(self, session_id: str) -> None:
        if session := self._sessions.get(session_id):
            session.pending_pr = None

    async def list(self, *, archived: bool, query: str, limit: int, offset: int = 0) -> list[Session]:
        normalized_query = query.casefold().strip()
        sessions = [
            session
            for session in self._sessions.values()
            if (session.archived_at is not None) == archived
            and (not normalized_query or normalized_query in _session_search_text(session))
        ]
        sorted_sessions = sorted(sessions, key=lambda session: session.updated_at, reverse=True)
        return sorted_sessions[offset : offset + limit]

    async def delete(self, session_id: str) -> bool:
        self._events.pop(session_id, None)
        return self._sessions.pop(session_id, None) is not None

    async def update_metrics(self, session_id: str, metrics: dict) -> None:
        """MemoryStore 中 metrics 直接写回 session 对象（若存在）。"""
        if session := self._sessions.get(session_id):
            session.metrics = dict(metrics)

    async def touch(self, session_id: str) -> None:
        """轻量刷新 updated_at（SSE 心跳），不递增 version、不触碰其他字段。"""
        if session := self._sessions.get(session_id):
            session.updated_at = _now()

    async def clear_events(self, session_id: str) -> None:
        """清空事件/报告/指标，为干净续跑做准备（保留会话基本信息与 issue）。"""
        self._events[session_id] = []
        if session := self._sessions.get(session_id):
            session.report = None
            session.metrics = {}
            session.error_message = None

    async def health_check(self) -> dict[str, object]:
        return {"backend": "memory", "ok": True}

    def _evict(self) -> None:
        while len(self._sessions) > self._max:
            oldest = next(iter(self._sessions))
            del self._sessions[oldest]
            self._events.pop(oldest, None)


class SqliteStore:
    """SQLite-backed session store (production).

    使用连接池（ConnectionPool）替代单一 aiosqlite.Connection，让 WAL 模式下
    的读操作真正并发。写操作仍受 SQLite 自身锁约束串行执行，但读不再被
    长事务阻塞。每个方法通过 ``async with self._conn() as db`` 获取连接，
    异常时连接也会被归还到池中，避免泄漏。
    """

    def __init__(self, db_path: str) -> None:
        self._path = db_path
        self._pool: ConnectionPool | None = None

    def _get_pool(self) -> ConnectionPool:
        if self._pool is None:
            from app.db import ConnectionPool

            self._pool = ConnectionPool(self._path)
        return self._pool

    @asynccontextmanager
    async def _conn(self):
        """从池中借出连接，作用域结束自动归还。"""
        pool = self._get_pool()
        conn = await pool.acquire()
        try:
            yield conn
        finally:
            await pool.release(conn)

    async def create(self, issue_url: str) -> Session:
        # 16 hex chars = 64 bit 熵，与 MemoryStore 保持一致
        sid = uuid.uuid4().hex[:16]
        now = _now()
        async with self._conn() as db:
            await db.execute(
                "INSERT INTO sessions (session_id, issue_url, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (sid, issue_url, now, now),
            )
            await db.commit()
        return Session(session_id=sid, issue_url=issue_url, created_at=now, updated_at=now)

    async def get(self, session_id: str) -> Session | None:
        async with self._conn() as db:
            row = await (await db.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,))).fetchone()
        if row is None:
            return None
        return _row_to_session(row)

    async def save(self, session: Session) -> None:
        session.updated_at = _now()
        async with self._conn() as db:
            # Merge DB metrics into memory: update_metrics writes directly to DB
            # bypassing save(), so DB may hold keys the in-memory session lacks.
            row = await (
                await db.execute(
                    "SELECT metrics_json FROM sessions WHERE session_id=?",
                    (session.session_id,),
                )
            ).fetchone()
            if row and row["metrics_json"]:
                try:
                    db_metrics = json.loads(row["metrics_json"])
                    # DB supplements missing keys; memory overwrites existing
                    merged = {**db_metrics, **session.metrics}
                    session.metrics = merged
                except (json.JSONDecodeError, TypeError):
                    pass

            cursor = await db.execute(
                """UPDATE sessions SET issue_json=?, tree_json=?, messages_json=?, file_cache_json=?,
                   files_read_json=?, report_json=?, display_title=?, status=?, phase=?, metrics_json=?,
                   cancel_requested=?, error_message=?, archived_at=?, updated_at=?, version=version+1
                   WHERE session_id=? AND version=?""",
                (
                    session.issue.model_dump_json() if session.issue else None,
                    json.dumps(session.tree, ensure_ascii=False),
                    json.dumps(session.messages, ensure_ascii=False, default=str),
                    json.dumps(session.file_cache, ensure_ascii=False),
                    json.dumps(session.files_read, ensure_ascii=False),
                    session.report.model_dump_json() if session.report else None,
                    session.display_title,
                    session.status,
                    session.phase,
                    json.dumps(session.metrics, ensure_ascii=False),
                    int(session.cancel_requested),
                    session.error_message,
                    session.archived_at,
                    session.updated_at,
                    session.session_id,
                    session.version,
                ),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                raise SessionConflictError(f"Session {session.session_id} was updated concurrently")
            await db.commit()
        session.version += 1

    async def try_claim_running(self, session_id: str, *, phase: str = "starting") -> Session | None:
        """Atomically flip a non-running session to ``running`` (investigation lease).

        Returns the refreshed session, or ``None`` when another request already owns the
        lease.  Without this guard two concurrent investigations of the same session would
        both run ``clear_events`` (deleting each other's event history) and then fight over
        the optimistic-lock version, potentially leaving the session without a terminal state.
        """
        async with self._conn() as db:
            cursor = await db.execute(
                "UPDATE sessions SET status='running', phase=?, cancel_requested=0,"
                " error_message=NULL, updated_at=?, version=version+1"
                " WHERE session_id=? AND status != 'running'",
                (phase, _now(), session_id),
            )
            await db.commit()
            if cursor.rowcount != 1:
                return None
        return await self.get(session_id)

    async def append_events(self, session_id: str, events: list[dict]) -> int:
        """Bulk-insert events in ONE transaction.

        The import path used to call ``append_event`` per row (up to 5000 separate commits
        for a 5 MB payload), holding the single SQLite writer for the whole import.
        """
        if not events:
            return 0
        now = _now()
        rows = [
            (
                session_id,
                event["type"],
                json.dumps(event.get("data"), ensure_ascii=False, default=str)
                if event.get("data") is not None
                else None,
                event.get("message", ""),
                now,
            )
            for event in events
        ]
        async with self._conn() as db:
            await db.executemany(
                "INSERT INTO session_events"
                " (session_id, event_type, data_json, message, created_at)"
                " VALUES (?,?,?,?,?)",
                rows,
            )
            await db.commit()
        return len(rows)

    async def append_event(self, session_id: str, event: dict) -> dict:
        async with self._conn() as db:
            cursor = await db.execute(
                "INSERT INTO session_events"
                " (session_id, event_type, data_json, message, created_at)"
                " VALUES (?,?,?,?,?)",
                (
                    session_id,
                    event["type"],
                    (
                        json.dumps(event.get("data"), ensure_ascii=False, default=str)
                        if event.get("data") is not None
                        else None
                    ),
                    event.get("message", ""),
                    _now(),
                ),
            )
            await db.commit()
        return {
            **event,
            "sequence": cursor.lastrowid,
            "created_at": _now(),
        }

    async def list_events(self, session_id: str) -> list[dict]:
        async with self._conn() as db:
            rows = await (
                await db.execute(
                    "SELECT id, event_type, data_json, message, created_at FROM session_events "
                    "WHERE session_id=? ORDER BY id",
                    (session_id,),
                )
            ).fetchall()
        return [
            {
                "sequence": row["id"],
                "type": row["event_type"],
                "data": json.loads(row["data_json"]) if row["data_json"] else None,
                "message": row["message"] or "",
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    async def request_cancel(self, session_id: str) -> bool:
        async with self._conn() as db:
            cursor = await db.execute(
                "UPDATE sessions SET cancel_requested=1, updated_at=?, version=version+1 "
                "WHERE session_id=? AND status='running'",
                (_now(), session_id),
            )
            await db.commit()
        return cursor.rowcount == 1

    async def is_cancel_requested(self, session_id: str) -> bool:
        async with self._conn() as db:
            row = await (
                await db.execute("SELECT cancel_requested FROM sessions WHERE session_id=?", (session_id,))
            ).fetchone()
        return bool(row and row["cancel_requested"])

    async def recover_stale(self, cutoff: str) -> int:
        async with self._conn() as db:
            cursor = await db.execute(
                """UPDATE sessions
                   SET status='failed', phase='interrupted',
                       error_message='Investigation was interrupted before completion',
                       updated_at=?, version=version+1
                   WHERE status='running' AND updated_at < ?""",
                (_now(), cutoff),
            )
            await db.commit()
        return cursor.rowcount

    async def save_pr_proposal(self, session_id: str, proposal: dict) -> None:
        async with self._conn() as db:
            await db.execute(
                "INSERT OR REPLACE INTO pending_pr (session_id, branch, title, body, changes_json) VALUES (?,?,?,?,?)",
                (
                    session_id,
                    proposal["branch"],
                    proposal["title"],
                    proposal["body"],
                    json.dumps(proposal.get("changes", []), ensure_ascii=False),
                ),
            )
            await db.commit()

    async def get_pr_proposal(self, session_id: str) -> dict | None:
        async with self._conn() as db:
            row = await (await db.execute("SELECT * FROM pending_pr WHERE session_id = ?", (session_id,))).fetchone()
        if row is None:
            return None
        return {
            "branch": row["branch"],
            "title": row["title"],
            "body": row["body"],
            "changes": json.loads(row["changes_json"]),
        }

    async def delete_pr_proposal(self, session_id: str) -> None:
        async with self._conn() as db:
            await db.execute("DELETE FROM pending_pr WHERE session_id = ?", (session_id,))
            await db.commit()

    async def list(self, *, archived: bool, query: str, limit: int, offset: int = 0) -> list[Session]:
        clauses: list[str] = []
        params: list[object] = []
        clauses.append("archived_at IS NOT NULL" if archived else "archived_at IS NULL")
        if query.strip():
            pattern = f"%{query.strip()}%"
            # 只搜 issue_url / display_title / issue 标题（json_extract 只取标题字段），
            # 避免对整个 issue_json（含 body/comments 大文本）做 LIKE 全表扫描。
            # 与 MemoryStore._session_search_text 的语义保持一致；DB 由 retention purge 兜底有界。
            clauses.append("(issue_url LIKE ? OR display_title LIKE ? OR json_extract(issue_json, '$.title') LIKE ?)")
            params.extend([pattern, pattern, pattern])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([limit, offset])
        async with self._conn() as db:
            rows = await (
                await db.execute(
                    "SELECT session_id, issue_url, issue_json, display_title, status, phase, version, "
                    "metrics_json, cancel_requested, error_message, archived_at, created_at, updated_at "
                    f"FROM sessions {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                    params,
                )
            ).fetchall()
        return [_row_to_summary_session(row) for row in rows]

    async def delete(self, session_id: str) -> bool:
        async with self._conn() as db:
            await db.execute("DELETE FROM pending_pr WHERE session_id = ?", (session_id,))
            cursor = await db.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
            await db.commit()
        return cursor.rowcount > 0

    async def update_metrics(self, session_id: str, metrics: dict) -> None:
        """轻量更新 metrics 列，不触碰 version 也不写完整 session。

        实时调查过程中工具调用频繁，每次走完整 save() 会触发乐观锁版本递增
        并可能与 stream 端点的 save 竞争。此方法只更新 metrics_json + updated_at，
        供前端实时展示调查轨迹指标。

        与 save() 的配合：save() 前会先读回 DB metrics 并合并（内存缺的键由 DB
        补充、内存已有的键以内存为准），因此 update_metrics 的写入不会在随后的
        save() 中丢失；极端并发下可能存在毫秒级窗口的内存覆盖，单进程部署下
        同一 session 对象累积指标，实际影响可忽略。
        """
        async with self._conn() as db:
            await db.execute(
                "UPDATE sessions SET metrics_json=?, updated_at=? WHERE session_id=?",
                (json.dumps(metrics, ensure_ascii=False), _now(), session_id),
            )
            await db.commit()

    async def touch(self, session_id: str) -> None:
        """轻量刷新 updated_at（SSE 心跳），不递增 version，避免与 stream save 竞争。"""
        async with self._conn() as db:
            await db.execute(
                "UPDATE sessions SET updated_at=? WHERE session_id=?",
                (_now(), session_id),
            )
            await db.commit()

    async def clear_events(self, session_id: str) -> None:
        """清空事件/报告/指标，为干净续跑做准备。

        不触碰 version / status（status 由调用方在续跑开始时设为 running），
        仅删除残留事件并清空报告/指标/错误信息，使续跑从干净状态开始。
        """
        async with self._conn() as db:
            await db.execute("DELETE FROM session_events WHERE session_id=?", (session_id,))
            await db.execute(
                "UPDATE sessions SET report_json=NULL, metrics_json='{}', error_message=NULL, updated_at=? "
                "WHERE session_id=?",
                (_now(), session_id),
            )
            await db.commit()

    async def purge_old(self, retention_days: int) -> builtins.list[str]:
        """Delete terminal-state sessions older than retention_days.

        Returns the list of deleted session_id values so callers can clean
        up in-memory state (e.g. SessionManager._locks).
        """
        from datetime import UTC, datetime, timedelta

        cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).isoformat(timespec="seconds")
        async with self._conn() as db:
            # 先查出即将删除的 session_id，供调用方清理内存状态
            rows = await (
                await db.execute(
                    "SELECT session_id FROM sessions"
                    " WHERE status IN ('completed','failed','cancelled')"
                    " AND updated_at < ?",
                    (cutoff,),
                )
            ).fetchall()
            deleted_ids = [row["session_id"] for row in rows]
            if not deleted_ids:
                await db.commit()
                return []
            # Delete associated events and PR proposals first (FK cascade may not cover pending_pr)
            await db.execute(
                "DELETE FROM pending_pr WHERE session_id IN "
                "(SELECT session_id FROM sessions"
                " WHERE status IN ('completed','failed','cancelled')"
                " AND updated_at < ?)",
                (cutoff,),
            )
            await db.execute(
                "DELETE FROM session_events WHERE session_id IN "
                "(SELECT session_id FROM sessions"
                " WHERE status IN ('completed','failed','cancelled')"
                " AND updated_at < ?)",
                (cutoff,),
            )
            await db.execute(
                "DELETE FROM sessions WHERE status IN ('completed','failed','cancelled') AND updated_at < ?",
                (cutoff,),
            )
            await db.commit()
        return deleted_ids

    async def health_check(self) -> dict[str, object]:
        """Verify SQLite connectivity and storage writability without mutating data."""
        try:
            async with self._conn() as db:
                await (await db.execute("SELECT 1")).fetchone()
            db_file = Path(self._path)
            target = db_file if db_file.exists() else db_file.parent
            if not os.access(target, os.W_OK):
                return {"backend": "sqlite", "ok": False, "error": "database path is not writable"}
        except Exception as error:
            logger.warning("SQLite health check failed: %s", error)
            return {"backend": "sqlite", "ok": False, "error": "database unavailable"}
        return {"backend": "sqlite", "ok": True}

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None


class SessionManager:
    def __init__(self, db_path: str | None = None) -> None:
        self._store: SqliteStore | MemoryStore
        if db_path and db_path != ":memory:":
            self._store = SqliteStore(db_path)
        else:
            self._store = MemoryStore()
        self._locks: dict[str, asyncio.Lock] = {}

    async def create(self, issue_url: str) -> Session:
        session = await self._store.create(issue_url)
        session.lock = self._locks.setdefault(session.session_id, asyncio.Lock())
        return session

    async def get(self, session_id: str) -> Session | None:
        session = await self._store.get(session_id)
        if session is not None:
            session.lock = self._locks.setdefault(session_id, asyncio.Lock())
            session.pending_pr = await self._store.get_pr_proposal(session_id)
        return session

    async def save(self, session: Session) -> None:
        await self._store.save(session)
        if session.pending_pr is not None:
            await self._store.save_pr_proposal(session.session_id, session.pending_pr)

    async def append_event(self, session_id: str, event: dict) -> dict:
        return await self._store.append_event(session_id, event)

    async def append_events(self, session_id: str, events: list[dict]) -> int:
        """Bulk-append events (import path) in a single store transaction."""
        return await self._store.append_events(session_id, events)

    async def try_claim_running(self, session_id: str, *, phase: str = "starting") -> Session | None:
        """Acquire the per-session investigation lease; ``None`` when already running."""
        claimed = await self._store.try_claim_running(session_id, phase=phase)
        if claimed is not None:
            claimed.lock = self._locks.setdefault(session_id, asyncio.Lock())
        return claimed

    async def list_events(self, session_id: str) -> list[dict]:
        return await self._store.list_events(session_id)

    async def request_cancel(self, session_id: str) -> bool:
        return await self._store.request_cancel(session_id)

    async def is_cancel_requested(self, session_id: str) -> bool:
        return await self._store.is_cancel_requested(session_id)

    async def recover_stale(self, cutoff: str) -> int:
        return await self._store.recover_stale(cutoff)

    async def save_pr_proposal(self, session_id: str, proposal: dict) -> None:
        await self._store.save_pr_proposal(session_id, proposal)

    async def get_pr_proposal(self, session_id: str) -> dict | None:
        return await self._store.get_pr_proposal(session_id)

    async def delete_pr_proposal(self, session_id: str) -> None:
        await self._store.delete_pr_proposal(session_id)

    async def list(self, *, archived: bool = False, query: str = "", limit: int = 50, offset: int = 0) -> list[Session]:
        return await self._store.list(
            archived=archived,
            query=query,
            limit=max(1, min(limit, 100)),
            offset=max(0, offset),
        )

    async def delete(self, session_id: str) -> bool:
        deleted = await self._store.delete(session_id)
        if deleted:
            self._locks.pop(session_id, None)
        return deleted

    async def purge_old_sessions(self, retention_days: int) -> int:
        """Delete completed/failed/cancelled sessions older than retention_days.

        Returns the number of sessions purged.  Only supported on SqliteStore;
        MemoryStore is a no-op (returns 0).
        """
        if isinstance(self._store, SqliteStore):
            deleted_ids = await self._store.purge_old(retention_days)
            # 清理已删除 session 对应的锁，避免 _locks 字典无限增长
            for sid in deleted_ids:
                self._locks.pop(sid, None)
            return len(deleted_ids)
        return 0

    async def update_metrics(self, session_id: str, metrics: dict) -> None:
        """轻量更新 metrics，不触发乐观锁版本递增。

        供实时调查流在工具调用时频繁刷新指标使用，避免与主 save() 竞争。
        """
        await self._store.update_metrics(session_id, metrics)

    async def touch(self, session_id: str) -> None:
        """轻量刷新 updated_at（SSE 心跳），保持活跃会话不被 stale recovery 误伤。"""
        await self._store.touch(session_id)

    async def clear_events(self, session_id: str) -> None:
        """清空事件/报告/指标，为干净续跑做准备。"""
        await self._store.clear_events(session_id)

    async def health_check(self) -> dict[str, object]:
        return await self._store.health_check()

    async def close(self) -> None:
        if isinstance(self._store, SqliteStore):
            await self._store.close()


def _row_to_session(row: aiosqlite.Row) -> Session:
    """Deserialize a SQLite row into a Session dataclass instance."""
    now = _now()
    raw_status = row["status"] or "queued"
    status = (
        cast(SessionStatus, raw_status)
        if raw_status in {"queued", "running", "completed", "failed", "cancelled"}
        else "queued"
    )
    s = Session(
        session_id=row["session_id"],
        issue_url=row["issue_url"],
        display_title=row["display_title"],
        status=status,
        phase=row["phase"] or "queued",
        version=row["version"] or 0,
        cancel_requested=bool(row["cancel_requested"]),
        error_message=row["error_message"],
        archived_at=row["archived_at"],
        created_at=row["created_at"] or now,
        updated_at=row["updated_at"] or now,
    )
    sid = s.session_id

    def _safe_parse(label: str, raw: str | None, parser):
        """解析 JSON 字段，失败时记录日志而非静默吞掉。"""
        if not raw:
            return
        try:
            return parser(raw)
        except Exception as e:  # noqa: BLE001 — 降级保留默认值，但记录日志便于排查
            logger.warning("Failed to parse %s for session %s: %s", label, sid, e)
            return None

    s.metrics = _safe_parse("metrics", row["metrics_json"], lambda v: json.loads(v)) or {}
    s.issue = _safe_parse("issue", row["issue_json"], IssueData.model_validate_json)
    s.tree = _safe_parse("tree", row["tree_json"], json.loads) or []
    s.messages = _safe_parse("messages", row["messages_json"], json.loads) or []
    s.file_cache = _safe_parse("file_cache", row["file_cache_json"], json.loads) or {}
    s.files_read = _safe_parse("files_read", row["files_read_json"], json.loads) or []
    s.report = _safe_parse("report", row["report_json"], AnalysisReport.model_validate_json)
    return s


def _row_to_summary_session(row: aiosqlite.Row) -> Session:
    """Deserialize only fields required by SessionSummary list responses.

    Large tree, message, file-cache and report JSON columns are deliberately not
    selected or parsed here. Detail endpoints continue to use _row_to_session.
    """
    now = _now()
    raw_status = row["status"] or "queued"
    status = (
        cast(SessionStatus, raw_status)
        if raw_status in {"queued", "running", "completed", "failed", "cancelled"}
        else "queued"
    )
    session = Session(
        session_id=row["session_id"],
        issue_url=row["issue_url"],
        display_title=row["display_title"],
        status=status,
        phase=row["phase"] or "queued",
        version=row["version"] or 0,
        cancel_requested=bool(row["cancel_requested"]),
        error_message=row["error_message"],
        archived_at=row["archived_at"],
        created_at=row["created_at"] or now,
        updated_at=row["updated_at"] or now,
    )
    try:
        session.metrics = json.loads(row["metrics_json"]) if row["metrics_json"] else {}
    except (json.JSONDecodeError, TypeError):
        logger.warning("Failed to parse metrics for session %s", session.session_id)
    try:
        session.issue = IssueData.model_validate_json(row["issue_json"]) if row["issue_json"] else None
    except (ValueError, TypeError) as error:
        logger.warning("Failed to parse issue for session %s: %s", session.session_id, error)
    return session


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _session_search_text(session: Session) -> str:
    issue_title = session.issue.title if session.issue else ""
    repository = f"{session.issue.owner}/{session.issue.repo}" if session.issue else ""
    return " ".join((session.issue_url, session.display_title or "", issue_title, repository)).casefold()
