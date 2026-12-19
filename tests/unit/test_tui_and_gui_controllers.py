"""Headless unit tests for TuiController and GuiViewModel."""

from __future__ import annotations

import contextlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from iwq.gui import GuiViewModel  # noqa: E402
from iwq.intake import IntakeClient  # noqa: E402
from iwq.models import ValidationError  # noqa: E402
from iwq.tui import TuiController  # noqa: E402


def _expire_lease(db_path: Path, idea_id: str) -> None:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            "UPDATE ideas SET lease_expires_at = '2000-01-01T00:00:00Z' WHERE idea_id = ?",
            (idea_id,),
        )
        conn.commit()


class TuiControllerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "tui.db"
        self.client = IntakeClient(db_path=self.db_path)
        self.client.init_store()
        self.ctrl = TuiController(self.client)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_empty_state_and_cancel_noop(self) -> None:
        self.assertEqual(self.ctrl.refresh(), [])
        self.assertIsNone(self.ctrl.selected_item())
        self.assertIsNone(self.ctrl.move(1))
        self.assertIsNone(self.ctrl.cancel_selected())
        self.assertEqual(self.ctrl.status_message, "No idea selected")

    def test_crud_filter_navigation_and_validation(self) -> None:
        with self.assertRaises(ValidationError):
            self.ctrl.quick_add(title="   ")

        a = self.ctrl.quick_add(title="Alpha", spec_markdown="Spec A", priority=80, tags=["ui"])
        self.assertIn(a["idea_id"], self.ctrl.status_message)
        dup = self.ctrl.quick_add(title="Alpha", spec_markdown="Spec A", priority=80, tags=["ui"])
        self.assertEqual(dup["idea_id"], a["idea_id"])
        self.assertTrue(self.ctrl.status_message.startswith("Deduplicated:"))

        b = self.ctrl.quick_add(title="Beta", spec_markdown="Spec B", priority=40, tags=["core"])
        self.assertEqual(len(self.ctrl.items), 2)
        self.assertEqual(self.ctrl.selected_item()["idea_id"], a["idea_id"])
        self.assertGreaterEqual(len(self.ctrl.selected_events), 1)

        # Navigation with bounds clamping.
        moved = self.ctrl.move(1)
        assert moved is not None
        self.assertEqual(moved["idea_id"], b["idea_id"])
        self.assertEqual(self.ctrl.move(10)["idea_id"], b["idea_id"])
        self.assertEqual(self.ctrl.move(-10)["idea_id"], a["idea_id"])

        # Search filtering matches title, tags, and idea_id.
        self.assertEqual([i["idea_id"] for i in self.ctrl.set_search("core")], [b["idea_id"]])
        self.assertEqual([i["idea_id"] for i in self.ctrl.set_search(a["idea_id"])], [a["idea_id"]])
        self.assertEqual(len(self.ctrl.set_search("")), 2)

        # Status filtering and invalid preset fallback to "all".
        self.assertEqual(len(self.ctrl.set_status_filter("completed")), 0)
        self.assertEqual(len(self.ctrl.set_status_filter("not-a-preset")), 2)
        self.assertEqual(self.ctrl.status_filter, "all")

        # Cancel selected item.
        self.ctrl.set_status_filter("pending")
        cancelled = self.ctrl.cancel_selected(reason="obsolete")
        assert cancelled is not None
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(len(self.ctrl.items), 1)
        self.assertEqual(self.ctrl.items[0]["idea_id"], b["idea_id"])

    def test_reap_expired(self) -> None:
        item = self.ctrl.quick_add(title="Expiring", spec_markdown="Lease expires")
        assert self.client.store is not None
        claim = self.client.store.claim(worker_id="tui-w1", ttl_sec=60)
        self.assertTrue(claim.claimed)
        _expire_lease(self.db_path, item["idea_id"])

        res = self.ctrl.reap_expired()
        self.assertEqual(res["requeued"], [item["idea_id"]])
        self.assertIn("requeued=1", self.ctrl.status_message)


class GuiViewModelTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "gui.db"
        self.client = IntakeClient(db_path=self.db_path)
        self.client.init_store()
        self.vm = GuiViewModel(self.client)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_validation_errors(self) -> None:
        empty = self.vm.submit_idea(title="   ")
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["error"], "Title is required")

        bad_profile = self.vm.submit_idea(title="Valid", target_profile="invalid")
        self.assertFalse(bad_profile["ok"])
        self.assertIn("Invalid profile", bad_profile["error"])

        bad_prio_type = self.vm.submit_idea(title="Valid", priority="high")  # type: ignore[arg-type]
        self.assertFalse(bad_prio_type["ok"])

        low_prio = self.vm.submit_idea(title="Valid", priority=-1)
        self.assertFalse(low_prio["ok"])
        high_prio = self.vm.submit_idea(title="Valid", priority=101)
        self.assertFalse(high_prio["ok"])

        too_long = self.vm.submit_idea(title="x" * 161)
        self.assertFalse(too_long["ok"])
        self.assertTrue(self.vm.last_status.startswith("Error:"))

    def test_crud_filter_inspect_and_reap(self) -> None:
        res1 = self.vm.submit_idea(
            title="GUI Alpha",
            spec_markdown="Alpha spec",
            priority=75,
            target_profile="devvm",
            repo_target="acme/gui",
            tags_csv="desktop, tk , ",
            caps_csv="display, python",
        )
        self.assertTrue(res1["ok"])
        self.assertFalse(res1["deduplicated"])
        id1 = res1["idea"]["idea_id"]
        self.assertEqual(res1["idea"]["tags"], ["desktop", "tk"])
        self.assertEqual(res1["idea"]["capabilities_required"], ["display", "python"])

        dup = self.vm.submit_idea(title="GUI Alpha", spec_markdown="Alpha spec", repo_target="acme/gui")
        self.assertTrue(dup["ok"])
        self.assertTrue(dup["deduplicated"])
        self.assertTrue(self.vm.last_status.startswith("Deduplicated"))

        res2 = self.vm.submit_idea(title="GUI Beta", spec_markdown="Beta spec", tags_csv="web")
        self.assertTrue(res2["ok"])
        id2 = res2["idea"]["idea_id"]

        self.assertEqual(len(self.vm.refresh(status_filter="all")), 2)
        self.assertEqual([i["idea_id"] for i in self.vm.refresh(search="desktop")], [id1])
        self.assertEqual([i["idea_id"] for i in self.vm.refresh(search=id2)], [id2])

        detail = self.vm.inspect(id1)
        self.assertEqual(detail["idea"]["idea_id"], id1)
        self.assertGreaterEqual(len(detail["events"]), 2)
        self.assertIsNotNone(self.vm.selected_idea)
        self.assertEqual(self.vm.selected_idea["idea_id"], id1)

        cancelled = self.vm.cancel(id1, reason="superseded")
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual([i["idea_id"] for i in self.vm.refresh(status_filter="pending")], [id2])
        self.assertEqual([i["idea_id"] for i in self.vm.refresh(status_filter="cancelled")], [id1])

        assert self.client.store is not None
        claim = self.client.store.claim(worker_id="gui-w1", ttl_sec=60)
        self.assertTrue(claim.claimed)
        _expire_lease(self.db_path, id2)

        reap_res = self.vm.reap_expired()
        self.assertEqual(reap_res["requeued"], [id2])
        self.assertIn("requeued=1", self.vm.last_status)


if __name__ == "__main__":
    unittest.main()
