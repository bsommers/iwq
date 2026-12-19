"""Unit tests for IdeaStore SQLite WAL atomicity, fencing epochs, retries, and reaping."""

import gc
import sys
import tempfile
import threading
import unittest
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from iwq.models import FencingError, ValidationError  # noqa: E402
from iwq.store import IdeaStore  # noqa: E402


class StoreFencingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = IdeaStore(Path(self.tmp.name) / "test.db")
        self.store.init_db()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_idempotent_enqueue_and_priority_order(self) -> None:
        low, dedup1 = self.store.enqueue(title="Low", spec_markdown="low spec", priority=10)
        high, dedup2 = self.store.enqueue(title="High", spec_markdown="high spec", priority=90)
        dup, dedup3 = self.store.enqueue(title="High", spec_markdown="high spec", priority=90)

        self.assertFalse(dedup1)
        self.assertFalse(dedup2)
        self.assertTrue(dedup3)
        self.assertEqual(dup.idea_id, high.idea_id)

        first = self.store.claim(worker_id="w1")
        second = self.store.claim(worker_id="w1")
        third = self.store.claim(worker_id="w1")

        self.assertTrue(first.claimed)
        assert first.idea is not None
        self.assertEqual(first.idea.idea_id, high.idea_id)
        self.assertTrue(second.claimed)
        assert second.idea is not None
        self.assertEqual(second.idea.idea_id, low.idea_id)
        self.assertFalse(third.claimed)

    def test_fencing_epoch_and_worker_mismatch(self) -> None:
        item, _ = self.store.enqueue(title="Fence Test", spec_markdown="spec")
        claim = self.store.claim(worker_id="w1", ttl_sec=60)
        self.assertEqual(claim.lease_epoch, 1)

        with self.assertRaises(FencingError):
            self.store.heartbeat(idea_id=item.idea_id, worker_id="w2", lease_epoch=1)

        with self.assertRaises(FencingError):
            self.store.complete(idea_id=item.idea_id, worker_id="w1", lease_epoch=999)

        with self.assertRaises(FencingError):
            self.store.fail(
                idea_id=item.idea_id, worker_id="w1", lease_epoch=0, error_detail="stale"
            )

    def test_fail_requeue_and_dead_letter_exhaustion(self) -> None:
        item, _ = self.store.enqueue(title="Retry Test", spec_markdown="spec", max_attempts=2)

        c1 = self.store.claim(worker_id="w1")
        self.assertEqual(c1.lease_epoch, 1)
        r1 = self.store.fail(
            idea_id=item.idea_id, worker_id="w1", lease_epoch=1, error_detail="err1", retryable=True
        )
        self.assertEqual(r1.status, "pending")
        self.assertEqual(r1.attempt, 1)

        c2 = self.store.claim(worker_id="w2")
        self.assertEqual(c2.lease_epoch, 2)
        r2 = self.store.fail(
            idea_id=item.idea_id, worker_id="w2", lease_epoch=2, error_detail="err2", retryable=True
        )
        self.assertEqual(r2.status, "dead_letter")
        self.assertEqual(r2.attempt, 2)

        with self.assertRaises(FencingError):
            self.store.complete(idea_id=item.idea_id, worker_id="w2", lease_epoch=2)

    def test_reap_expired_and_cancel(self) -> None:
        item, _ = self.store.enqueue(title="Expire Test", spec_markdown="spec", max_attempts=2)
        c1 = self.store.claim(worker_id="w1", ttl_sec=60)
        # Force lease_expires_at into the past
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE ideas SET lease_expires_at = '2020-01-01T00:00:00Z' WHERE idea_id = ?",
                (item.idea_id,),
            )

        reaped = self.store.reap_expired()
        self.assertEqual(reaped["requeued"], [item.idea_id])
        self.assertEqual(self.store.get_idea(item.idea_id).status, "pending")

        # Stale epoch 1 must still fail after reap + reclaim
        c2 = self.store.claim(worker_id="w2", ttl_sec=60)
        self.assertEqual(c2.lease_epoch, 2)
        with self.assertRaises(FencingError):
            self.store.complete(idea_id=item.idea_id, worker_id="w1", lease_epoch=c1.lease_epoch)

        cancelled = self.store.cancel(idea_id=item.idea_id, reason="operator abort")
        self.assertEqual(cancelled.status, "cancelled")
        with self.assertRaises(ValidationError):
            self.store.cancel(idea_id=item.idea_id)

    def test_concurrent_claims_mutually_exclusive(self) -> None:
        for i in range(6):
            self.store.enqueue(title=f"Job {i}", spec_markdown=f"spec {i}", priority=50 + i)

        claimed_ids: list[str] = []
        lock = threading.Lock()

        def worker(wid: str) -> None:
            while True:
                c = self.store.claim(worker_id=wid, ttl_sec=60)
                if not c.claimed:
                    return
                assert c.idea is not None
                with lock:
                    claimed_ids.append(c.idea.idea_id)

        threads = [threading.Thread(target=worker, args=(f"w-{k}",)) for k in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(claimed_ids), 6)
        self.assertEqual(len(set(claimed_ids)), 6)

    def test_lifecycle_emits_zero_resource_warnings(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            with tempfile.TemporaryDirectory() as tmp:
                store = IdeaStore(Path(tmp) / "rw.db")
                store.init_db()

                item1, _ = store.enqueue(title="Complete Me", spec_markdown="spec 1")
                c1 = store.claim(worker_id="w1", ttl_sec=60)
                self.assertTrue(c1.claimed)
                store.heartbeat(idea_id=item1.idea_id, worker_id="w1", lease_epoch=c1.lease_epoch, ttl_sec=60)
                store.complete(idea_id=item1.idea_id, worker_id="w1", lease_epoch=c1.lease_epoch, result_summary={"ok": True})

                item2, _ = store.enqueue(title="Fail Me", spec_markdown="spec 2", max_attempts=3)
                c2 = store.claim(worker_id="w2", ttl_sec=60)
                self.assertTrue(c2.claimed)
                store.fail(idea_id=item2.idea_id, worker_id="w2", lease_epoch=c2.lease_epoch, error_detail="boom")
                c2_reclaim = store.claim(worker_id="w2", ttl_sec=60)
                self.assertTrue(c2_reclaim.claimed)
                with store._connect() as conn:
                    conn.execute(
                        "UPDATE ideas SET lease_expires_at = '2020-01-01T00:00:00Z' WHERE idea_id = ?",
                        (item2.idea_id,),
                    )
                store.reap_expired()
                store.cancel(idea_id=item2.idea_id, reason="done")

                store.list_events(idea_id=item1.idea_id)
                store.doctor()
                gc.collect()

        resource_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
        self.assertEqual(resource_warnings, [])


if __name__ == "__main__":
    unittest.main()
