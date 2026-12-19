"""Abstract QueueBackend protocol separating IWQ surfaces from storage/workflow engines."""

from __future__ import annotations

from typing import Any, Protocol, Sequence

from ..models import IdeaEvent, IdeaItem, LeaseClaim


class QueueBackend(Protocol):
    """Contract implemented by SQLiteQueueBackend (v1) and TemporalQueueBackend (Phase 2)."""

    def init_backend(self) -> None: ...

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
    ) -> tuple[IdeaItem, bool]: ...

    def get_idea(self, idea_id: str) -> IdeaItem: ...

    def list_ideas(self, *, status: str | None = None, limit: int = 50) -> list[IdeaItem]: ...

    def claim(
        self,
        *,
        worker_id: str,
        ttl_sec: int = 300,
        profiles: Sequence[str] | None = None,
    ) -> LeaseClaim: ...

    def heartbeat(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        ttl_sec: int = 300,
        status: str | None = None,
    ) -> IdeaItem: ...

    def complete(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        result_summary: dict[str, Any] | None = None,
    ) -> IdeaItem: ...

    def fail(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        error_detail: str,
        retryable: bool = True,
    ) -> IdeaItem: ...

    def cancel(self, *, idea_id: str, reason: str = "", actor: str = "operator") -> IdeaItem: ...

    def reap_expired(self, *, actor: str = "reaper") -> dict[str, list[str]]: ...

    def list_events(self, *, idea_id: str | None = None, limit: int = 100) -> list[IdeaEvent]: ...

    def doctor(self) -> dict[str, Any]: ...
