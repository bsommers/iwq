"""Phase 2 Temporal durable workflow backend, transport protocol, and IdeaWorkflow."""

from __future__ import annotations

import asyncio
import importlib.util
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Protocol, Sequence

from ..models import (
    ACTIVE_LEASE_STATUSES,
    ALLOWED_PROFILES,
    REAPABLE_STATUSES,
    TERMINAL_STATUSES,
    FencingError,
    IdeaEvent,
    IdeaItem,
    IdeaStatus,
    LeaseClaim,
    NotConfiguredError,
    NotFoundError,
    ValidationError,
    compute_idempotency_key,
    generate_idea_id,
    parse_iso,
    to_iso,
    utc_now,
)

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


class TemporalTransport(Protocol):
    """Transport abstraction separating TemporalQueueBackend from SDK vs in-memory execution."""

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

    def signal_idea(
        self, idea_id: str, signal_name: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]: ...

    def query_workflow_state(self, idea_id: str) -> dict[str, Any]: ...

    def health(self) -> dict[str, Any]: ...


def _validate_enqueue_inputs(
    *,
    title: str,
    priority: int,
    target_profile: str,
    max_attempts: int,
) -> str:
    clean_title = title.strip()
    if not clean_title or len(clean_title) > 160:
        raise ValidationError("title must be 1..160 non-whitespace characters")
    if not (0 <= priority <= 100):
        raise ValidationError("priority must be between 0 and 100")
    if target_profile not in ALLOWED_PROFILES:
        raise ValidationError(f"unsupported target_profile: {target_profile}")
    if max_attempts < 1:
        raise ValidationError("max_attempts must be >= 1")
    return clean_title


def _validate_limit(limit: int) -> None:
    if limit < 1:
        raise ValidationError("limit must be >= 1")


