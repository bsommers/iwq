"""Unit tests for Markdown frontmatter parsing, ingest/watch helpers, and IntakeClient modes."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from iwq.httpd import create_server  # noqa: E402
from iwq.intake import IntakeClient, ingest_path, parse_idea_markdown, watch_ingest  # noqa: E402
from iwq.models import IwqError, ValidationError  # noqa: E402


def _expire_lease(db_path: Path, idea_id: str) -> None:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            "UPDATE ideas SET lease_expires_at = '2000-01-01T00:00:00Z' WHERE idea_id = ?",
            (idea_id,),
        )
        conn.commit()


class ParseIdeaMarkdownTest(unittest.TestCase):
    def test_full_frontmatter_and_body(self) -> None:
        md = (
            "---\n"
            "# comment line\n"
            "title: 'Build Queue CLI'\n"
            "priority: 85\n"
            "profile: devvm\n"
            "repo: acme/iwq\n"
            "tags: [cli, 'sqlite', \"v2\"]\n"
            "caps: python, testing\n"
            "max_attempts: 5\n"
            "idempotency_key: custom-key-1\n"
            "---\n"
            "\n"
            "Implement durable CLI commands.\n"
            "With acceptance criteria.\n"
        )
        parsed = parse_idea_markdown(md)
        self.assertEqual(parsed["title"], "Build Queue CLI")
        self.assertEqual(parsed["priority"], 85)
        self.assertEqual(parsed["target_profile"], "devvm")
        self.assertEqual(parsed["repo_target"], "acme/iwq")
        self.assertEqual(parsed["tags"], ["cli", "sqlite", "v2"])
        self.assertEqual(parsed["capabilities_required"], ["python", "testing"])
        self.assertEqual(parsed["max_attempts"], 5)
        self.assertEqual(parsed["idempotency_key"], "custom-key-1")
        self.assertEqual(
            parsed["spec_markdown"],
            "Implement durable CLI commands.\nWith acceptance criteria.",
        )

    def test_alternate_keys_and_empty_inline_list(self) -> None:
        md = (
            "---\n"
            "title: \"Alt Keys\"\n"
            "target_profile: om1-remote\n"
            "repo_target: org/repo\n"
            "tags: []\n"
            "capabilities_required: [gpu, 'linux']\n"
            "---\n"
            "Body text.\n"
        )
        parsed = parse_idea_markdown(md)
        self.assertEqual(parsed["target_profile"], "om1-remote")
        self.assertEqual(parsed["repo_target"], "org/repo")
        self.assertEqual(parsed["tags"], [])
        self.assertEqual(parsed["capabilities_required"], ["gpu", "linux"])

    def test_block_list_parsing(self) -> None:
        md = (
            "---\n"
            "title: Block List Sample\n"
            "tags:\n"
            "  - alpha\n"
            "  - beta\n"
            "---\n"
            "Spec body.\n"
        )
        parsed = parse_idea_markdown(md)
        self.assertEqual(parsed["title"], "Block List Sample")
        self.assertEqual(parsed["tags"], ["alpha", "beta"])
        self.assertEqual(parsed["spec_markdown"], "Spec body.")

    def test_block_list_caps_quotes_comments_and_edge_cases(self) -> None:
        md_caps = (
            "---\n"
            "title: Caps Block List\n"
            "tags:\n"
            "  - \"a: b\"\n"
            "  - 'om1-remote'\n"
            "  # comment inside list\n"
            "  - plain-tag # inline comment\n"
            "caps:\n"
            "  - gpu\n"
            "  - linux # host os\n"
            "---\n"
            "Body.\n"
        )
        parsed_caps = parse_idea_markdown(md_caps)
        self.assertEqual(parsed_caps["tags"], ["a: b", "om1-remote", "plain-tag"])
        self.assertEqual(parsed_caps["capabilities_required"], ["gpu", "linux"])

        md_req = (
            "---\n"
            "title: Capabilities Required Block\n"
            "capabilities_required:\n"
            "  - 'cuda:12'\n"
            "  - docker # container runtime\n"
            "not a key value line\n"
            "  - ignored-after-malformed\n"
            "---\n"
            "Body.\n"
        )
        parsed_req = parse_idea_markdown(md_req)
        self.assertEqual(parsed_req["capabilities_required"], ["cuda:12", "docker"])

        md_empty = (
            "---\n"
            "title: Empty Block\n"
            "tags:\n"
            "---\n"
            "Body.\n"
        )
        parsed_empty = parse_idea_markdown(md_empty)
        self.assertEqual(parsed_empty["tags"], [])

    def test_malformed_frontmatter_and_clamping(self) -> None:
        unclosed = "---\ntitle: Unclosed\npriority: 90\nBody without closing fence."
        parsed_unclosed = parse_idea_markdown(unclosed, fallback_title="Fallback Unclosed")
        self.assertEqual(parsed_unclosed["title"], "Fallback Unclosed")
        self.assertEqual(parsed_unclosed["priority"], 50)
        self.assertEqual(parsed_unclosed["spec_markdown"], unclosed.strip())

        bad_values = (
            "---\n"
            "not a key value line\n"
            "priority: urgent\n"
            "profile: unknown-profile\n"
            "max_attempts: nope\n"
            "---\n"
        )
        parsed_bad = parse_idea_markdown(bad_values, fallback_title="Bad FM")
        self.assertEqual(parsed_bad["title"], "Bad FM")
        self.assertEqual(parsed_bad["priority"], 50)
        self.assertEqual(parsed_bad["target_profile"], "auto")
        self.assertEqual(parsed_bad["max_attempts"], 3)
        self.assertEqual(parsed_bad["spec_markdown"], bad_values.strip())

        clamped = (
            "---\n"
            "title: " + ("x" * 200) + "\n"
            "priority: 999\n"
            "max_attempts: 0\n"
            "---\n"
            "Details.\n"
        )
        parsed_clamped = parse_idea_markdown(clamped)
        self.assertEqual(len(parsed_clamped["title"]), 160)
        self.assertEqual(parsed_clamped["priority"], 100)
        self.assertEqual(parsed_clamped["max_attempts"], 1)

        low_prio = "---\ntitle: Low\npriority: -20\n---\nDetails.\n"
        self.assertEqual(parse_idea_markdown(low_prio)["priority"], 0)

    def test_title_from_heading_and_fallback(self) -> None:
        with_heading = "\n# Heading Title\n\nSome spec content.\n"
        self.assertEqual(parse_idea_markdown(with_heading, fallback_title="Nope")["title"], "Heading Title")

        plain = "Plain paragraph without heading or frontmatter."
        self.assertEqual(parse_idea_markdown(plain, fallback_title="Default Title")["title"], "Default Title")


class IngestAndWatchTest(unittest.TestCase):
    def test_ingest_single_file_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            client = IntakeClient(db_path=tmp_path / "ingest.db")
            client.init_store()
            md_file = tmp_path / "my-new_idea.md"
            md_file.write_text("Build something durable.\n", encoding="utf-8")

            first = ingest_path(client, md_file)
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0]["title"], "my new idea")
            self.assertFalse(first[0]["deduplicated"])

            second = ingest_path(client, md_file)
            self.assertEqual(len(second), 1)
            self.assertEqual(second[0]["idea_id"], first[0]["idea_id"])
            self.assertTrue(second[0]["deduplicated"])

    def test_ingest_directory_and_missing_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            inbox = tmp_path / "inbox"
            inbox.mkdir()
            (inbox / "01.md").write_text("---\ntitle: First\n---\nBody 1\n", encoding="utf-8")
            (inbox / "02.md").write_text("---\ntitle: Second\n---\nBody 2\n", encoding="utf-8")
            (inbox / "blank.md").write_text("   \n\n", encoding="utf-8")
            (inbox / "ignore.txt").write_text("not markdown", encoding="utf-8")

            client = IntakeClient(db_path=tmp_path / "dir.db")
            results = ingest_path(client, inbox)
            self.assertEqual([r["title"] for r in results], ["First", "Second"])
            self.assertTrue(all(not r["deduplicated"] for r in results))

            with self.assertRaises(ValidationError):
                ingest_path(client, tmp_path / "does-not-exist")

    def test_watch_ingest_bounded_single_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            inbox = tmp_path / "watch"
            inbox.mkdir()
            (inbox / "a.md").write_text("# Watched Idea\n\nSpec.\n", encoding="utf-8")

            client = IntakeClient(db_path=tmp_path / "watch.db")
            results = watch_ingest(client, inbox, interval=0.05, max_cycles=1)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["title"], "Watched Idea")
            self.assertFalse(results[0]["deduplicated"])

            with self.assertRaises(ValidationError):
                watch_ingest(client, tmp_path / "missing", max_cycles=1)


class IntakeClientSqliteAndHttpTest(unittest.TestCase):
    def setUp(self) -> None:
        # Ensure loopback test requests bypass any inherited HTTP_PROXY environment setting.
        env_patch = mock.patch.dict(
            os.environ,
            {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"},
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "client.db"
        self.server = create_server(bind="127.0.0.1:0", db_path=self.db_path)
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self._thread.join(timeout=5.0)
        self.server.server_close()
        self._tmp.cleanup()

    def _exercise_client_contract(self, client: IntakeClient) -> None:
        init_res = client.init_store()
        self.assertTrue(init_res["ok"])
        self.assertTrue(client.doctor()["ok"])

        idea, dedup = client.enqueue(
            title="Contract Idea",
            spec_markdown="Verify full client API.",
            priority=70,
            target_profile="auto",
            tags=["alpha"],
            capabilities_required=["py"],
            idempotency_key="contract-key-1",
            actor="tester",
        )
        self.assertFalse(dedup)
        idea_id = idea["idea_id"]

        dup_idea, is_dup = client.enqueue(
            title="Contract Idea",
            spec_markdown="Verify full client API.",
            idempotency_key="contract-key-1",
            actor="tester",
        )
        self.assertTrue(is_dup)
        self.assertEqual(dup_idea["idea_id"], idea_id)

        listed = client.list_ideas(status="pending", limit=20)
        self.assertEqual([i["idea_id"] for i in listed], [idea_id])
        self.assertEqual(client.get_idea(idea_id)["title"], "Contract Idea")

        idea_events = client.list_events(idea_id=idea_id, limit=20)
        self.assertGreaterEqual(len(idea_events), 2)
        all_events = client.list_events(limit=20)
        self.assertGreaterEqual(len(all_events), 2)

        cancelled = client.cancel(idea_id=idea_id, reason="done testing", actor="tester")
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(len(client.list_ideas(status="pending")), 0)

        reap_idea, _ = client.enqueue(
            title="Reap Me",
            spec_markdown="Expire lease",
            idempotency_key="reap-key-1",
        )
        claim = self.server.store.claim(worker_id="w-exp", ttl_sec=60)
        self.assertTrue(claim.claimed)
        assert claim.idea is not None
        self.assertEqual(claim.idea.idea_id, reap_idea["idea_id"])
        _expire_lease(self.db_path, reap_idea["idea_id"])

        reap_res = client.reap_expired(actor="test-reaper")
        self.assertEqual(reap_res["requeued"], [reap_idea["idea_id"]])
        self.assertEqual(reap_res["dead_lettered"], [])

    def test_sqlite_mode(self) -> None:
        client = IntakeClient(db_path=self.db_path)
        self.assertEqual(client.mode, "sqlite")
        self._exercise_client_contract(client)

    def test_http_mode(self) -> None:
        client = IntakeClient(base_url=self.base_url)
        self.assertEqual(client.mode, "http")
        self._exercise_client_contract(client)

        with self.assertRaises(IwqError) as ctx:
            client.get_idea("idea-does-not-exist")
        self.assertIn("HTTP 404", str(ctx.exception))

    def test_http_unreachable_raises_iwq_error(self) -> None:
        # Allocate and immediately close an ephemeral loopback port to avoid hanging.
        srv = create_server(bind="127.0.0.1:0", db_path=self.db_path)
        host, port = srv.server_address
        srv.server_close()

        client = IntakeClient(base_url=f"http://{host}:{port}", timeout=0.5)
        with self.assertRaises(IwqError) as ctx:
            client.doctor()
        self.assertIn("unreachable", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
