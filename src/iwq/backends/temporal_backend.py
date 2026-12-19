"""Phase 2 Temporal durable workflow backend contract and configuration."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..models import IdeaEvent, IdeaItem, LeaseClaim, NotConfiguredError


TEMPORAL_ACTIVITIES: tuple[str, ...] = (
    "EnrichIdea",
    "SpecGate",
    "ProvisionWorkspace",
    "DispatchWorker",
    "VerifyGate",
    "ShipApproval",
)

TEMPORAL_SIGNALS: tuple[str, ...] = (
    "approve_ship",
    "pause_execution",
    "resume_execution",
    "cancel_idea",
)


@dataclass(slots=True)
class TemporalConfig:
    """Connection and workflow settings for Phase 2 Temporal integration."""

    target_host: str = "127.0.0.1:7233"
    namespace: str = "default"
    task_queue: str = "iwq-ideas"
    workflow_name: str = "IdeaWorkflow"
    activity_heartbeat_sec: int = 30
    activities: tuple[str, ...] = field(default=TEMPORAL_ACTIVITIES)
    signals: tuple[str, ...] = field(default=TEMPORAL_SIGNALS)


class TemporalQueueBackend:
    """Phase 2 Temporal adapter stub honoring QueueBackend.

    Raises NotConfiguredError cleanly when the optional `temporalio` SDK
    or live Temporal cluster is not configured on the host.
    """

    def __init__(self, config: TemporalConfig | None = None) -> None:
        self.config = config or TemporalConfig()

    @staticmethod
    def sdk_installed() -> bool:
        return importlib.util.find_spec("temporalio") is not None

    def _require_ready(self) -> None:
        if not self.sdk_installed():
            raise NotConfiguredError(
                "Temporal backend requires `pip install 'iwq[temporal]'` and a running Temporal server "
                f"(target={self.config.target_host})."
            )
        raise NotConfiguredError(
            "TemporalQueueBackend Phase 2 live worker bridge is not configured; "
            "use SQLiteQueueBackend for v0.1.0."
        )

    def init_backend(self) -> None:
        self._require_ready()

    def enqueue(self, **kwargs: Any) -> tuple[IdeaItem, bool]:
        self._require_ready()
        raise AssertionError("unreachable")

    def get_idea(self, idea_id: str) -> IdeaItem:
        self._require_ready()
        raise AssertionError("unreachable")

    def list_ideas(self, *, status: str | None = None, limit: int = 50) -> list[IdeaItem]:
        self._require_ready()
        raise AssertionError("unreachable")

    def claim(
        self,
        *,
        worker_id: str,
        ttl_sec: int = 300,
        profiles: Sequence[str] | None = None,
    ) -> LeaseClaim:
        self._require_ready()
        raise AssertionError("unreachable")

    def heartbeat(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        ttl_sec: int = 300,
        status: str | None = None,
    ) -> IdeaItem:
        self._require_ready()
        raise AssertionError("unreachable")

    def complete(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        result_summary: dict[str, Any] | None = None,
    ) -> IdeaItem:
        self._require_ready()
        raise AssertionError("unreachable")

    def fail(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        error_detail: str,
        retryable: bool = True,
    ) -> IdeaItem:
        self._require_ready()
        raise AssertionError("unreachable")

    def cancel(self, *, idea_id: str, reason: str = "", actor: str = "operator") -> IdeaItem:
        self._require_ready()
        raise AssertionError("unreachable")

    def reap_expired(self, *, actor: str = "reaper") -> dict[str, list[str]]:
        self._require_ready()
        raise AssertionError("unreachable")

    def list_events(self, *, idea_id: str | None = None, limit: int = 100) -> list[IdeaEvent]:
        self._require_ready()
        raise AssertionError("unreachable")

    def doctor(self) -> dict[str, Any]:
        return {
            "ok": False,
            "backend": "temporal",
            "sdk_installed": self.sdk_installed(),
            "target_host": self.config.target_host,
            "namespace": self.config.namespace,
            "task_queue": self.config.task_queue,
        }
