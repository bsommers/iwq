"""SQLite WAL QueueBackend implementation."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from ..models import IdeaEvent, IdeaItem, LeaseClaim
from ..store import IdeaStore


class SQLiteQueueBackend:
    """Default v1 durable queue backend powered by SQLite WAL + BEGIN IMMEDIATE."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.store = IdeaStore(db_path=db_path)

    def init_backend(self) -> None:
        self.store.init_db()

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
        return self.store.enqueue(
            title=title,
            spec_markdown=spec_markdown,
            priority=priority,
            target_profile=target_profile,
            repo_target=repo_target,
            tags=tags,
            capabilities_required=capabilities_required,
            max_attempts=max_attempts,
            idempotency_key=idempotency_key,
            actor=actor,
        )

    def get_idea(self, idea_id: str) -> IdeaItem:
        return self.store.get_idea(idea_id)

    def list_ideas(self, *, status: str | None = None, limit: int = 50) -> list[IdeaItem]:
        return self.store.list_ideas(status=status, limit=limit)

    def claim(
        self,
        *,
        worker_id: str,
        ttl_sec: int = 300,
        profiles: Sequence[str] | None = None,
    ) -> LeaseClaim:
        return self.store.claim(worker_id=worker_id, ttl_sec=ttl_sec, profiles=profiles)

    def heartbeat(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        ttl_sec: int = 300,
        status: str | None = None,
    ) -> IdeaItem:
        return self.store.heartbeat(
            idea_id=idea_id,
            worker_id=worker_id,
            lease_epoch=lease_epoch,
            ttl_sec=ttl_sec,
            status=status,
        )

    def complete(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        result_summary: dict[str, Any] | None = None,
    ) -> IdeaItem:
        return self.store.complete(
            idea_id=idea_id,
            worker_id=worker_id,
            lease_epoch=lease_epoch,
            result_summary=result_summary,
        )

    def fail(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        error_detail: str,
        retryable: bool = True,
    ) -> IdeaItem:
        return self.store.fail(
            idea_id=idea_id,
            worker_id=worker_id,
            lease_epoch=lease_epoch,
            error_detail=error_detail,
            retryable=retryable,
        )

    def cancel(self, *, idea_id: str, reason: str = "", actor: str = "operator") -> IdeaItem:
        return self.store.cancel(idea_id=idea_id, reason=reason, actor=actor)

    def reap_expired(self, *, actor: str = "reaper") -> dict[str, list[str]]:
        return self.store.reap_expired(actor=actor)

    def list_events(self, *, idea_id: str | None = None, limit: int = 100) -> list[IdeaEvent]:
        return self.store.list_events(idea_id=idea_id, limit=limit)

    def doctor(self) -> dict[str, Any]:
        return self.store.doctor()
