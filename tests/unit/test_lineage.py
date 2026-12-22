"""Unit tests for IWQ read-side HydraDB lineage projection and local GraphRAG queries."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from iwq.lineage import (  # noqa: E402
    HydraDBProjector,
    LineageGraph,
    build_lineage_graph,
    escape_cypher_str,
    hydradb_vertex_id,
    to_hydradb_batches,
    to_opencypher_statements,
)
from iwq.models import IwqError  # noqa: E402
from iwq.store import IdeaStore  # noqa: E402


class _MockHydraHandler(BaseHTTPRequestHandler):
    requests_seen: list[dict[str, Any]] = []
    status_code: int = 200
    response_body: bytes = b'{"ok":true}'

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        self.__class__.requests_seen.append({
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "body": json.loads(raw.decode("utf-8")),
        })
        self.send_response(self.__class__.status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.__class__.response_body)))
        self.end_headers()
        self.wfile.write(self.__class__.response_body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class LineageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.store = IdeaStore(self.tmp_path / "lineage.db")
        self.store.init_db()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _seed_sample_store(self) -> dict[str, str]:
        idea_a, _ = self.store.enqueue(
            title="Build Alpha",
            spec_markdown="alpha spec",
            priority=80,
            target_profile="bilterm-agy",
            repo_target="org/alpha",
            tags=["graph", "rag"],
            capabilities_required=["python", "sqlite"],
        )
        claim_a = self.store.claim(worker_id="worker-1", ttl_sec=120)
        assert claim_a.claimed and claim_a.idea is not None
        self.store.heartbeat(
            idea_id=idea_a.idea_id,
            worker_id="worker-1",
            lease_epoch=claim_a.lease_epoch,
            ttl_sec=120,
        )
        self.store.complete(
            idea_id=idea_a.idea_id,
            worker_id="worker-1",
            lease_epoch=claim_a.lease_epoch,
            result_summary={"repo_path": "/srv/out/alpha-pkg", "status": "ok"},
        )

        idea_b, _ = self.store.enqueue(
            title="Extend Alpha",
            spec_markdown="beta spec",
            priority=60,
            target_profile="devvm",
            repo_target="org/alpha",
            tags=["cli"],
            capabilities_required=["rust"],
        )
        idea_c, _ = self.store.enqueue(
            title="Tag Sibling",
            spec_markdown="gamma spec",
            priority=50,
            target_profile="auto",
            repo_target="org/gamma",
            tags=["graph"],
            capabilities_required=["go"],
        )
        idea_d, _ = self.store.enqueue(
            title="Cap Sibling",
            spec_markdown="delta spec",
            priority=40,
            target_profile="auto",
            repo_target="org/delta",
            tags=["misc"],
            capabilities_required=["sqlite"],
        )
        return {
            "a": idea_a.idea_id,
            "b": idea_b.idea_id,
            "c": idea_c.idea_id,
            "d": idea_d.idea_id,
        }

    def test_build_lineage_graph_nodes_and_edges(self) -> None:
        ids = self._seed_sample_store()
        graph, max_ev = build_lineage_graph(self.store)

        self.assertGreater(max_ev, 0)
        self.assertIn(f"idea:{ids['a']}", graph.nodes)
        self.assertEqual(graph.nodes[f"idea:{ids['a']}"].label, "Idea")
        self.assertEqual(graph.nodes[f"idea:{ids['a']}"].properties["status"], "completed")
        self.assertIn("repo:org/alpha", graph.nodes)
        self.assertEqual(graph.nodes["repo:org/alpha"].properties["kind"], "target")
        self.assertIn("repo:/srv/out/alpha-pkg", graph.nodes)
        self.assertEqual(graph.nodes["repo:/srv/out/alpha-pkg"].properties["kind"], "produced")
        self.assertIn("profile:bilterm-agy", graph.nodes)
        self.assertIn("tag:graph", graph.nodes)
        self.assertIn("cap:sqlite", graph.nodes)
        self.assertIn("worker:worker-1", graph.nodes)
        # Non-worker enqueue actor must not produce a Worker node.
        self.assertNotIn("worker:cli", graph.nodes)

        edge_triples = {(e.src_id, e.dst_id, e.rel_type) for e in graph.edges}
        self.assertIn((f"idea:{ids['a']}", "repo:org/alpha", "TARGETS"), edge_triples)
        self.assertIn((f"idea:{ids['a']}", "repo:/srv/out/alpha-pkg", "PRODUCED"), edge_triples)
        self.assertIn((f"idea:{ids['a']}", "profile:bilterm-agy", "USES_PROFILE"), edge_triples)
        self.assertIn((f"idea:{ids['a']}", "tag:graph", "TAGGED"), edge_triples)
        self.assertIn((f"idea:{ids['a']}", "cap:sqlite", "REQUIRES"), edge_triples)
        self.assertIn((f"idea:{ids['a']}", "worker:worker-1", "CLAIMED_BY"), edge_triples)
        self.assertIn((f"idea:{ids['a']}", "worker:worker-1", "EVENT_ACTOR"), edge_triples)

        ev_edge = next(
            e
            for e in graph.edges
            if e.src_id == f"idea:{ids['a']}"
            and e.dst_id == "worker:worker-1"
            and e.rel_type == "EVENT_ACTOR"
        )
        self.assertEqual(ev_edge.properties["event_type"], "completed")
        self.assertIsInstance(ev_edge.properties["event_id"], int)

    def test_opencypher_determinism_escaping_and_validation(self) -> None:
        self.assertEqual(
            escape_cypher_str("a'b\\c\nd\re\tf\x00"),
            "a\\'b\\\\c\\nd\\re\\tf",
        )

        graph = LineageGraph()
        graph.add_node("idea:2", "Idea", {"title": "line1\nline2\t'quoted'\\path\r", "ok": True})
        graph.add_node("repo:1", "Repository", {"name": "o'reilly\\repo", "kind": "target"})
        graph.add_edge("idea:2", "repo:1", "TARGETS", {"note": "x'y\nz"})

        stmts1 = to_opencypher_statements(graph)
        stmts2 = to_opencypher_statements(graph)
        self.assertEqual(stmts1, stmts2)
        self.assertEqual(len(stmts1), 3)
        self.assertTrue(stmts1[0].startswith("MERGE (n:Idea {id: 'idea:2'}) SET "))
        self.assertIn("line1\\nline2\\t\\'quoted\\'\\\\path\\r", stmts1[0])
        self.assertIn("n.ok = true", stmts1[0])
        self.assertIn("o\\'reilly\\\\repo", stmts1[1])
        self.assertTrue(
            stmts1[2].startswith(
                "MATCH (a {id: 'idea:2'}), (b {id: 'repo:1'}) MERGE (a)-[r:TARGETS]->(b) SET "
            )
        )
        self.assertIn("r.note = 'x\\'y\\nz'", stmts1[2])

        bad_label = LineageGraph()
        bad_label.add_node("x:1", "Bad-Label", {})
        with self.assertRaises(ValueError):
            to_opencypher_statements(bad_label)

        bad_rel = LineageGraph()
        bad_rel.add_node("a:1", "Idea", {})
        bad_rel.add_node("b:1", "Tag", {})
        bad_rel.add_edge("a:1", "b:1", "BAD REL; DROP", {})
        with self.assertRaises(ValueError):
            to_opencypher_statements(bad_rel)

        bad_prop = LineageGraph()
        bad_prop.add_node("a:1", "Idea", {"bad-key": "v"})
        with self.assertRaises(ValueError):
            to_opencypher_statements(bad_prop)

    def test_local_graphrag_queries(self) -> None:
        ids = self._seed_sample_store()
        graph, _ = build_lineage_graph(self.store)

        lineage_a = graph.query_idea_lineage(ids["a"])
        self.assertTrue(lineage_a["found"])
        self.assertEqual(lineage_a["idea_id"], ids["a"])
        related_ids = {item["idea_id"] for item in lineage_a["related_ideas"]}
        self.assertEqual(related_ids, {ids["b"], ids["c"], ids["d"]})

        by_id = {item["idea_id"]: item["shared_nodes"] for item in lineage_a["related_ideas"]}
        self.assertEqual(by_id[ids["b"]], ["repo:org/alpha"])
        self.assertEqual(by_id[ids["c"]], ["tag:graph"])
        self.assertEqual(by_id[ids["d"]], ["cap:sqlite"])

        missing = graph.query_idea_lineage("idea-missing")
        self.assertFalse(missing["found"])
        self.assertEqual(missing["related_ideas"], [])

        repo_res = graph.query_by_repo("ORG/ALPHA")
        self.assertTrue(repo_res["found"])
        self.assertEqual(
            {item["idea_id"] for item in repo_res["ideas"]},
            {ids["a"], ids["b"]},
        )

        produced_res = graph.query_by_repo("repo:/srv/out/alpha-pkg")
        self.assertTrue(produced_res["found"])
        self.assertEqual([item["idea_id"] for item in produced_res["ideas"]], [ids["a"]])

        cap_res = graph.query_by_capability("SQLITE")
        self.assertTrue(cap_res["found"])
        self.assertEqual(
            {item["idea_id"] for item in cap_res["ideas"]},
            {ids["a"], ids["d"]},
        )

        self.assertFalse(graph.query_by_repo("org/nope")["found"])
        self.assertFalse(graph.query_by_capability("cobol")["found"])

    def test_projector_incremental_cursor_dry_run_force_full_and_exports(self) -> None:
        ids = self._seed_sample_store()
        projector = HydraDBProjector(self.store)

        dry = projector.project_once(dry_run=True)
        self.assertTrue(dry["projected"])
        self.assertEqual(dry["cursor"], 0)
        self.assertEqual(dry["new_cursor"], 0)
        self.assertGreater(dry["statements"], 0)
        self.assertFalse(projector.cursor_path.exists())

        first = projector.project_once()
        self.assertTrue(first["projected"])
        self.assertEqual(first["cursor"], 0)
        self.assertGreater(first["new_cursor"], 0)
        self.assertEqual(projector.read_cursor(), first["new_cursor"])

        noop = projector.project_once()
        self.assertFalse(noop["projected"])
        self.assertEqual(noop["cursor"], first["new_cursor"])
        self.assertEqual(noop["new_cursor"], first["new_cursor"])
        self.assertEqual(noop["nodes"], 0)
        self.assertEqual(noop["edges"], 0)
        self.assertEqual(noop["statements"], 0)

        cypher_out = self.tmp_path / "full.cypher"
        full = projector.project_once(export_path=cypher_out, export_format="cypher", force_full=True)
        self.assertTrue(full["projected"])
        self.assertEqual(full["cursor"], 0)
        self.assertEqual(full["new_cursor"], first["new_cursor"])
        cypher_text = cypher_out.read_text(encoding="utf-8")
        self.assertTrue(cypher_text.endswith(";\n"))
        self.assertIn(ids["a"], cypher_text)

        # Add a new event touching only idea_e; incremental run should project just that idea.
        idea_e, _ = self.store.enqueue(
            title="Incremental",
            spec_markdown="inc spec",
            repo_target="org/inc",
        )
        json_out = self.tmp_path / "inc.json"
        inc = projector.project_once(export_path=json_out, export_format="json")
        self.assertTrue(inc["projected"])
        self.assertGreater(inc["new_cursor"], first["new_cursor"])
        snapshot = json.loads(json_out.read_text(encoding="utf-8"))
        idea_nodes = [n["node_id"] for n in snapshot["nodes"] if n["label"] == "Idea"]
        self.assertEqual(idea_nodes, [f"idea:{idea_e.idea_id}"])

    def test_projector_http_push_success_and_error_preserves_cursor(self) -> None:
        self._seed_sample_store()
        _MockHydraHandler.requests_seen = []
        _MockHydraHandler.status_code = 500
        _MockHydraHandler.response_body = b"boom"

        server = HTTPServer(("127.0.0.1", 0), _MockHydraHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{port}"
            projector = HydraDBProjector(self.store, hydradb_url=url, timeout=5.0)

            with self.assertRaises(IwqError):
                projector.project_once()
            self.assertEqual(projector.read_cursor(), 0)
            self.assertEqual(len(_MockHydraHandler.requests_seen), 1)
            self.assertEqual(_MockHydraHandler.requests_seen[0]["path"], "/v1/cypher")

            _MockHydraHandler.status_code = 200
            _MockHydraHandler.response_body = b'{"ok":true}'
            res = projector.project_once()
            self.assertTrue(res["projected"])
            self.assertGreater(res["new_cursor"], 0)
            self.assertEqual(projector.read_cursor(), res["new_cursor"])
            self.assertEqual(len(_MockHydraHandler.requests_seen), 2)
            posted = _MockHydraHandler.requests_seen[1]["body"]
            self.assertIn("statements", posted)
            self.assertEqual(len(posted["statements"]), res["statements"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5.0)

    def test_hydradb_vertex_ids_and_batches(self) -> None:
        vid1 = hydradb_vertex_id("idea:alpha")
        vid2 = hydradb_vertex_id("idea:alpha")
        vid3 = hydradb_vertex_id("idea:beta")
        self.assertEqual(vid1, vid2)
        self.assertNotEqual(vid1, vid3)
        self.assertGreater(vid1, 0)
        self.assertLessEqual(vid1, 0x7FFFFFFFFFFFFFFF)

        self._seed_sample_store()
        graph, _ = build_lineage_graph(self.store)
        batches = to_hydradb_batches(graph)
        self.assertGreater(len(batches), 0)

        node_batches = [b for b in batches if b["kind"] == "nodes"]
        edge_batches = [b for b in batches if b["kind"] == "edges"]
        self.assertGreater(len(node_batches), 0)
        self.assertGreater(len(edge_batches), 0)

        for batch in node_batches:
            label = batch["label"]
            self.assertTrue(
                batch["query"].startswith(
                    f"UNWIND $rows AS row MERGE (n {{id: row.id}}) SET n:{label}, n.node_id = row.node_id"
                ),
                batch["query"],
            )
            for row in batch["parameters"]["rows"]:
                self.assertIsInstance(row["id"], int)
                self.assertGreater(row["id"], 0)
                self.assertIsInstance(row["node_id"], str)

        for batch in edge_batches:
            rel_type = batch["rel_type"]
            self.assertEqual(
                batch["query"],
                f"UNWIND $rows AS row CREATE (a {{id: row.src}})-[:{rel_type}]->(b {{id: row.dst}})",
            )
            for row in batch["parameters"]["rows"]:
                self.assertIsInstance(row["src"], int)
                self.assertIsInstance(row["dst"], int)

    def test_projector_hydradb_api_mode_auth_and_error_preserves_cursor(self) -> None:
        self._seed_sample_store()
        _MockHydraHandler.requests_seen = []
        _MockHydraHandler.status_code = 200
        _MockHydraHandler.response_body = b'{"error":{"code":"bad","message":"boom"}}'

        server = HTTPServer(("127.0.0.1", 0), _MockHydraHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{port}"
            projector = HydraDBProjector(
                self.store,
                hydradb_url=url,
                graph_id="default",
                cell_id="cell-0",
                auth_token="test-tok",
                api_mode="hydradb",
                timeout=5.0,
            )
            with self.assertRaises(IwqError):
                projector.project_once()
            self.assertEqual(projector.read_cursor(), 0)
            self.assertEqual(_MockHydraHandler.requests_seen[0]["path"], "/v1/graphs/default/query")
            self.assertEqual(_MockHydraHandler.requests_seen[0]["auth"], "Bearer test-tok")
            self.assertEqual(_MockHydraHandler.requests_seen[0]["body"]["cell_id"], "cell-0")

            _MockHydraHandler.requests_seen = []
            _MockHydraHandler.status_code = 500
            _MockHydraHandler.response_body = b"server error"
            with self.assertRaises(IwqError):
                projector.project_once()
            self.assertEqual(projector.read_cursor(), 0)

            _MockHydraHandler.requests_seen = []
            _MockHydraHandler.status_code = 200
            _MockHydraHandler.response_body = b'{"columns":[],"rows":[]}'
            res = projector.project_once()
            self.assertTrue(res["projected"])
            self.assertEqual(res["hydradb_api_mode"], "hydradb")
            self.assertGreater(res["hydradb_batches"], 0)
            self.assertGreater(res["new_cursor"], 0)
            self.assertEqual(projector.read_cursor(), res["new_cursor"])
            self.assertEqual(len(_MockHydraHandler.requests_seen), res["hydradb_batches"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5.0)


if __name__ == "__main__":
    unittest.main()