def _clone_item(item: IdeaItem) -> IdeaItem:
    return IdeaItem(
        idea_id=item.idea_id,
        idempotency_key=item.idempotency_key,
        title=item.title,
        spec_markdown=item.spec_markdown,
        priority=item.priority,
        status=item.status,
        target_profile=item.target_profile,
        repo_target=item.repo_target,
        tags=list(item.tags),
        capabilities_required=list(item.capabilities_required),
        attempt=item.attempt,
        max_attempts=item.max_attempts,
        lease_owner=item.lease_owner,
        lease_epoch=item.lease_epoch,
        lease_expires_at=item.lease_expires_at,
        result_summary=dict(item.result_summary) if item.result_summary is not None else None,
        error_detail=item.error_detail,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def _clone_event(event: IdeaEvent) -> IdeaEvent:
    return IdeaEvent(
        event_id=event.event_id,
        idea_id=event.idea_id,
        event_type=event.event_type,
        actor=event.actor,
        lease_epoch=event.lease_epoch,
        payload=dict(event.payload),
        created_at=event.created_at,
    )


def _dict_to_item(data: dict[str, Any]) -> IdeaItem:
    return IdeaItem(
        idea_id=str(data["idea_id"]),
        idempotency_key=str(data["idempotency_key"]),
        title=str(data["title"]),
        spec_markdown=str(data["spec_markdown"]),
        priority=int(data["priority"]),
        status=str(data["status"]),
        target_profile=str(data["target_profile"]),
        repo_target=str(data.get("repo_target") or ""),
        tags=list(data.get("tags") or ()),
        capabilities_required=list(data.get("capabilities_required") or ()),
        attempt=int(data.get("attempt", 0)),
        max_attempts=int(data.get("max_attempts", 3)),
        lease_owner=str(data["lease_owner"]) if data.get("lease_owner") is not None else None,
        lease_epoch=int(data.get("lease_epoch", 0)),
        lease_expires_at=(
            str(data["lease_expires_at"]) if data.get("lease_expires_at") is not None else None
        ),
        result_summary=(
            dict(data["result_summary"]) if data.get("result_summary") is not None else None
        ),
        error_detail=str(data["error_detail"]) if data.get("error_detail") is not None else None,
        created_at=str(data["created_at"]),
        updated_at=str(data["updated_at"]),
    )


def _dict_to_event(data: dict[str, Any]) -> IdeaEvent:
    return IdeaEvent(
        event_id=int(data.get("event_id", 0)),
        idea_id=str(data["idea_id"]),
        event_type=str(data["event_type"]),
        actor=str(data.get("actor", "")),
        lease_epoch=int(data.get("lease_epoch", 0)),
        payload=dict(data.get("payload") or {}),
        created_at=str(data.get("created_at", "")),
    )


def _compensation_record(
    *,
    reason: str,
    attempt: int,
    lease_epoch: int,
    at_iso: str,
) -> dict[str, Any]:
    return {
        "action": "release_workspace_lease",
        "reason": reason,
        "attempt": attempt,
        "lease_epoch": lease_epoch,
        "at": at_iso,
    }


@dataclass(slots=True)
class _WorkflowRecord:
    item: IdeaItem
    paused: bool = False
    approved: bool = False
    compensations: list[dict[str, Any]] = field(default_factory=list)
    event_count: int = 0


class InMemoryTemporalTransport:
    """Thread-safe deterministic in-memory engine modeling one IdeaWorkflow per idea_id."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._lock = threading.RLock()
        self._clock = clock or utc_now
        self._workflows: dict[str, _WorkflowRecord] = {}
        self._idempotency_index: dict[str, str] = {}
        self._events: list[IdeaEvent] = []
        self._next_event_id = 1

    def _now(self) -> datetime:
        return self._clock()

    def _append_event(
        self,
        rec: _WorkflowRecord,
        *,
        event_type: str,
        actor: str,
        lease_epoch: int,
        payload: dict[str, Any] | None,
        created_at: str,
    ) -> None:
        event = IdeaEvent(
            event_id=self._next_event_id,
            idea_id=rec.item.idea_id,
            event_type=event_type,
            actor=actor,
            lease_epoch=lease_epoch,
            payload=dict(payload or {}),
            created_at=created_at,
        )
        self._next_event_id += 1
        self._events.append(event)
        rec.event_count += 1

    def _get_record(self, idea_id: str) -> _WorkflowRecord:
        rec = self._workflows.get(idea_id)
        if rec is None:
            raise NotFoundError(f"idea not found: {idea_id}")
        return rec

    def _assert_lease(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
    ) -> _WorkflowRecord:
        rec = self._get_record(idea_id)
        item = rec.item
        if item.status not in ACTIVE_LEASE_STATUSES:
            raise FencingError(f"idea {idea_id} is not actively leased (status={item.status})")
        if (item.lease_owner or "") != worker_id.strip():
            raise FencingError(
                f"worker mismatch for {idea_id}: held by {item.lease_owner!r}, got {worker_id!r}"
            )
        if item.lease_epoch != int(lease_epoch):
            raise FencingError(
                f"stale lease_epoch for {idea_id}: current={item.lease_epoch}, got={lease_epoch}"
            )
        return rec

    def _record_compensation_if_leased(
        self,
        rec: _WorkflowRecord,
        *,
        reason: str,
        at_iso: str,
    ) -> None:
        if rec.item.attempt >= 1 or rec.item.lease_owner is not None:
            rec.compensations.append(
                _compensation_record(
                    reason=reason,
                    attempt=rec.item.attempt,
                    lease_epoch=rec.item.lease_epoch,
                    at_iso=at_iso,
                )
            )

    def _state_dict(self, rec: _WorkflowRecord) -> dict[str, Any]:
        return {
            "idea_id": rec.item.idea_id,
            "status": rec.item.status,
            "paused": rec.paused,
            "approved": rec.approved,
            "compensations": [dict(entry) for entry in rec.compensations],
            "attempt": rec.item.attempt,
            "lease_epoch": rec.item.lease_epoch,
            "lease_owner": rec.item.lease_owner,
            "event_count": rec.event_count,
        }

    def init_backend(self) -> None:
        # In-memory workflow table is ready immediately.
        return None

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
        clean_title = _validate_enqueue_inputs(
            title=title,
            priority=priority,
            target_profile=target_profile,
            max_attempts=max_attempts,
        )
        idem = (idempotency_key or "").strip() or compute_idempotency_key(
            clean_title, spec_markdown, repo_target
        )
        now_dt = self._now()
        now_iso = to_iso(now_dt)

        with self._lock:
            existing_id = self._idempotency_index.get(idem)
            if existing_id is not None:
                rec = self._workflows[existing_id]
                self._append_event(
                    rec,
                    event_type="deduplicated",
                    actor=actor,
                    lease_epoch=rec.item.lease_epoch,
                    payload={"idempotency_key": idem},
                    created_at=now_iso,
                )
                return _clone_item(rec.item), True

            idea_id = generate_idea_id(now_dt)
            while idea_id in self._workflows:
                idea_id = generate_idea_id(now_dt)

            item = IdeaItem(
                idea_id=idea_id,
                idempotency_key=idem,
                title=clean_title,
                spec_markdown=spec_markdown,
                priority=int(priority),
                status=IdeaStatus.PENDING.value,
                target_profile=target_profile,
                repo_target=repo_target.strip(),
                tags=list(tags),
                capabilities_required=list(capabilities_required),
                attempt=0,
                max_attempts=int(max_attempts),
                lease_owner=None,
                lease_epoch=0,
                lease_expires_at=None,
                result_summary=None,
                error_detail=None,
                created_at=now_iso,
                updated_at=now_iso,
            )
            rec = _WorkflowRecord(item=item)
            self._workflows[idea_id] = rec
            self._idempotency_index[idem] = idea_id
            self._append_event(
                rec,
                event_type="enqueued",
                actor=actor,
                lease_epoch=0,
                payload={"priority": int(priority), "target_profile": target_profile},
                created_at=now_iso,
            )
            return _clone_item(item), False

    def get_idea(self, idea_id: str) -> IdeaItem:
        with self._lock:
            return _clone_item(self._get_record(idea_id).item)

    def list_ideas(self, *, status: str | None = None, limit: int = 50) -> list[IdeaItem]:
        _validate_limit(limit)
        with self._lock:
            items = [
                rec.item
                for rec in self._workflows.values()
                if not status or rec.item.status == status
            ]
            items.sort(key=lambda item: (-item.priority, item.created_at))
            return [_clone_item(item) for item in items[: int(limit)]]

    def claim(
        self,
        *,
        worker_id: str,
        ttl_sec: int = 300,
        profiles: Sequence[str] | None = None,
    ) -> LeaseClaim:
        clean_worker = worker_id.strip()
        if not clean_worker:
            raise ValidationError("worker_id must be non-empty")
        if ttl_sec < 1:
            raise ValidationError("ttl_sec must be >= 1")

        profile_filter = (
            {p.strip() for p in profiles if p.strip()} if profiles else None
        )
        now_dt = self._now()
        now_iso = to_iso(now_dt)
        expires_iso = to_iso(now_dt + timedelta(seconds=int(ttl_sec)))

        with self._lock:
            candidates = [
                rec
                for rec in self._workflows.values()
                if rec.item.status == IdeaStatus.PENDING.value
                and not rec.paused
                and (profile_filter is None or rec.item.target_profile in profile_filter)
            ]
            if not candidates:
                return LeaseClaim(claimed=False, idea=None, lease_epoch=0)

            candidates.sort(key=lambda rec: (-rec.item.priority, rec.item.created_at))
            rec = candidates[0]
            rec.item.status = IdeaStatus.LEASED.value
            rec.item.attempt += 1
            rec.item.lease_epoch += 1
            rec.item.lease_owner = clean_worker
            rec.item.lease_expires_at = expires_iso
            rec.item.updated_at = now_iso
            self._append_event(
                rec,
                event_type="claimed",
                actor=clean_worker,
                lease_epoch=rec.item.lease_epoch,
                payload={"attempt": rec.item.attempt, "lease_expires_at": expires_iso},
                created_at=now_iso,
            )
            return LeaseClaim(
                claimed=True,
                idea=_clone_item(rec.item),
                lease_epoch=rec.item.lease_epoch,
            )

    def heartbeat(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        ttl_sec: int = 300,
        status: str | None = None,
    ) -> IdeaItem:
        if ttl_sec < 1:
            raise ValidationError("ttl_sec must be >= 1")
        if status is not None and status not in ACTIVE_LEASE_STATUSES:
            raise ValidationError(
                f"heartbeat status must be an active lease state, got {status!r}"
            )

        now_dt = self._now()
        now_iso = to_iso(now_dt)
        expires_iso = to_iso(now_dt + timedelta(seconds=int(ttl_sec)))

        with self._lock:
            rec = self._assert_lease(
                idea_id=idea_id, worker_id=worker_id, lease_epoch=lease_epoch
            )
            prev_status = rec.item.status
            next_status = status or prev_status
            rec.item.status = next_status
            rec.item.lease_expires_at = expires_iso
            rec.item.updated_at = now_iso
            event_type = "phase_changed" if status and status != prev_status else "heartbeat"
            self._append_event(
                rec,
                event_type=event_type,
                actor=worker_id,
                lease_epoch=lease_epoch,
                payload={"status": next_status, "lease_expires_at": expires_iso},
                created_at=now_iso,
            )
            return _clone_item(rec.item)

    def complete(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        result_summary: dict[str, Any] | None = None,
    ) -> IdeaItem:
        now_iso = to_iso(self._now())
        with self._lock:
            rec = self._assert_lease(
                idea_id=idea_id, worker_id=worker_id, lease_epoch=lease_epoch
            )
            summary = dict(result_summary or {})
            rec.item.status = IdeaStatus.COMPLETED.value
            rec.item.lease_expires_at = None
            rec.item.result_summary = summary
            rec.item.error_detail = None
            rec.item.updated_at = now_iso
            self._append_event(
                rec,
                event_type="completed",
                actor=worker_id,
                lease_epoch=lease_epoch,
                payload={"result_summary": summary},
                created_at=now_iso,
            )
            return _clone_item(rec.item)

    def fail(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        error_detail: str,
        retryable: bool = True,
    ) -> IdeaItem:
        now_iso = to_iso(self._now())
        with self._lock:
            rec = self._assert_lease(
                idea_id=idea_id, worker_id=worker_id, lease_epoch=lease_epoch
            )
            attempt = rec.item.attempt
            if retryable and attempt < rec.item.max_attempts:
                next_status = IdeaStatus.PENDING.value
                event_type = "requeued"
            elif retryable:
                next_status = IdeaStatus.DEAD_LETTER.value
                event_type = "dead_lettered"
            else:
                next_status = IdeaStatus.FAILED.value
                event_type = "failed"

            if next_status in (IdeaStatus.FAILED.value, IdeaStatus.DEAD_LETTER.value):
                self._record_compensation_if_leased(
                    rec,
                    reason=error_detail or next_status,
                    at_iso=now_iso,
                )

            rec.item.status = next_status
            rec.item.lease_owner = None
            rec.item.lease_expires_at = None
            rec.item.error_detail = error_detail
            rec.item.updated_at = now_iso
            self._append_event(
                rec,
                event_type=event_type,
                actor=worker_id,
                lease_epoch=lease_epoch,
                payload={
                    "error_detail": error_detail,
                    "retryable": retryable,
                    "attempt": attempt,
                },
                created_at=now_iso,
            )
            return _clone_item(rec.item)

    def _cancel_locked(
        self,
        rec: _WorkflowRecord,
        *,
        reason: str,
        actor: str,
        now_iso: str,
        signal_name: str | None = None,
    ) -> IdeaItem:
        if rec.item.status in TERMINAL_STATUSES:
            raise ValidationError(
                f"cannot cancel terminal idea {rec.item.idea_id} (status={rec.item.status})"
            )
        self._record_compensation_if_leased(
            rec,
            reason=reason or "cancelled",
            at_iso=now_iso,
        )
        epoch = rec.item.lease_epoch
        rec.item.status = IdeaStatus.CANCELLED.value
        rec.item.lease_owner = None
        rec.item.lease_expires_at = None
        rec.item.error_detail = reason or "cancelled"
        rec.item.updated_at = now_iso
        payload: dict[str, Any] = {"reason": reason}
        if signal_name is not None:
            payload["signal"] = signal_name
        self._append_event(
            rec,
            event_type="cancelled",
            actor=actor,
            lease_epoch=epoch,
            payload=payload,
            created_at=now_iso,
        )
        return _clone_item(rec.item)

    def cancel(self, *, idea_id: str, reason: str = "", actor: str = "operator") -> IdeaItem:
        now_iso = to_iso(self._now())
        with self._lock:
            rec = self._get_record(idea_id)
            return self._cancel_locked(rec, reason=reason, actor=actor, now_iso=now_iso)

    def reap_expired(self, *, actor: str = "reaper") -> dict[str, list[str]]:
        now_dt = self._now()
        now_iso = to_iso(now_dt)
        requeued: list[str] = []
        dead_lettered: list[str] = []

        with self._lock:
            for rec in self._workflows.values():
                if rec.item.status not in REAPABLE_STATUSES:
                    continue
                if rec.item.lease_expires_at is None:
                    continue
                if parse_iso(rec.item.lease_expires_at) > now_dt:
                    continue

                prev_owner = rec.item.lease_owner
                attempt = rec.item.attempt
                epoch = rec.item.lease_epoch
                if attempt < rec.item.max_attempts:
                    next_status = IdeaStatus.PENDING.value
                    event_type = "reaped"
                    requeued.append(rec.item.idea_id)
                else:
                    next_status = IdeaStatus.DEAD_LETTER.value
                    event_type = "dead_lettered"
                    dead_lettered.append(rec.item.idea_id)

                self._record_compensation_if_leased(
                    rec,
                    reason="lease expired",
                    at_iso=now_iso,
                )
                rec.item.status = next_status
                rec.item.lease_owner = None
                rec.item.lease_expires_at = None
                rec.item.error_detail = "lease expired"
                rec.item.updated_at = now_iso
                self._append_event(
                    rec,
                    event_type=event_type,
                    actor=actor,
                    lease_epoch=epoch,
                    payload={"previous_owner": prev_owner, "attempt": attempt},
                    created_at=now_iso,
                )

        return {"requeued": requeued, "dead_lettered": dead_lettered}

    def list_events(self, *, idea_id: str | None = None, limit: int = 100) -> list[IdeaEvent]:
        _validate_limit(limit)
        with self._lock:
            if idea_id:
                selected = [e for e in self._events if e.idea_id == idea_id]
                return [_clone_event(e) for e in selected[: int(limit)]]
            return [_clone_event(e) for e in reversed(self._events[-int(limit) :])]

    def signal_idea(
        self, idea_id: str, signal_name: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if signal_name not in TEMPORAL_SIGNALS:
            raise ValidationError(
                f"unsupported signal: {signal_name!r}; expected one of {TEMPORAL_SIGNALS}"
            )
        sig_payload = dict(payload or {})
        actor = str(sig_payload.get("actor") or "signal")
        now_iso = to_iso(self._now())

        with self._lock:
            rec = self._get_record(idea_id)
            if signal_name == "cancel_idea":
                reason = str(sig_payload.get("reason") or "cancelled via signal")
                self._cancel_locked(
                    rec,
                    reason=reason,
                    actor=actor,
                    now_iso=now_iso,
                    signal_name=signal_name,
                )
            else:
                if signal_name == "approve_ship":
                    rec.approved = True
                elif signal_name == "pause_execution":
                    rec.paused = True
                elif signal_name == "resume_execution":
                    rec.paused = False
                rec.item.updated_at = now_iso
                self._append_event(
                    rec,
                    event_type=f"signal_{signal_name}",
                    actor=actor,
                    lease_epoch=rec.item.lease_epoch,
                    payload={"signal": signal_name, **sig_payload},
                    created_at=now_iso,
                )
            return {
                "ok": True,
                "idea_id": idea_id,
                "signal": signal_name,
                "state": self._state_dict(rec),
            }

    def query_workflow_state(self, idea_id: str) -> dict[str, Any]:
        with self._lock:
            return self._state_dict(self._get_record(idea_id))

    def health(self) -> dict[str, Any]:
        with self._lock:
            pending = sum(
                1 for rec in self._workflows.values() if rec.item.status == IdeaStatus.PENDING.value
            )
            return {
                "ok": True,
                "backend": "temporal-inmemory",
                "reachable": True,
                "workflows": len(self._workflows),
                "pending_ideas": pending,
            }


class TemporalSdkTransport:
    """Lazy-loading Temporal Python SDK transport bridging sync QueueBackend calls via asyncio.run."""

    def __init__(self, config: TemporalConfig) -> None:
        self.config = config

    @staticmethod
    def sdk_installed() -> bool:
        return importlib.util.find_spec("temporalio") is not None

    def _require_sdk(self) -> None:
        if not self.sdk_installed():
            raise NotConfiguredError(
                "Temporal backend requires `pip install 'iwq[temporal]'` and a running Temporal server "
                f"(target={self.config.target_host})."
            )

    @staticmethod
    def _require_sdk_static(target_host: str = "") -> None:
        if importlib.util.find_spec("temporalio") is None:
            suffix = f" (target={target_host})" if target_host else ""
            raise NotConfiguredError(
                f"Temporal backend requires `pip install 'iwq[temporal]'`{suffix}."
            )

    @staticmethod
    def build_idea_workflow_classes(workflow_name: str = "IdeaWorkflow") -> dict[str, Any]:
        """Build Temporal @workflow.defn IdeaWorkflow and @activity.defn stubs lazily."""
        TemporalSdkTransport._require_sdk_static()
        from temporalio import activity, workflow  # type: ignore[import-not-found]

        activity_map: dict[str, Any] = {}
        for act_name in TEMPORAL_ACTIVITIES:
            def _make_activity(name: str) -> Any:
                @activity.defn(name=name)
                async def _activity_stub(payload: dict[str, Any]) -> dict[str, Any]:
                    activity.heartbeat(f"{name}:{payload.get('idea_id', '')}")
                    return {"activity": name, "ok": True, "idea_id": payload.get("idea_id", "")}

                _activity_stub.__name__ = name
                return _activity_stub

            activity_map[act_name] = _make_activity(act_name)

        @workflow.defn(name=workflow_name)
        class IdeaWorkflow:
            def __init__(self) -> None:
                self._item: dict[str, Any] = {}
                self._paused: bool = False
                self._approved: bool = False
                self._cancelled: bool = False
                self._compensations: list[dict[str, Any]] = []
                self._events: list[dict[str, Any]] = []

            def _append_event(self, event_type: str, actor: str, payload: dict[str, Any]) -> None:
                self._events.append(
                    {
                        "event_id": len(self._events) + 1,
                        "idea_id": self._item.get("idea_id", ""),
                        "event_type": event_type,
                        "actor": actor,
                        "lease_epoch": int(self._item.get("lease_epoch", 0)),
                        "payload": dict(payload),
                        "created_at": to_iso(workflow.now()),
                    }
                )

            def _record_compensation(self, reason: str) -> None:
                if int(self._item.get("attempt", 0)) >= 1 or self._item.get("lease_owner"):
                    self._compensations.append(
                        _compensation_record(
                            reason=reason,
                            attempt=int(self._item.get("attempt", 0)),
                            lease_epoch=int(self._item.get("lease_epoch", 0)),
                            at_iso=to_iso(workflow.now()),
                        )
                    )

            @workflow.run
            async def run(self, idea: dict[str, Any]) -> dict[str, Any]:
                self._item = dict(idea)
                self._append_event(
                    "enqueued",
                    "workflow",
                    {
                        "priority": self._item.get("priority", 50),
                        "target_profile": self._item.get("target_profile", "auto"),
                    },
                )
                try:
                    for act_name in TEMPORAL_ACTIVITIES:
                        await workflow.wait_condition(lambda: not self._paused or self._cancelled)
                        if self._cancelled:
                            return self.get_state()
                        if act_name == "ShipApproval":
                            self._item["status"] = IdeaStatus.AWAITING_APPROVAL.value
                            await workflow.wait_condition(
                                lambda: self._approved or self._cancelled
                            )
                            if self._cancelled:
                                return self.get_state()
                        await workflow.execute_activity(
                            act_name,
                            self._item,
                            start_to_close_timeout=timedelta(minutes=5),
                            heartbeat_timeout=timedelta(seconds=60),
                        )
                        self._append_event(
                            "activity_completed",
                            "workflow",
                            {"activity": act_name},
                        )
                    if not self._cancelled:
                        self._item["status"] = IdeaStatus.COMPLETED.value
                        self._item["updated_at"] = to_iso(workflow.now())
                        self._append_event("completed", "workflow", {})
                except Exception as exc:
                    self._record_compensation(str(exc))
                    self._item["status"] = IdeaStatus.FAILED.value
                    self._item["error_detail"] = str(exc)
                    self._item["updated_at"] = to_iso(workflow.now())
                    self._append_event("failed", "workflow", {"error_detail": str(exc)})
                return self.get_state()

            @workflow.signal(name="approve_ship")
            def approve_ship(self, payload: dict[str, Any] | None = None) -> None:
                self._approved = True
                self._append_event("signal_approve_ship", "signal", dict(payload or {}))

            @workflow.signal(name="pause_execution")
            def pause_execution(self, payload: dict[str, Any] | None = None) -> None:
                self._paused = True
                self._append_event("signal_pause_execution", "signal", dict(payload or {}))

            @workflow.signal(name="resume_execution")
            def resume_execution(self, payload: dict[str, Any] | None = None) -> None:
                self._paused = False
                self._append_event("signal_resume_execution", "signal", dict(payload or {}))

            @workflow.signal(name="cancel_idea")
            def cancel_idea(self, payload: dict[str, Any] | None = None) -> None:
                data = dict(payload or {})
                reason = str(data.get("reason") or "cancelled via signal")
                actor = str(data.get("actor") or "signal")
                if self._item.get("status") not in TERMINAL_STATUSES:
                    self._cancelled = True
                    self._record_compensation(reason)
                    self._item["status"] = IdeaStatus.CANCELLED.value
                    self._item["lease_owner"] = None
                    self._item["lease_expires_at"] = None
                    self._item["error_detail"] = reason
                    self._item["updated_at"] = to_iso(workflow.now())
                    self._append_event(
                        "cancelled",
                        actor,
                        {"reason": reason, "signal": "cancel_idea"},
                    )

            @workflow.query(name="get_state")
            def get_state(self) -> dict[str, Any]:
                return {
                    "idea_id": self._item.get("idea_id", ""),
                    "status": self._item.get("status", IdeaStatus.PENDING.value),
                    "paused": self._paused,
                    "approved": self._approved,
                    "compensations": [dict(c) for c in self._compensations],
                    "attempt": int(self._item.get("attempt", 0)),
                    "lease_epoch": int(self._item.get("lease_epoch", 0)),
                    "lease_owner": self._item.get("lease_owner"),
                    "event_count": len(self._events),
                    "item": dict(self._item),
                }

            @workflow.query(name="get_events")
            def get_events(self) -> list[dict[str, Any]]:
                return [dict(event) for event in self._events]

        return {"IdeaWorkflow": IdeaWorkflow, "activities": activity_map}

    @staticmethod
    def create_temporal_worker(
        config: TemporalConfig,
        client: Any,
        activity_handlers: dict[str, Any] | None = None,
    ) -> Any:
        """Create a configured temporalio.worker.Worker using IdeaWorkflow and activities."""
        TemporalSdkTransport._require_sdk_static(config.target_host)
        from temporalio.worker import Worker  # type: ignore[import-not-found]

        classes = TemporalSdkTransport.build_idea_workflow_classes(config.workflow_name)
        activities = dict(classes["activities"])
        if activity_handlers:
            for name, handler in activity_handlers.items():
                activities[name] = handler
        return Worker(
            client,
            task_queue=config.task_queue,
            workflows=[classes["IdeaWorkflow"]],
            activities=list(activities.values()),
        )

    async def _connect(self) -> Any:
        from temporalio.client import Client  # type: ignore[import-not-found]

        return await Client.connect(self.config.target_host, namespace=self.config.namespace)

    def _run(self, coro: Any) -> Any:
        try:
            self._require_sdk()
        except Exception:
            coro.close()
            raise
        return asyncio.run(coro)

    def init_backend(self) -> None:
        async def _init() -> None:
            await self._connect()

        self._run(_init())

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
        del actor
        clean_title = _validate_enqueue_inputs(
            title=title,
            priority=priority,
            target_profile=target_profile,
            max_attempts=max_attempts,
        )
        idem = (idempotency_key or "").strip() or compute_idempotency_key(
            clean_title, spec_markdown, repo_target
        )
        now_dt = utc_now()
        now_iso = to_iso(now_dt)
        idea_id = f"idea-idem-{idem[:16]}" if idempotency_key else generate_idea_id(now_dt)
        item = IdeaItem(
            idea_id=idea_id,
            idempotency_key=idem,
            title=clean_title,
            spec_markdown=spec_markdown,
            priority=int(priority),
            status=IdeaStatus.PENDING.value,
            target_profile=target_profile,
            repo_target=repo_target.strip(),
            tags=list(tags),
            capabilities_required=list(capabilities_required),
            attempt=0,
            max_attempts=int(max_attempts),
            lease_owner=None,
            lease_epoch=0,
            lease_expires_at=None,
            result_summary=None,
            error_detail=None,
            created_at=now_iso,
            updated_at=now_iso,
        )

        async def _start() -> tuple[IdeaItem, bool]:
            from temporalio.exceptions import WorkflowAlreadyStartedError  # type: ignore[import-not-found]

            client = await self._connect()
            try:
                await client.start_workflow(
                    self.config.workflow_name,
                    item.to_dict(),
                    id=item.idea_id,
                    task_queue=self.config.task_queue,
                )
                return item, False
            except WorkflowAlreadyStartedError:
                handle = client.get_workflow_handle(item.idea_id)
                state = await handle.query("get_state")
                return _dict_to_item(state["item"]), True

        return self._run(_start())

    def get_idea(self, idea_id: str) -> IdeaItem:
        async def _get() -> IdeaItem:
            client = await self._connect()
            handle = client.get_workflow_handle(idea_id)
            state = await handle.query("get_state")
            return _dict_to_item(state["item"])

        return self._run(_get())

    def list_ideas(self, *, status: str | None = None, limit: int = 50) -> list[IdeaItem]:
        _validate_limit(limit)

        async def _list() -> list[IdeaItem]:
            client = await self._connect()
            items: list[IdeaItem] = []
            query = f'WorkflowType="{self.config.workflow_name}"'
            async for wf in client.list_workflows(query):
                handle = client.get_workflow_handle(wf.id)
                state = await handle.query("get_state")
                raw = state.get("item")
                if not raw:
                    continue
                item = _dict_to_item(raw)
                if not status or item.status == status:
                    items.append(item)
            items.sort(key=lambda item: (-item.priority, item.created_at))
            return items[: int(limit)]

        return self._run(_list())

    def claim(
        self,
        *,
        worker_id: str,
        ttl_sec: int = 300,
        profiles: Sequence[str] | None = None,
    ) -> LeaseClaim:
        del worker_id, ttl_sec, profiles
        self._require_sdk()
        raise NotConfiguredError(
            "TemporalSdkTransport worker dispatch uses Temporal task queues; "
            "run a Worker created via TemporalSdkTransport.create_temporal_worker()."
        )

    def heartbeat(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        ttl_sec: int = 300,
        status: str | None = None,
    ) -> IdeaItem:
        del idea_id, worker_id, lease_epoch, ttl_sec, status
        self._require_sdk()
        raise NotConfiguredError(
            "TemporalSdkTransport heartbeats are emitted inside Temporal activities."
        )

    def complete(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        result_summary: dict[str, Any] | None = None,
    ) -> IdeaItem:
        del idea_id, worker_id, lease_epoch, result_summary
        self._require_sdk()
        raise NotConfiguredError(
            "TemporalSdkTransport completion is driven by IdeaWorkflow execution."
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
        del idea_id, worker_id, lease_epoch, error_detail, retryable
        self._require_sdk()
        raise NotConfiguredError(
            "TemporalSdkTransport failure handling is driven by Temporal activity retries."
        )

    def cancel(self, *, idea_id: str, reason: str = "", actor: str = "operator") -> IdeaItem:
        async def _cancel() -> IdeaItem:
            client = await self._connect()
            handle = client.get_workflow_handle(idea_id)
            await handle.signal("cancel_idea", {"reason": reason, "actor": actor})
            state = await handle.query("get_state")
            return _dict_to_item(state["item"])

        return self._run(_cancel())

    def reap_expired(self, *, actor: str = "reaper") -> dict[str, list[str]]:
        del actor
        self._require_sdk()
        return {"requeued": [], "dead_lettered": []}

    def list_events(self, *, idea_id: str | None = None, limit: int = 100) -> list[IdeaEvent]:
        _validate_limit(limit)

        async def _events() -> list[IdeaEvent]:
            client = await self._connect()
            events: list[IdeaEvent] = []
            if idea_id:
                handle = client.get_workflow_handle(idea_id)
                raw_events = await handle.query("get_events")
                events.extend(_dict_to_event(e) for e in raw_events)
                return events[: int(limit)]
            query = f'WorkflowType="{self.config.workflow_name}"'
            async for wf in client.list_workflows(query):
                handle = client.get_workflow_handle(wf.id)
                raw_events = await handle.query("get_events")
                events.extend(_dict_to_event(e) for e in raw_events)
            events.sort(key=lambda ev: ev.created_at, reverse=True)
            return events[: int(limit)]

        return self._run(_events())

    def signal_idea(
        self, idea_id: str, signal_name: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if signal_name not in TEMPORAL_SIGNALS:
            raise ValidationError(
                f"unsupported signal: {signal_name!r}; expected one of {TEMPORAL_SIGNALS}"
            )

        async def _signal() -> dict[str, Any]:
            client = await self._connect()
            handle = client.get_workflow_handle(idea_id)
            await handle.signal(signal_name, dict(payload or {}))
            state = await handle.query("get_state")
            return {
                "ok": True,
                "idea_id": idea_id,
                "signal": signal_name,
                "state": state,
            }

        return self._run(_signal())

    def query_workflow_state(self, idea_id: str) -> dict[str, Any]:
        async def _query() -> dict[str, Any]:
            client = await self._connect()
            handle = client.get_workflow_handle(idea_id)
            return dict(await handle.query("get_state"))

        return self._run(_query())

    def health(self) -> dict[str, Any]:
        if not self.sdk_installed():
            return {
                "ok": False,
                "backend": "temporal",
                "reachable": False,
                "target_host": self.config.target_host,
                "namespace": self.config.namespace,
                "task_queue": self.config.task_queue,
            }
        try:
            self.init_backend()
            return {
                "ok": True,
                "backend": "temporal",
                "reachable": True,
                "target_host": self.config.target_host,
                "namespace": self.config.namespace,
                "task_queue": self.config.task_queue,
            }
        except Exception as exc:
            return {
                "ok": False,
                "backend": "temporal",
                "reachable": False,
                "error": str(exc),
                "target_host": self.config.target_host,
                "namespace": self.config.namespace,
                "task_queue": self.config.task_queue,
            }


class TemporalQueueBackend:
    """Phase 2 Temporal adapter implementing QueueBackend via a pluggable TemporalTransport."""

    def __init__(
        self,
        config: TemporalConfig | None = None,
        *,
        transport: TemporalTransport | None = None,
    ) -> None:
        self.config = config or TemporalConfig()
        self._transport = transport

    @staticmethod
    def sdk_installed() -> bool:
        return importlib.util.find_spec("temporalio") is not None

    def _resolve_transport(self) -> TemporalTransport:
        if self._transport is not None:
            return self._transport
        if self.sdk_installed():
            return TemporalSdkTransport(self.config)
        raise NotConfiguredError(
            "Temporal backend requires `pip install 'iwq[temporal]'` and a running Temporal server "
            f"(target={self.config.target_host})."
        )

    def init_backend(self) -> None:
        self._resolve_transport().init_backend()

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
        return self._resolve_transport().enqueue(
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
        return self._resolve_transport().get_idea(idea_id)

    def list_ideas(self, *, status: str | None = None, limit: int = 50) -> list[IdeaItem]:
        return self._resolve_transport().list_ideas(status=status, limit=limit)

    def claim(
        self,
        *,
        worker_id: str,
        ttl_sec: int = 300,
        profiles: Sequence[str] | None = None,
    ) -> LeaseClaim:
        return self._resolve_transport().claim(
            worker_id=worker_id, ttl_sec=ttl_sec, profiles=profiles
        )

    def heartbeat(
        self,
        *,
        idea_id: str,
        worker_id: str,
        lease_epoch: int,
        ttl_sec: int = 300,
        status: str | None = None,
    ) -> IdeaItem:
        return self._resolve_transport().heartbeat(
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
        return self._resolve_transport().complete(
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
        return self._resolve_transport().fail(
            idea_id=idea_id,
            worker_id=worker_id,
            lease_epoch=lease_epoch,
            error_detail=error_detail,
            retryable=retryable,
        )

    def cancel(self, *, idea_id: str, reason: str = "", actor: str = "operator") -> IdeaItem:
        return self._resolve_transport().cancel(idea_id=idea_id, reason=reason, actor=actor)

    def reap_expired(self, *, actor: str = "reaper") -> dict[str, list[str]]:
        return self._resolve_transport().reap_expired(actor=actor)

    def list_events(self, *, idea_id: str | None = None, limit: int = 100) -> list[IdeaEvent]:
        return self._resolve_transport().list_events(idea_id=idea_id, limit=limit)

    def signal_idea(
        self, idea_id: str, signal_name: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return self._resolve_transport().signal_idea(idea_id, signal_name, payload)

    def query_workflow_state(self, idea_id: str) -> dict[str, Any]:
        return self._resolve_transport().query_workflow_state(idea_id)

    def doctor(self) -> dict[str, Any]:
        sdk = self.sdk_installed()
        if self._transport is None and not sdk:
            return {
                "ok": False,
                "backend": "temporal",
                "sdk_installed": False,
                "reachable": False,
                "target_host": self.config.target_host,
                "namespace": self.config.namespace,
                "task_queue": self.config.task_queue,
            }
        transport = self._transport if self._transport is not None else TemporalSdkTransport(self.config)
        info = dict(transport.health())
        base = {
            "ok": bool(info.get("ok", False)),
            "backend": str(info.get("backend", "temporal")),
            "sdk_installed": sdk,
            "reachable": bool(info.get("reachable", False)),
            "target_host": self.config.target_host,
            "namespace": self.config.namespace,
            "task_queue": self.config.task_queue,
        }
        for key, value in info.items():
            if key not in base:
                base[key] = value
        return base
