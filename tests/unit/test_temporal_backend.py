"""Unit tests for TemporalQueueBackend, InMemoryTemporalTransport, and lazy SDK transport."""

from __future__ import annotations

import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from iwq.backends import (  # noqa: E402
    InMemoryTemporalTransport,
    TemporalConfig,
    TemporalQueueBackend,
    TemporalSdkTransport,
    TemporalTransport,
)
from iwq.backends.temporal_backend import TEMPORAL_ACTIVITIES, TEMPORAL_SIGNALS  # noqa: E402
from iwq.models import (  # noqa: E402
    FencingError,
    IdeaEvent,
    IdeaStatus,
    NotConfiguredError,
    NotFoundError,
    ValidationError,
)


class _ManualClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


class TemporalBackendTest(unittest.TestCase):
    def test_unconfigured_backend_raises_and_reports_doctor(self) -> None:
        cfg = TemporalConfig(target_host="127.0.0.1:7233", namespace="dev", task_queue="q-test")
        backend = TemporalQueueBackend(cfg)
        with mock.patch.object(TemporalQueueBackend, "sdk_installed", return_value=False):
            diag = backend.doctor()
            self.assertFalse(diag["ok"])
            self.assertEqual(diag["backend"], "temporal")
            self.assertFalse(diag["sdk_installed"])
            self.assertFalse(diag["reachable"])
            self.assertEqual(diag["target_host"], "127.0.0.1:7233")
            self.assertEqual(diag["namespace"], "dev")
            self.assertEqual(diag["task_queue"], "q-test")

            with self.assertRaises(NotConfiguredError):
                backend.init_backend()
            with self.assertRaises(NotConfiguredError):
                backend.enqueue(title="x", spec_markdown="y")
            with self.assertRaises(NotConfiguredError):
                backend.get_idea("idea-1")
            with self.assertRaises(NotConfiguredError):
                backend.list_ideas()
            with self.assertRaises(NotConfiguredError):
                backend.claim(worker_id="w1")
            with self.assertRaises(NotConfiguredError):
                backend.heartbeat(idea_id="idea-1", worker_id="w1", lease_epoch=1)
            with self.assertRaises(NotConfiguredError):
                backend.complete(idea_id="idea-1", worker_id="w1", lease_epoch=1)
            with self.assertRaises(NotConfiguredError):
                backend.fail(idea_id="idea-1", worker_id="w1", lease_epoch=1, error_detail="e")
            with self.assertRaises(NotConfiguredError):
                backend.cancel(idea_id="idea-1")
            with self.assertRaises(NotConfiguredError):
                backend.reap_expired()
            with self.assertRaises(NotConfiguredError):
                backend.list_events()
            with self.assertRaises(NotConfiguredError):
                backend.signal_idea("idea-1", "approve_ship")
            with self.assertRaises(NotConfiguredError):
                backend.query_workflow_state("idea-1")

    def test_sdk_transport_lazy_import_guards(self) -> None:
        cfg = TemporalConfig()
        transport = TemporalSdkTransport(cfg)
        with mock.patch("importlib.util.find_spec", return_value=None):
            self.assertFalse(TemporalSdkTransport.sdk_installed())
            with self.assertRaises(NotConfiguredError):
                TemporalSdkTransport.build_idea_workflow_classes()
            with self.assertRaises(NotConfiguredError):
                TemporalSdkTransport.create_temporal_worker(cfg, client=object())
            with self.assertRaises(NotConfiguredError):
                transport.init_backend()
            with self.assertRaises(NotConfiguredError):
                transport.enqueue(title="t", spec_markdown="s")
            health = transport.health()
            self.assertFalse(health["ok"])
            self.assertFalse(health["reachable"])
            self.assertEqual(health["backend"], "temporal")

        self.assertEqual(len(TEMPORAL_ACTIVITIES), 6)
        self.assertEqual(
            set(TEMPORAL_SIGNALS),
            {"approve_ship", "pause_execution", "resume_execution", "cancel_idea"},
        )
        self.assertTrue(hasattr(TemporalTransport, "signal_idea"))
        self.assertTrue(hasattr(TemporalTransport, "query_workflow_state"))

    def test_lifecycle_dedup_priority_and_validation(self) -> None:
        clock = _ManualClock()
        transport = InMemoryTemporalTransport(clock=clock)
        backend = TemporalQueueBackend(transport=transport)
        backend.init_backend()

        diag = backend.doctor()
        self.assertTrue(diag["ok"])
        self.assertTrue(diag["reachable"])
        self.assertEqual(diag["backend"], "temporal-inmemory")
        self.assertEqual(diag["workflows"], 0)

        with self.assertRaises(ValidationError):
            backend.enqueue(title="   ", spec_markdown="s")
        with self.assertRaises(ValidationError):
            backend.enqueue(title="t", spec_markdown="s", priority=101)
        with self.assertRaises(ValidationError):
            backend.enqueue(title="t", spec_markdown="s", target_profile="invalid")
        with self.assertRaises(ValidationError):
            backend.enqueue(title="t", spec_markdown="s", max_attempts=0)
        with self.assertRaises(ValidationError):
            backend.claim(worker_id="   ")
        with self.assertRaises(ValidationError):
            backend.claim(worker_id="w1", ttl_sec=0)
        with self.assertRaises(ValidationError):
            backend.list_ideas(limit=0)
        with self.assertRaises(ValidationError):
            backend.list_events(limit=0)

        low, dup1 = backend.enqueue(title="Low", spec_markdown="l", priority=10, target_profile="auto")
        self.assertFalse(dup1)
        clock.advance(1)
        high_early, dup2 = backend.enqueue(
            title="High Early", spec_markdown="h1", priority=90, target_profile="devvm"
        )
        self.assertFalse(dup2)
        clock.advance(1)
        high_late, dup3 = backend.enqueue(
            title="High Late", spec_markdown="h2", priority=90, target_profile="auto"
        )
        self.assertFalse(dup3)

        dup_item, is_dup = backend.enqueue(title="High Early", spec_markdown="h1")
        self.assertTrue(is_dup)
        self.assertEqual(dup_item.idea_id, high_early.idea_id)

        listed = backend.list_ideas(status=IdeaStatus.PENDING.value, limit=10)
        self.assertEqual([i.idea_id for i in listed], [high_early.idea_id, high_late.idea_id, low.idea_id])

        claim_devvm = backend.claim(worker_id="w-dev", ttl_sec=60, profiles=["devvm"])
        self.assertTrue(claim_devvm.claimed)
        assert claim_devvm.idea is not None
        self.assertEqual(claim_devvm.idea.idea_id, high_early.idea_id)
        self.assertEqual(claim_devvm.lease_epoch, 1)

        with self.assertRaises(ValidationError):
            backend.heartbeat(
                idea_id=high_early.idea_id,
                worker_id="w-dev",
                lease_epoch=1,
                ttl_sec=60,
                status=IdeaStatus.COMPLETED.value,
            )

        hb = backend.heartbeat(
            idea_id=high_early.idea_id,
            worker_id="w-dev",
            lease_epoch=1,
            ttl_sec=120,
            status=IdeaStatus.BUILDING.value,
        )
        self.assertEqual(hb.status, IdeaStatus.BUILDING.value)

        with self.assertRaises(FencingError):
            backend.heartbeat(idea_id=high_early.idea_id, worker_id="other", lease_epoch=1)
        with self.assertRaises(FencingError):
            backend.complete(idea_id=high_early.idea_id, worker_id="w-dev", lease_epoch=99)

        done = backend.complete(
            idea_id=high_early.idea_id,
            worker_id="w-dev",
            lease_epoch=1,
            result_summary={"tests": "passed"},
        )
        self.assertEqual(done.status, IdeaStatus.COMPLETED.value)
        self.assertEqual(done.result_summary, {"tests": "passed"})
        self.assertEqual(backend.get_idea(high_early.idea_id).status, IdeaStatus.COMPLETED.value)

        with self.assertRaises(FencingError):
            backend.heartbeat(idea_id=high_early.idea_id, worker_id="w-dev", lease_epoch=1)

        events = backend.list_events(idea_id=high_early.idea_id)
        self.assertTrue(all(isinstance(e, IdeaEvent) for e in events))
        event_types = [e.event_type for e in events]
        self.assertEqual(event_types, ["enqueued", "deduplicated", "claimed", "phase_changed", "completed"])

        # Empty claim after remaining two are cancelled or claimed.
        c2 = backend.claim(worker_id="w2")
        self.assertTrue(c2.claimed)
        assert c2.idea is not None
        self.assertEqual(c2.idea.idea_id, high_late.idea_id)

    def test_fail_retry_dead_letter_non_retryable_and_compensations(self) -> None:
        clock = _ManualClock()
        backend = TemporalQueueBackend(transport=InMemoryTemporalTransport(clock=clock))

        item_retry, _ = backend.enqueue(title="Retry", spec_markdown="r", max_attempts=2)
        c1 = backend.claim(worker_id="w1")
        assert c1.idea is not None
        f1 = backend.fail(
            idea_id=item_retry.idea_id,
            worker_id="w1",
            lease_epoch=c1.lease_epoch,
            error_detail="transient",
            retryable=True,
        )
        self.assertEqual(f1.status, IdeaStatus.PENDING.value)
        self.assertEqual(backend.query_workflow_state(item_retry.idea_id)["compensations"], [])

        c2 = backend.claim(worker_id="w2")
        assert c2.idea is not None
        self.assertEqual(c2.lease_epoch, 2)
        with self.assertRaises(FencingError):
            backend.fail(
                idea_id=item_retry.idea_id,
                worker_id="w1",
                lease_epoch=1,
                error_detail="stale",
            )
        f2 = backend.fail(
            idea_id=item_retry.idea_id,
            worker_id="w2",
            lease_epoch=c2.lease_epoch,
            error_detail="exhausted",
            retryable=True,
        )
        self.assertEqual(f2.status, IdeaStatus.DEAD_LETTER.value)
        comps = backend.query_workflow_state(item_retry.idea_id)["compensations"]
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0]["action"], "release_workspace_lease")
        self.assertEqual(comps[0]["reason"], "exhausted")
        self.assertEqual(comps[0]["lease_epoch"], 2)

        item_fatal, _ = backend.enqueue(title="Fatal", spec_markdown="f", max_attempts=3)
        cf = backend.claim(worker_id="w3")
        assert cf.idea is not None
        ff = backend.fail(
            idea_id=item_fatal.idea_id,
            worker_id="w3",
            lease_epoch=cf.lease_epoch,
            error_detail="syntax error",
            retryable=False,
        )
        self.assertEqual(ff.status, IdeaStatus.FAILED.value)
        fatal_comps = backend.query_workflow_state(item_fatal.idea_id)["compensations"]
        self.assertEqual(len(fatal_comps), 1)
        self.assertEqual(fatal_comps[0]["reason"], "syntax error")

    def test_reap_expired_requeue_and_dead_letter(self) -> None:
        clock = _ManualClock()
        backend = TemporalQueueBackend(transport=InMemoryTemporalTransport(clock=clock))

        item_a, _ = backend.enqueue(title="Requeue", spec_markdown="a", max_attempts=2, priority=80)
        item_b, _ = backend.enqueue(title="DeadLetter", spec_markdown="b", max_attempts=1, priority=70)
        ca = backend.claim(worker_id="w1", ttl_sec=10)
        cb = backend.claim(worker_id="w2", ttl_sec=10)
        assert ca.idea is not None and cb.idea is not None

        clock.advance(5)
        self.assertEqual(backend.reap_expired(), {"requeued": [], "dead_lettered": []})

        clock.advance(10)
        reaped = backend.reap_expired()
        self.assertEqual(reaped["requeued"], [item_a.idea_id])
        self.assertEqual(reaped["dead_lettered"], [item_b.idea_id])

        self.assertEqual(backend.get_idea(item_a.idea_id).status, IdeaStatus.PENDING.value)
        self.assertEqual(backend.get_idea(item_b.idea_id).status, IdeaStatus.DEAD_LETTER.value)
        self.assertEqual(len(backend.query_workflow_state(item_a.idea_id)["compensations"]), 1)
        self.assertEqual(len(backend.query_workflow_state(item_b.idea_id)["compensations"]), 1)

    def test_signals_and_query_workflow_state(self) -> None:
        clock = _ManualClock()
        backend = TemporalQueueBackend(transport=InMemoryTemporalTransport(clock=clock))
        item, _ = backend.enqueue(title="Signal Me", spec_markdown="s")

        with self.assertRaises(ValidationError):
            backend.signal_idea(item.idea_id, "unknown_signal")
        with self.assertRaises(NotFoundError):
            backend.signal_idea("idea-missing", "approve_ship")
        with self.assertRaises(NotFoundError):
            backend.query_workflow_state("idea-missing")

        p = backend.signal_idea(item.idea_id, "pause_execution", {"actor": "op"})
        self.assertTrue(p["state"]["paused"])
        self.assertFalse(backend.claim(worker_id="w1").claimed)

        r = backend.signal_idea(item.idea_id, "resume_execution", {"actor": "op"})
        self.assertFalse(r["state"]["paused"])

        a = backend.signal_idea(item.idea_id, "approve_ship", {"actor": "reviewer"})
        self.assertTrue(a["state"]["approved"])

        claim = backend.claim(worker_id="w1")
        self.assertTrue(claim.claimed)
        c = backend.signal_idea(item.idea_id, "cancel_idea", {"reason": "superseded", "actor": "op"})
        self.assertEqual(c["state"]["status"], IdeaStatus.CANCELLED.value)
        self.assertEqual(len(c["state"]["compensations"]), 1)
        self.assertEqual(c["state"]["compensations"][0]["reason"], "superseded")

        state = backend.query_workflow_state(item.idea_id)
        self.assertEqual(state["status"], IdeaStatus.CANCELLED.value)
        self.assertTrue(state["approved"])
        self.assertFalse(state["paused"])
        self.assertEqual(state["attempt"], 1)
        self.assertEqual(state["lease_epoch"], 1)
        self.assertIsNone(state["lease_owner"])
        self.assertEqual(state["event_count"], 6)

        with self.assertRaises(ValidationError):
            backend.cancel(idea_id=item.idea_id)

    def test_concurrent_claims_mutually_exclusive(self) -> None:
        backend = TemporalQueueBackend(transport=InMemoryTemporalTransport())
        total_ideas = 20
        for i in range(total_ideas):
            backend.enqueue(title=f"Idea {i}", spec_markdown=f"spec {i}")

        barrier = threading.Barrier(8)
        claimed_ids: list[str] = []
        lock = threading.Lock()

        def worker(idx: int) -> None:
            barrier.wait()
            while True:
                res = backend.claim(worker_id=f"w-{idx}")
                if not res.claimed:
                    break
                assert res.idea is not None
                with lock:
                    claimed_ids.append(res.idea.idea_id)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(claimed_ids), total_ideas)
        self.assertEqual(len(set(claimed_ids)), total_ideas)


if __name__ == "__main__":
    unittest.main()
