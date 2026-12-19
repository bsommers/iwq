"""Integration tests against a live ephemeral iwq-httpd server."""

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from iwq.httpd import create_server  # noqa: E402


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _req(url: str, method: str = "GET", payload: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if payload is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with _OPENER.open(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        with err:
            return err.code, json.loads(err.read().decode("utf-8"))


class HttpLifecycleIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.srv = create_server(bind="127.0.0.1:0", db_path=Path(self.tmp.name) / "http.db")
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def test_full_rest_and_mcp_lifecycle(self) -> None:
        st, health = _req(f"{self.base}/health")
        self.assertEqual(st, 200)
        self.assertTrue(health["ok"])

        st, created = _req(
            f"{self.base}/v1/ideas",
            method="POST",
            payload={"title": "HTTP Idea", "spec_markdown": "Build HTTP test", "priority": 88},
        )
        self.assertEqual(st, 201)
        idea_id = created["idea"]["idea_id"]

        st, claim = _req(f"{self.base}/v1/ideas/claim", method="POST", payload={"worker_id": "http-w1"})
        self.assertEqual(st, 200)
        self.assertTrue(claim["claimed"])
        epoch = claim["lease_epoch"]

        # Spoofed Host rejected
        st, _ = _req(f"{self.base}/health", headers={"Host": "evil.example:8796"})
        self.assertEqual(st, 403)

        # Stale epoch conflict -> 409
        st, _ = _req(
            f"{self.base}/v1/ideas/{idea_id}/complete",
            method="POST",
            payload={"worker_id": "http-w1", "lease_epoch": 99},
        )
        self.assertEqual(st, 409)

        # Heartbeat + complete
        st, hb = _req(
            f"{self.base}/v1/ideas/{idea_id}/heartbeat",
            method="POST",
            payload={"worker_id": "http-w1", "lease_epoch": epoch, "status": "verifying"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(hb["idea"]["status"], "verifying")

        st, comp = _req(
            f"{self.base}/v1/ideas/{idea_id}/complete",
            method="POST",
            payload={"worker_id": "http-w1", "lease_epoch": epoch, "result_summary": {"verify_passed": True}},
        )
        self.assertEqual(st, 200)
        self.assertEqual(comp["idea"]["status"], "completed")

        # Streamable MCP query
        st, mcp_resp = _req(
            f"{self.base}/mcp",
            method="POST",
            payload={
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "iwq_show", "arguments": {"idea_id": idea_id}},
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(mcp_resp["result"]["structuredContent"]["idea"]["status"], "completed")

    def test_web_ui_assets_and_security_headers(self) -> None:
        cases = [
            ("/", "text/html; charset=utf-8", "Idea Work Queue"),
            ("/ui/app.css", "text/css; charset=utf-8", "--accent"),
            ("/ui/app.js", "application/javascript; charset=utf-8", "/v1/events/stream"),
        ]
        for path, expected_ct, snippet in cases:
            with self.subTest(path=path):
                with _OPENER.open(f"{self.base}{path}", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Content-Type"), expected_ct)
                    self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                    csp = resp.headers.get("Content-Security-Policy")
                    self.assertIsNotNone(csp)
                    self.assertIn("default-src 'self'", csp)
                    body = resp.read().decode("utf-8")
                    self.assertIn(snippet, body)

    def test_sse_events_stream_bounded(self) -> None:
        for idx in (1, 2):
            st, _ = _req(
                f"{self.base}/v1/ideas",
                method="POST",
                payload={"title": f"SSE Idea {idx}", "spec_markdown": "Stream test", "priority": 60},
            )
            self.assertEqual(st, 201)

        with _OPENER.open(
            f"{self.base}/v1/events/stream?since=0&max_events=2&timeout=3",
            timeout=5,
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), "text/event-stream")
            self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
            raw = resp.read().decode("utf-8")

        self.assertIn(": iwq events", raw)
        data_lines = [line for line in raw.splitlines() if line.startswith("data: ")]
        self.assertEqual(len(data_lines), 2)
        events = [json.loads(line[len("data: ") :]) for line in data_lines]
        self.assertTrue(all(ev["event_type"] == "enqueued" for ev in events))
        self.assertLess(events[0]["event_id"], events[1]["event_id"])


if __name__ == "__main__":
    unittest.main()
