"""Lazy-imported Temporal SDK workflow and activity definitions (stdlib-safe when unused)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from temporalio import activity, workflow  # type: ignore[import-not-found]

TEMPORAL_ACTIVITIES: tuple[str, ...] = (
    "EnrichIdea",
    "SpecGate",
    "ProvisionWorkspace",
    "DispatchWorker",
    "VerifyGate",
    "ShipApproval",
)
TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "failed", "dead_letter", "cancelled"})


def _to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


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
        "attempt": int(attempt),
        "lease_epoch": int(lease_epoch),
        "at": at_iso,
    }


@activity.defn(name="EnrichIdea")
async def enrich_idea(payload: dict[str, Any]) -> dict[str, Any]:
    activity.heartbeat(f"EnrichIdea:{payload.get('idea_id', '')}")
    return {"activity": "EnrichIdea", "ok": True, "idea_id": payload.get("idea_id", "")}


@activity.defn(name="SpecGate")
async def spec_gate(payload: dict[str, Any]) -> dict[str, Any]:
    activity.heartbeat(f"SpecGate:{payload.get('idea_id', '')}")
    return {"activity": "SpecGate", "ok": True, "idea_id": payload.get("idea_id", "")}


@activity.defn(name="ProvisionWorkspace")
async def provision_workspace(payload: dict[str, Any]) -> dict[str, Any]:
    activity.heartbeat(f"ProvisionWorkspace:{payload.get('idea_id', '')}")
    return {"activity": "ProvisionWorkspace", "ok": True, "idea_id": payload.get("idea_id", "")}


@activity.defn(name="DispatchWorker")
async def dispatch_worker(payload: dict[str, Any]) -> dict[str, Any]:
    activity.heartbeat(f"DispatchWorker:{payload.get('idea_id', '')}")
    return {"activity": "DispatchWorker", "ok": True, "idea_id": payload.get("idea_id", "")}


@activity.defn(name="VerifyGate")
async def verify_gate(payload: dict[str, Any]) -> dict[str, Any]:
    activity.heartbeat(f"VerifyGate:{payload.get('idea_id', '')}")
    return {"activity": "VerifyGate", "ok": True, "idea_id": payload.get("idea_id", "")}


@activity.defn(name="ShipApproval")
async def ship_approval(payload: dict[str, Any]) -> dict[str, Any]:
    activity.heartbeat(f"ShipApproval:{payload.get('idea_id', '')}")
    return {"activity": "ShipApproval", "ok": True, "idea_id": payload.get("idea_id", "")}


DEFAULT_ACTIVITIES: dict[str, Any] = {
    "EnrichIdea": enrich_idea,
    "SpecGate": spec_gate,
    "ProvisionWorkspace": provision_workspace,
    "DispatchWorker": dispatch_worker,
    "VerifyGate": verify_gate,
    "ShipApproval": ship_approval,
}


@workflow.defn(name="IdeaWorkflow")
class IdeaWorkflow:
    """Durable Temporal workflow modeling one IWQ idea lifecycle."""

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
                "created_at": _to_iso(workflow.now()),
            }
        )

    def _record_compensation(self, reason: str) -> None:
        if int(self._item.get("attempt", 0)) >= 1 or self._item.get("lease_owner"):
            self._compensations.append(
                _compensation_record(
                    reason=reason,
                    attempt=int(self._item.get("attempt", 0)),
                    lease_epoch=int(self._item.get("lease_epoch", 0)),
                    at_iso=_to_iso(workflow.now()),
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
                    self._item["status"] = "awaiting_approval"
                    await workflow.wait_condition(lambda: self._approved or self._cancelled)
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
                self._item["status"] = "completed"
                self._item["updated_at"] = _to_iso(workflow.now())
                self._append_event("completed", "workflow", {})
        except Exception as exc:
            self._record_compensation(str(exc))
            self._item["status"] = "failed"
            self._item["error_detail"] = str(exc)
            self._item["updated_at"] = _to_iso(workflow.now())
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
            self._item["status"] = "cancelled"
            self._item["lease_owner"] = None
            self._item["lease_expires_at"] = None
            self._item["error_detail"] = reason
            self._item["updated_at"] = _to_iso(workflow.now())
            self._append_event(
                "cancelled",
                actor,
                {"reason": reason, "signal": "cancel_idea"},
            )

    @workflow.query(name="get_state")
    def get_state(self) -> dict[str, Any]:
        return {
            "idea_id": self._item.get("idea_id", ""),
            "status": self._item.get("status", "pending"),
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
