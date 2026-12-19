"""Unit tests for MCP tool dispatch, loopback validation, and backend abstractions."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from iwq.backends import SQLiteQueueBackend, TemporalQueueBackend  # noqa: E402
from iwq.httpd import validate_loopback_bind  # noqa: E402
from iwq.mcp_server import handle_jsonrpc  # noqa: E402
from iwq.models import NotConfiguredError  # noqa: E402
from iwq.store import IdeaStore  # noqa: E402


class McpAndBackendsTest(unittest.TestCase):
    def test_mcp_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = IdeaStore(Path(tmp) / "mcp.db")
            store.init_db()

            init_resp = handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, store)
            assert init_resp is not None
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "iwq-mcp")

            tools_resp = handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, store)
            assert tools_resp is not None
            tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
            self.assertIn("iwq_enqueue", tool_names)
            self.assertIn("iwq_claim", tool_names)
            self.assertIn("iwq_cancel", tool_names)

            enq = handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "iwq_enqueue",
                        "arguments": {"title": "MCP Idea", "spec_markdown": "Run via MCP"},
                    },
                },
                store,
            )
            assert enq is not None
            self.assertFalse(enq["result"]["isError"])
            idea_id = enq["result"]["structuredContent"]["idea"]["idea_id"]

            claim = handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "iwq_claim", "arguments": {"worker_id": "mcp-w1"}},
                },
                store,
            )
            assert claim is not None
            epoch = claim["result"]["structuredContent"]["lease_epoch"]

            comp = handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "iwq_complete",
                        "arguments": {
                            "idea_id": idea_id,
                            "worker_id": "mcp-w1",
                            "lease_epoch": epoch,
                            "result_summary": {"verify_passed": True},
                        },
                    },
                },
                store,
            )
            assert comp is not None
            self.assertEqual(comp["result"]["structuredContent"]["idea"]["status"], "completed")

            events = handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "iwq_events", "arguments": {"idea_id": idea_id}},
                },
                store,
            )
            assert events is not None
            self.assertGreaterEqual(len(events["result"]["structuredContent"]["events"]), 3)

    def test_mcp_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = IdeaStore(Path(tmp) / "mcp_cancel.db")
            store.init_db()

            enq = handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "iwq_enqueue",
                        "arguments": {"title": "Cancel Me", "spec_markdown": "Via MCP"},
                    },
                },
                store,
            )
            assert enq is not None
            idea_id = enq["result"]["structuredContent"]["idea"]["idea_id"]

            cancel_resp = handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "iwq_cancel",
                        "arguments": {"idea_id": idea_id, "reason": "no longer needed"},
                    },
                },
                store,
            )
            assert cancel_resp is not None
            self.assertFalse(cancel_resp["result"]["isError"])
            idea = cancel_resp["result"]["structuredContent"]["idea"]
            self.assertEqual(idea["status"], "cancelled")
            self.assertEqual(idea["error_detail"], "no longer needed")

            ev_resp = handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "iwq_events", "arguments": {"idea_id": idea_id}},
                },
                store,
            )
            assert ev_resp is not None
            events = ev_resp["result"]["structuredContent"]["events"]
            self.assertTrue(any(e["event_type"] == "cancelled" and e["actor"] == "mcp" for e in events))

            repeat_resp = handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "iwq_cancel", "arguments": {"idea_id": idea_id}},
                },
                store,
            )
            assert repeat_resp is not None
            self.assertTrue(repeat_resp["result"]["isError"])

            missing_resp = handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "iwq_cancel", "arguments": {"idea_id": "idea-missing"}},
                },
                store,
            )
            assert missing_resp is not None
            self.assertTrue(missing_resp["result"]["isError"])

    def test_loopback_bind_guard(self) -> None:
        self.assertEqual(validate_loopback_bind("127.0.0.1:8796"), ("127.0.0.1", 8796))
        self.assertEqual(validate_loopback_bind("localhost:0"), ("localhost", 0))
        with self.assertRaises(ValueError):
            validate_loopback_bind("0.0.0.0:8796")

    def test_backends_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sq = SQLiteQueueBackend(Path(tmp) / "backend.db")
            sq.init_backend()
            self.assertTrue(sq.doctor()["ok"])

        tb = TemporalQueueBackend()
        self.assertFalse(tb.doctor()["ok"])
        with self.assertRaises(NotConfiguredError):
            tb.init_backend()


if __name__ == "__main__":
    unittest.main()
