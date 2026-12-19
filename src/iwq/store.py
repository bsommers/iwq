"""Durable SQLite WAL storage engine with BEGIN IMMEDIATE atomic leases and fencing epochs."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Sequence

from .models import (
    ACTIVE_LEASE_STATUSES,
    ALLOWED_PROFILES,
    REAPABLE_STATUSES,
    TERMINAL_STATUSES,
    FencingError,
    IdeaEvent,
    IdeaItem,
    IdeaStatus,
    LeaseClaim,
    NotFoundError,
    ValidationError,
    compute_idempotency_key,
    generate_idea_id,
    to_iso,
    utc_now,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ideas (
    idea_id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    spec_markdown TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 50,
    status TEXT NOT NULL,
    target_profile TEXT NOT NULL DEFAULT 'auto',
    repo_target TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    attempt INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    lease_owner TEXT,
    lease_epoch INTEGER NOT NULL DEFAULT 0,
    lease_expires_at TEXT,
    result_json TEXT,
    error_detail TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ideas_status_priority
    ON ideas(status, priority DESC, created_at ASC);

CREATE INDEX IF NOT EXISTS idx_ideas_lease_expires
    ON ideas(status, lease_expires_at);

CREATE TABLE IF NOT EXISTS idea_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    idea_id TEXT NOT NULL REFERENCES ideas(idea_id),
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    lease_epoch INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_idea_events_idea_id
    ON idea_events(idea_id, event_id ASC);
"""


def default_db_path() -> Path:
    """Resolve the active SQLite database path from IWQ_DB or XDG/home default."""
    env = os.environ.get("IWQ_DB", "").strip()
    if env:
        return Path(os.path.expanduser(env))
    return Path.home() / ".local" / "share" / "iwq" / "iwq.db"


