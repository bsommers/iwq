"""Core data models, enums, exceptions, and canonical helpers for IWQ."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class IdeaStatus(str, Enum):
    PENDING = "pending"
    LEASED = "leased"
    PLANNING = "planning"
    BUILDING = "building"
    VERIFYING = "verifying"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"
    CANCELLED = "cancelled"


ACTIVE_LEASE_STATUSES: frozenset[str] = frozenset({
    IdeaStatus.LEASED.value,
    IdeaStatus.PLANNING.value,
    IdeaStatus.BUILDING.value,
    IdeaStatus.VERIFYING.value,
    IdeaStatus.AWAITING_APPROVAL.value,
})

REAPABLE_STATUSES: frozenset[str] = frozenset({
    IdeaStatus.LEASED.value,
    IdeaStatus.PLANNING.value,
    IdeaStatus.BUILDING.value,
    IdeaStatus.VERIFYING.value,
})

TERMINAL_STATUSES: frozenset[str] = frozenset({
    IdeaStatus.COMPLETED.value,
    IdeaStatus.FAILED.value,
    IdeaStatus.DEAD_LETTER.value,
    IdeaStatus.CANCELLED.value,
})

ALLOWED_PROFILES: frozenset[str] = frozenset({
    "auto",
    "darkos-cvm",
    "bilterm-claude",
    "bilterm-agy",
    "mad-routed",
    "devvm",
    "om1-remote",
})


class IwqError(Exception):
    """Base exception for IWQ operations."""


class NotFoundError(IwqError):
    """Raised when an idea_id does not exist."""


class FencingError(IwqError):
    """Raised when worker_id or lease_epoch does not match the active lease."""


class ValidationError(IwqError):
    """Raised when caller inputs violate contract constraints."""


class NotConfiguredError(IwqError):
    """Raised when an optional backend (e.g., Temporal) is not configured."""


def utc_now() -> datetime:
    """Return current UTC datetime."""
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical ISO-8601 UTC string."""
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp into UTC datetime."""
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_idempotency_key(title: str, spec_markdown: str, repo_target: str = "") -> str:
    """Derive deterministic SHA-256 idempotency key from normalized idea inputs."""
    payload = json.dumps(
        {
            "title": title.strip(),
            "spec_markdown": spec_markdown.strip(),
            "repo_target": repo_target.strip(),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def generate_idea_id(now: datetime | None = None) -> str:
    """Generate a URL-safe, schema-valid idea_id."""
    stamp = (now or utc_now()).strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:8]
    return f"idea-{stamp}-{suffix}"


@dataclass(slots=True)
class IdeaItem:
    """Canonical representation of a queued idea."""

    idea_id: str
    idempotency_key: str
    title: str
    spec_markdown: str
    priority: int
    status: str
    target_profile: str
    repo_target: str
    tags: list[str]
    capabilities_required: list[str]
    attempt: int
    max_attempts: int
    lease_owner: str | None
    lease_epoch: int
    lease_expires_at: str | None
    result_summary: dict[str, Any] | None
    error_detail: str | None
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "idea_id": self.idea_id,
            "idempotency_key": self.idempotency_key,
            "title": self.title,
            "spec_markdown": self.spec_markdown,
            "priority": self.priority,
            "status": self.status,
            "target_profile": self.target_profile,
            "repo_target": self.repo_target,
            "tags": list(self.tags),
            "capabilities_required": list(self.capabilities_required),
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "lease_owner": self.lease_owner,
            "lease_epoch": self.lease_epoch,
            "lease_expires_at": self.lease_expires_at,
            "result_summary": dict(self.result_summary) if self.result_summary is not None else None,
            "error_detail": self.error_detail,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(slots=True)
class LeaseClaim:
    """Result of an atomic claim attempt."""

    claimed: bool
    idea: IdeaItem | None
    lease_epoch: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "claimed": self.claimed,
            "idea": self.idea.to_dict() if self.idea is not None else None,
            "lease_epoch": self.lease_epoch,
        }


@dataclass(slots=True)
class IdeaEvent:
    """Append-only audit log entry."""

    event_id: int
    idea_id: str
    event_type: str
    actor: str
    lease_epoch: int
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "idea_id": self.idea_id,
            "event_type": self.event_type,
            "actor": self.actor,
            "lease_epoch": self.lease_epoch,
            "payload": dict(self.payload),
            "created_at": self.created_at,
        }