class IdeaStore:
    """Single-file SQLite WAL durable work queue store."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(os.path.expanduser(str(db_path))) if db_path else default_db_path()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=5000;")
            yield conn
        finally:
            conn.close()

    def init_db(self) -> None:
        """Create tables and indexes idempotently."""
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _row_to_item(self, row: sqlite3.Row) -> IdeaItem:
        return IdeaItem(
            idea_id=str(row["idea_id"]),
            idempotency_key=str(row["idempotency_key"]),
            title=str(row["title"]),
            spec_markdown=str(row["spec_markdown"]),
            priority=int(row["priority"]),
            status=str(row["status"]),
            target_profile=str(row["target_profile"]),
            repo_target=str(row["repo_target"] or ""),
            tags=list(json.loads(row["tags_json"] or "[]")),
            capabilities_required=list(json.loads(row["capabilities_json"] or "[]")),
            attempt=int(row["attempt"]),
            max_attempts=int(row["max_attempts"]),
            lease_owner=str(row["lease_owner"]) if row["lease_owner"] is not None else None,
            lease_epoch=int(row["lease_epoch"]),
            lease_expires_at=str(row["lease_expires_at"]) if row["lease_expires_at"] is not None else None,
            result_summary=json.loads(row["result_json"]) if row["result_json"] is not None else None,
            error_detail=str(row["error_detail"]) if row["error_detail"] is not None else None,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def _row_to_event(self, row: sqlite3.Row) -> IdeaEvent:
        return IdeaEvent(
            event_id=int(row["event_id"]),
            idea_id=str(row["idea_id"]),
            event_type=str(row["event_type"]),
            actor=str(row["actor"]),
            lease_epoch=int(row["lease_epoch"]),
            payload=dict(json.loads(row["payload_json"] or "{}")),
            created_at=str(row["created_at"]),
        )

    def _append_event(
        self,
        conn: sqlite3.Connection,
        *,
        idea_id: str,
        event_type: str,
        actor: str,
        lease_epoch: int,
        payload: dict[str, Any] | None,
        created_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO idea_events (idea_id, event_type, actor, lease_epoch, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                idea_id,
                event_type,
                actor,
                lease_epoch,
                json.dumps(payload or {}, sort_keys=True),
                created_at,
            ),
        )

    def enqueue(
        self,
        *,
        title: str,
        spec_markdown: str,
        priority: int = 50,
        target_profile: str = "auto",
        repo_target: str = "",
        tags: Sequence[str] = (),
        capabilities_required: Sequence[str] = (),
        max_attempts: int = 3,
        idempotency_key: str | None = None,
        actor: str = "submitter",
    ) -> tuple[IdeaItem, bool]:
        """Insert a new pending idea or return the existing deduplicated item."""
        clean_title = title.strip()
        if not clean_title or len(clean_title) > 160:
            raise ValidationError("title must be 1..160 non-whitespace characters")
        if not (0 <= priority <= 100):
            raise ValidationError("priority must be between 0 and 100")
        if target_profile not in ALLOWED_PROFILES:
            raise ValidationError(f"unsupported target_profile: {target_profile}")
        if max_attempts < 1:
            raise ValidationError("max_attempts must be >= 1")

        idem = (idempotency_key or "").strip() or compute_idempotency_key(
            clean_title, spec_markdown, repo_target
        )
        now_dt = utc_now()
        now_iso = to_iso(now_dt)

        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    "SELECT * FROM ideas WHERE idempotency_key = ?", (idem,)
                ).fetchone()
                if existing is not None:
                    item = self._row_to_item(existing)
                    self._append_event(
                        conn,
                        idea_id=item.idea_id,
                        event_type="deduplicated",
                        actor=actor,
                        lease_epoch=item.lease_epoch,
                        payload={"idempotency_key": idem},
                        created_at=now_iso,
                    )
                    conn.execute("COMMIT;")
                    return item, True

                idea_id = generate_idea_id(now_dt)
                conn.execute(
                    """
                    INSERT INTO ideas (
                        idea_id, idempotency_key, title, spec_markdown, priority, status,
                        target_profile, repo_target, tags_json, capabilities_json,
                        attempt, max_attempts, lease_owner, lease_epoch, lease_expires_at,
                        result_json, error_detail, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL, 0, NULL, NULL, NULL, ?, ?)
                    """,
                    (
                        idea_id,
                        idem,
                        clean_title,
                        spec_markdown,
                        int(priority),
                        IdeaStatus.PENDING.value,
                        target_profile,
                        repo_target.strip(),
                        json.dumps(list(tags)),
                        json.dumps(list(capabilities_required)),
                        int(max_attempts),
                        now_iso,
                        now_iso,
                    ),
                )
                self._append_event(
                    conn,
                    idea_id=idea_id,
                    event_type="enqueued",
                    actor=actor,
                    lease_epoch=0,
                    payload={"priority": int(priority), "target_profile": target_profile},
                    created_at=now_iso,
                )
                row = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                conn.execute("COMMIT;")
                assert row is not None
                return self._row_to_item(row), False
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_idea(self, idea_id: str) -> IdeaItem:
        """Fetch a single idea by ID or raise NotFoundError."""
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            row = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"idea not found: {idea_id}")
            return self._row_to_item(row)

    def list_ideas(self, *, status: str | None = None, limit: int = 50) -> list[IdeaItem]:
        """List ideas ordered by priority DESC, created_at ASC."""
        if limit < 1:
            raise ValidationError("limit must be >= 1")
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            if status:
                rows = conn.execute(
                    """
                    SELECT * FROM ideas WHERE status = ?
                    ORDER BY priority DESC, created_at ASC LIMIT ?
                    """,
                    (status, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM ideas
                    ORDER BY priority DESC, created_at ASC LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            return [self._row_to_item(r) for r in rows]

    def claim(
        self,
        *,
        worker_id: str,
        ttl_sec: int = 300,
        profiles: Sequence[str] | None = None,
    ) -> LeaseClaim:
        """Atomically claim the highest-priority pending idea inside BEGIN IMMEDIATE."""
        clean_worker = worker_id.strip()
        if not clean_worker:
            raise ValidationError("worker_id must be non-empty")
        if ttl_sec < 1:
            raise ValidationError("ttl_sec must be >= 1")

        now_dt = utc_now()
        now_iso = to_iso(now_dt)
        expires_iso = to_iso(now_dt + timedelta(seconds=int(ttl_sec)))

        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE;")
            try:
                if profiles:
                    profile_list = [p.strip() for p in profiles if p.strip()]
                    placeholders = ",".join("?" for _ in profile_list)
                    row = conn.execute(
                        f"""
                        SELECT * FROM ideas
                        WHERE status = 'pending' AND target_profile IN ({placeholders})
                        ORDER BY priority DESC, created_at ASC
                        LIMIT 1
                        """,
                        profile_list,
                    ).fetchone()
                else:
                    row = conn.execute(
                        """
                        SELECT * FROM ideas
                        WHERE status = 'pending'
                        ORDER BY priority DESC, created_at ASC
                        LIMIT 1
                        """
                    ).fetchone()

                if row is None:
                    conn.execute("COMMIT;")
                    return LeaseClaim(claimed=False, idea=None, lease_epoch=0)

                idea_id = str(row["idea_id"])
                new_attempt = int(row["attempt"]) + 1
                new_epoch = int(row["lease_epoch"]) + 1

                conn.execute(
                    """
                    UPDATE ideas
                    SET status = ?, attempt = ?, lease_owner = ?, lease_epoch = ?,
                        lease_expires_at = ?, updated_at = ?
                    WHERE idea_id = ? AND status = 'pending'
                    """,
                    (
                        IdeaStatus.LEASED.value,
                        new_attempt,
                        clean_worker,
                        new_epoch,
                        expires_iso,
                        now_iso,
                        idea_id,
                    ),
                )
                self._append_event(
                    conn,
                    idea_id=idea_id,
                    event_type="claimed",
                    actor=clean_worker,
                    lease_epoch=new_epoch,
                    payload={"attempt": new_attempt, "lease_expires_at": expires_iso},
                    created_at=now_iso,
                )
                updated = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                conn.execute("COMMIT;")
                assert updated is not None
                return LeaseClaim(
                    claimed=True,
                    idea=self._row_to_item(updated),
                    lease_epoch=new_epoch,
                )
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def _assert_lease(
        self,
        row: sqlite3.Row | None,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
    ) -> sqlite3.Row:
        if row is None:
            raise NotFoundError(f"idea not found: {idea_id}")
        status = str(row["status"])
        if status not in ACTIVE_LEASE_STATUSES:
            raise FencingError(f"idea {idea_id} is not actively leased (status={status})")
        if str(row["lease_owner"] or "") != worker_id.strip():
            raise FencingError(
                f"worker mismatch for {idea_id}: held by {row['lease_owner']!r}, got {worker_id!r}"
            )
        if int(row["lease_epoch"]) != int(lease_epoch):
            raise FencingError(
                f"stale lease_epoch for {idea_id}: current={row['lease_epoch']}, got={lease_epoch}"
            )
        return row

    def heartbeat(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        ttl_sec: int = 300,
        status: str | None = None,
    ) -> IdeaItem:
        """Extend an active lease and optionally advance active phase status."""
        if ttl_sec < 1:
            raise ValidationError("ttl_sec must be >= 1")
        if status is not None and status not in ACTIVE_LEASE_STATUSES:
            raise ValidationError(f"heartbeat status must be an active lease state, got {status!r}")

        now_dt = utc_now()
        now_iso = to_iso(now_dt)
        expires_iso = to_iso(now_dt + timedelta(seconds=int(ttl_sec)))

        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                row = self._assert_lease(row, idea_id=idea_id, worker_id=worker_id, lease_epoch=lease_epoch)
                next_status = status or str(row["status"])
                conn.execute(
                    """
                    UPDATE ideas
                    SET status = ?, lease_expires_at = ?, updated_at = ?
                    WHERE idea_id = ?
                    """,
                    (next_status, expires_iso, now_iso, idea_id),
                )
                event_type = "phase_changed" if status and status != str(row["status"]) else "heartbeat"
                self._append_event(
                    conn,
                    idea_id=idea_id,
                    event_type=event_type,
                    actor=worker_id,
                    lease_epoch=lease_epoch,
                    payload={"status": next_status, "lease_expires_at": expires_iso},
                    created_at=now_iso,
                )
                updated = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                conn.execute("COMMIT;")
                assert updated is not None
                return self._row_to_item(updated)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def complete(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        result_summary: dict[str, Any] | None = None,
    ) -> IdeaItem:
        """Mark a leased idea completed if worker_id and lease_epoch match."""
        now_iso = to_iso(utc_now())
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                self._assert_lease(row, idea_id=idea_id, worker_id=worker_id, lease_epoch=lease_epoch)
                conn.execute(
                    """
                    UPDATE ideas
                    SET status = ?, lease_expires_at = NULL, result_json = ?,
                        error_detail = NULL, updated_at = ?
                    WHERE idea_id = ?
                    """,
                    (
                        IdeaStatus.COMPLETED.value,
                        json.dumps(result_summary or {}, sort_keys=True),
                        now_iso,
                        idea_id,
                    ),
                )
                self._append_event(
                    conn,
                    idea_id=idea_id,
                    event_type="completed",
                    actor=worker_id,
                    lease_epoch=lease_epoch,
                    payload={"result_summary": result_summary or {}},
                    created_at=now_iso,
                )
                updated = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                conn.execute("COMMIT;")
                assert updated is not None
                return self._row_to_item(updated)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def fail(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        error_detail: str,
        retryable: bool = True,
    ) -> IdeaItem:
        """Record failure; requeue if retryable and attempts remain, else dead-letter or fail."""
        now_iso = to_iso(utc_now())
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                row = self._assert_lease(row, idea_id=idea_id, worker_id=worker_id, lease_epoch=lease_epoch)
                attempt = int(row["attempt"])
                max_attempts = int(row["max_attempts"])

                if retryable and attempt < max_attempts:
                    next_status = IdeaStatus.PENDING.value
                    event_type = "requeued"
                elif retryable:
                    next_status = IdeaStatus.DEAD_LETTER.value
                    event_type = "dead_lettered"
                else:
                    next_status = IdeaStatus.FAILED.value
                    event_type = "failed"

                conn.execute(
                    """
                    UPDATE ideas
                    SET status = ?, lease_owner = NULL, lease_expires_at = NULL,
                        error_detail = ?, updated_at = ?
                    WHERE idea_id = ?
                    """,
                    (next_status, error_detail, now_iso, idea_id),
                )
                self._append_event(
                    conn,
                    idea_id=idea_id,
                    event_type=event_type,
                    actor=worker_id,
                    lease_epoch=lease_epoch,
                    payload={"error_detail": error_detail, "retryable": retryable, "attempt": attempt},
                    created_at=now_iso,
                )
                updated = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                conn.execute("COMMIT;")
                assert updated is not None
                return self._row_to_item(updated)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def cancel(self, *, idea_id: str, reason: str = "", actor: str = "operator") -> IdeaItem:
        """Cancel a non-terminal idea."""
        now_iso = to_iso(utc_now())
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                if row is None:
                    raise NotFoundError(f"idea not found: {idea_id}")
                cur_status = str(row["status"])
                if cur_status in TERMINAL_STATUSES:
                    raise ValidationError(f"cannot cancel terminal idea {idea_id} (status={cur_status})")
                epoch = int(row["lease_epoch"])
                conn.execute(
                    """
                    UPDATE ideas
                    SET status = ?, lease_owner = NULL, lease_expires_at = NULL,
                        error_detail = ?, updated_at = ?
                    WHERE idea_id = ?
                    """,
                    (IdeaStatus.CANCELLED.value, reason or "cancelled", now_iso, idea_id),
                )
                self._append_event(
                    conn,
                    idea_id=idea_id,
                    event_type="cancelled",
                    actor=actor,
                    lease_epoch=epoch,
                    payload={"reason": reason},
                    created_at=now_iso,
                )
                updated = conn.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
                conn.execute("COMMIT;")
                assert updated is not None
                return self._row_to_item(updated)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def reap_expired(self, *, actor: str = "reaper") -> dict[str, list[str]]:
        """Requeue or dead-letter active leases whose lease_expires_at <= now."""
        now_iso = to_iso(utc_now())
        requeued: list[str] = []
        dead_lettered: list[str] = []
        placeholders = ",".join("?" for _ in REAPABLE_STATUSES)

        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE;")
            try:
                rows = conn.execute(
                    f"""
                    SELECT * FROM ideas
                    WHERE status IN ({placeholders})
                      AND lease_expires_at IS NOT NULL
                      AND lease_expires_at <= ?
                    """,
                    [*sorted(REAPABLE_STATUSES), now_iso],
                ).fetchall()

                for row in rows:
                    idea_id = str(row["idea_id"])
                    attempt = int(row["attempt"])
                    max_attempts = int(row["max_attempts"])
                    epoch = int(row["lease_epoch"])
                    if attempt < max_attempts:
                        next_status = IdeaStatus.PENDING.value
                        event_type = "reaped"
                        requeued.append(idea_id)
                    else:
                        next_status = IdeaStatus.DEAD_LETTER.value
                        event_type = "dead_lettered"
                        dead_lettered.append(idea_id)

                    conn.execute(
                        """
                        UPDATE ideas
                        SET status = ?, lease_owner = NULL, lease_expires_at = NULL,
                            error_detail = ?, updated_at = ?
                        WHERE idea_id = ?
                        """,
                        (next_status, "lease expired", now_iso, idea_id),
                    )
                    self._append_event(
                        conn,
                        idea_id=idea_id,
                        event_type=event_type,
                        actor=actor,
                        lease_epoch=epoch,
                        payload={"previous_owner": row["lease_owner"], "attempt": attempt},
                        created_at=now_iso,
                    )
                conn.execute("COMMIT;")
                return {"requeued": requeued, "dead_lettered": dead_lettered}
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def list_events(self, *, idea_id: str | None = None, limit: int = 100) -> list[IdeaEvent]:
        """Return append-only events optionally filtered by idea_id."""
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            if idea_id:
                rows = conn.execute(
                    """
                    SELECT * FROM idea_events WHERE idea_id = ?
                    ORDER BY event_id ASC LIMIT ?
                    """,
                    (idea_id, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM idea_events
                    ORDER BY event_id DESC LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            return [self._row_to_event(r) for r in rows]

    def doctor(self) -> dict[str, Any]:
        """Verify DB readiness, WAL mode, and row counts."""
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            total = conn.execute("SELECT COUNT(*) FROM ideas;").fetchone()[0]
            pending = conn.execute(
                "SELECT COUNT(*) FROM ideas WHERE status = 'pending';"
            ).fetchone()[0]
            return {
                "ok": True,
                "db_path": str(self.db_path),
                "journal_mode": str(journal),
                "total_ideas": int(total),
                "pending_ideas": int(pending),
            }
