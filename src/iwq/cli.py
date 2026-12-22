"""CLI entrypoint (`iwq`) for the Idea Work Queue."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .gui import run_gui
from .httpd import DEFAULT_BIND, create_server
from .intake import IntakeClient, ingest_path, open_in_editor, parse_idea_markdown, watch_ingest
from .lineage import HydraDBProjector, build_lineage_graph, to_opencypher_statements
from .models import IwqError
from .store import IdeaStore
from .tui import run_tui


def _read_spec(spec_arg: str | None) -> str:
    if spec_arg is None:
        return ""
    if spec_arg == "-":
        return sys.stdin.read()
    path = Path(spec_arg)
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return spec_arg


def _split_csv(val: str | None) -> list[str]:
    if not val:
        return []
    return [part.strip() for part in val.split(",") if part.strip()]


def _emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2))
        return
    if isinstance(payload, dict) and "ideas" in payload:
        for item in payload["ideas"]:
            print(f"{item['idea_id']}\t{item['status']}\tp={item['priority']}\t{item['target_profile']}\t{item['title']}")
        return
    if isinstance(payload, dict) and "idea" in payload and payload["idea"] is not None:
        item = payload["idea"]
        print(f"{item['idea_id']} [{item['status']}] p={item['priority']} epoch={item['lease_epoch']} title={item['title']}")
        return
    print(json.dumps(payload, indent=2))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", help="Path to SQLite database (defaults to $IWQ_DB or ~/.local/share/iwq/iwq.db)")
    common.add_argument(
        "--url",
        default=os.environ.get("IWQ_URL") or None,
        help="Connect to iwq-httpd URL (defaults to $IWQ_URL)",
    )
    common.add_argument("--json", action="store_true", help="Emit structured JSON output")

    p = argparse.ArgumentParser(prog="iwq", description="Idea Work Queue CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", parents=[common], help="Initialize SQLite WAL database")

    p_enq = sub.add_parser("enqueue", parents=[common], help="Enqueue a software project idea")
    p_enq.add_argument("--title", required=True, help="Short idea title (1..160 chars)")
    p_enq.add_argument("--spec", default="", help="Spec prose, file path, or '-' for stdin")
    p_enq.add_argument("--priority", type=int, default=50, help="Priority 0..100 (default 50)")
    p_enq.add_argument("--profile", default="auto", help="Target dispatch profile")
    p_enq.add_argument("--repo", default="", help="Optional target repository directory or slug")
    p_enq.add_argument("--tags", default="", help="Comma-separated tags")
    p_enq.add_argument("--caps", default="", help="Comma-separated required capabilities")
    p_enq.add_argument("--max-attempts", type=int, default=3, help="Max attempts before dead_letter")
    p_enq.add_argument("--idempotency-key", default=None, help="Explicit deduplication key")

    p_add = sub.add_parser("add", parents=[common], help="Quick-add a software project idea")
    p_add.add_argument("title", help="Short idea title (1..160 chars)")
    p_add.add_argument("--spec", default="", help="Spec prose, file path, or '-' for stdin")
    p_add.add_argument("--priority", type=int, default=50, help="Priority 0..100 (default 50)")
    p_add.add_argument("--profile", default="auto", help="Target dispatch profile")
    p_add.add_argument("--repo", default="", help="Optional target repository directory or slug")
    p_add.add_argument("--tag", dest="tags", action="append", default=[], help="Tag (repeatable)")
    p_add.add_argument("--cap", dest="caps", action="append", default=[], help="Required capability (repeatable)")
    p_add.add_argument("--max-attempts", type=int, default=3, help="Max attempts before dead_letter")
    p_add.add_argument("--key", dest="idempotency_key", default=None, help="Explicit deduplication key")
    p_add.add_argument("--actor", default="cli", help="Audit actor name")

    p_cap = sub.add_parser("capture", parents=[common], help="Capture an idea from editor, file, or stdin")
    cap_src = p_cap.add_mutually_exclusive_group()
    cap_src.add_argument("--editor", action="store_true", help="Open $VISUAL/$EDITOR with Markdown template")
    cap_src.add_argument("--file", default=None, help="Read Markdown idea file")

    p_ing = sub.add_parser("ingest", parents=[common], help="Ingest Markdown file or directory of *.md files")
    p_ing.add_argument("path", help="Markdown file or directory path")
    p_ing.add_argument("--watch", action="store_true", help="Continuously poll path for new or modified files")
    p_ing.add_argument("--interval", type=float, default=2.0, help="Watch poll interval in seconds (default 2.0)")
    p_ing.add_argument("--max-cycles", type=int, default=None, help="Maximum watch poll cycles")

    p_list = sub.add_parser("list", parents=[common], help="List ideas")
    p_list.add_argument("--status", default=None, help="Filter by status")
    p_list.add_argument("--limit", type=int, default=50, help="Maximum rows")

    p_show = sub.add_parser("show", parents=[common], help="Show one idea")
    p_show.add_argument("idea_id", help="Idea ID")
    p_show.add_argument("--events", action="store_true", help="Include audit events")

    p_claim = sub.add_parser("claim", parents=[common], help="Atomically claim next pending idea")
    p_claim.add_argument("--worker", required=True, help="Worker identifier")
    p_claim.add_argument("--ttl", type=int, default=300, help="Lease TTL in seconds")
    p_claim.add_argument("--profiles", default="", help="Optional comma-separated target_profile filter")

    p_hb = sub.add_parser("heartbeat", parents=[common], help="Renew lease with fencing epoch")
    p_hb.add_argument("idea_id", help="Idea ID")
    p_hb.add_argument("--worker", required=True, help="Worker identifier")
    p_hb.add_argument("--epoch", type=int, required=True, help="Active lease_epoch fencing token")
    p_hb.add_argument("--ttl", type=int, default=300, help="New lease TTL in seconds")
    p_hb.add_argument("--status", default=None, help="Optional phase transition")

    p_comp = sub.add_parser("complete", parents=[common], help="Mark idea completed")
    p_comp.add_argument("idea_id", help="Idea ID")
    p_comp.add_argument("--worker", required=True, help="Worker identifier")
    p_comp.add_argument("--epoch", type=int, required=True, help="Active lease_epoch fencing token")
    p_comp.add_argument("--result-json", default="{}", help="JSON summary object")

    p_fail = sub.add_parser("fail", parents=[common], help="Record failure on leased idea")
    p_fail.add_argument("idea_id", help="Idea ID")
    p_fail.add_argument("--worker", required=True, help="Worker identifier")
    p_fail.add_argument("--epoch", type=int, required=True, help="Active lease_epoch fencing token")
    p_fail.add_argument("--error", required=True, help="Error message")
    grp = p_fail.add_mutually_exclusive_group()
    grp.add_argument("--retryable", dest="retryable", action="store_true", default=True)
    grp.add_argument("--no-retry", dest="retryable", action="store_false")

    p_cancel = sub.add_parser("cancel", parents=[common], help="Cancel non-terminal idea")
    p_cancel.add_argument("idea_id", help="Idea ID")
    p_cancel.add_argument("--reason", default="", help="Cancellation reason")

    sub.add_parser("reap-expired", aliases=["reap"], parents=[common], help="Requeue or dead-letter expired leases")

    p_ev = sub.add_parser("events", parents=[common], help="List audit events")
    p_ev.add_argument("idea_id", nargs="?", default=None, help="Optional idea ID filter")
    p_ev.add_argument("--limit", type=int, default=100, help="Maximum events")

    sub.add_parser("doctor", parents=[common], help="Verify SQLite WAL store health")

    sub.add_parser("tui", parents=[common], help="Launch interactive curses TUI")

    p_gui = sub.add_parser("gui", parents=[common], help="Launch native tkinter desktop GUI")
    p_gui.add_argument("--web-url", default="http://127.0.0.1:8796/", help="Web UI URL for 'Open Web UI' button")

    p_srv = sub.add_parser("serve", parents=[common], help="Start loopback HTTP + MCP server")
    p_srv.add_argument("--bind", default=DEFAULT_BIND, help=f"Loopback HOST:PORT (default {DEFAULT_BIND})")

    p_lin = sub.add_parser("lineage", help="Read-side HydraDB lineage projection and queries")
    lin_sub = p_lin.add_subparsers(dest="lineage_cmd", required=True)

    p_lin_exp = lin_sub.add_parser("export", parents=[common], help="Export full lineage graph to JSON or OpenCypher")
    p_lin_exp.add_argument("--out", default=None, help="Output file path (prints to stdout when omitted)")
    p_lin_exp.add_argument("--format", dest="export_format", choices=["json", "cypher"], default="cypher")

    p_lin_proj = lin_sub.add_parser("project", parents=[common], help="Incrementally project new events to HydraDB")
    p_lin_proj.add_argument("--hydradb-url", default=os.environ.get("HYDRADB_URL") or None, help="HydraDB HTTP base URL")
    p_lin_proj.add_argument("--hydradb-graph", default=os.environ.get("IWQ_HYDRADB_GRAPH", "default"), help="HydraDB graph ID (default: default)")
    p_lin_proj.add_argument("--hydradb-cell", default=os.environ.get("IWQ_HYDRADB_CELL", "cell-0"), help="HydraDB cell ID (default: cell-0)")
    p_lin_proj.add_argument("--hydradb-token-file", default=os.environ.get("IWQ_HYDRADB_TOKEN_FILE") or None, help="Path to HydraDB bearer token file")
    p_lin_proj.add_argument("--hydradb-api-mode", choices=("auto", "hydradb", "legacy"), default="auto", help="HydraDB HTTP protocol mode")
    p_lin_proj.add_argument("--cursor", default=None, help="Cursor file path")
    p_lin_proj.add_argument("--dry-run", action="store_true", help="Compute projection without pushing or advancing cursor")

    p_lin_q = lin_sub.add_parser("query", parents=[common], help="Query local lineage graph")
    q_grp = p_lin_q.add_mutually_exclusive_group(required=True)
    q_grp.add_argument("--idea", default=None, help="Query lineage for an idea ID")
    q_grp.add_argument("--repo", default=None, help="Query ideas connected to a repository")
    q_grp.add_argument("--cap", default=None, help="Query ideas requiring a capability")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    client = IntakeClient(db_path=args.db, base_url=args.url)

    try:
        if args.cmd == "init":
            _emit(client.init_store(), args.json)
            return 0
        if args.cmd == "enqueue":
            item, dedup = client.enqueue(
                title=args.title,
                spec_markdown=_read_spec(args.spec),
                priority=args.priority,
                target_profile=args.profile,
                repo_target=args.repo,
                tags=_split_csv(args.tags),
                capabilities_required=_split_csv(args.caps),
                max_attempts=args.max_attempts,
                idempotency_key=args.idempotency_key,
            )
            _emit({"idea": item, "deduplicated": dedup}, args.json)
            return 0
        if args.cmd == "add":
            item, dedup = client.enqueue(
                title=args.title,
                spec_markdown=_read_spec(args.spec),
                priority=args.priority,
                target_profile=args.profile,
                repo_target=args.repo,
                tags=args.tags,
                capabilities_required=args.caps,
                max_attempts=args.max_attempts,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
            )
            _emit({"idea": item, "deduplicated": dedup}, args.json)
            return 0
        if args.cmd == "capture":
            if args.editor:
                template = "---\ntitle: \npriority: 50\nprofile: auto\ntags: []\n---\n\n"
                raw = open_in_editor(template)
                fallback_title = "Captured Idea"
            elif args.file:
                src = Path(os.path.expanduser(args.file))
                if not src.is_file():
                    raise IwqError(f"capture file does not exist: {src}")
                raw = src.read_text(encoding="utf-8")
                fallback_title = src.stem.replace("-", " ").replace("_", " ").strip() or "Captured Idea"
            else:
                raw = sys.stdin.read()
                fallback_title = "Captured Idea"
            if not raw.strip():
                raise IwqError("captured idea content is empty")
            parsed = parse_idea_markdown(raw, fallback_title=fallback_title)
            item, dedup = client.enqueue(
                title=parsed["title"],
                spec_markdown=parsed["spec_markdown"],
                priority=parsed["priority"],
                target_profile=parsed["target_profile"],
                repo_target=parsed["repo_target"],
                tags=parsed["tags"],
                capabilities_required=parsed["capabilities_required"],
                max_attempts=parsed["max_attempts"],
                idempotency_key=parsed["idempotency_key"],
                actor="capture",
            )
            _emit({"idea": item, "deduplicated": dedup}, args.json)
            return 0
        if args.cmd == "ingest":
            if args.watch:
                results = watch_ingest(client, args.path, interval=args.interval, max_cycles=args.max_cycles)
            else:
                results = ingest_path(client, args.path)
            _emit({"ingested": results, "count": len(results)}, args.json)
            return 0
        if args.cmd == "list":
            items = client.list_ideas(status=args.status, limit=args.limit)
            _emit({"ideas": items}, args.json)
            return 0
        if args.cmd == "show":
            item = client.get_idea(args.idea_id)
            out: dict[str, Any] = {"idea": item}
            if args.events:
                out["events"] = client.list_events(idea_id=args.idea_id)
            _emit(out, args.json)
            return 0
        if args.cmd in ("claim", "heartbeat", "complete", "fail"):
            if args.url:
                raise IwqError(f"command '{args.cmd}' does not support --url; omit --url to use local SQLite (--db)")
            store = IdeaStore(db_path=args.db)
            if args.cmd == "claim":
                profiles = _split_csv(args.profiles) or None
                claim = store.claim(worker_id=args.worker, ttl_sec=args.ttl, profiles=profiles)
                _emit(claim.to_dict(), args.json)
                return 0
            if args.cmd == "heartbeat":
                item_obj = store.heartbeat(
                    idea_id=args.idea_id,
                    worker_id=args.worker,
                    lease_epoch=args.epoch,
                    ttl_sec=args.ttl,
                    status=args.status,
                )
                _emit({"idea": item_obj.to_dict()}, args.json)
                return 0
            if args.cmd == "complete":
                summary = json.loads(args.result_json) if args.result_json else {}
                item_obj = store.complete(
                    idea_id=args.idea_id,
                    worker_id=args.worker,
                    lease_epoch=args.epoch,
                    result_summary=summary,
                )
                _emit({"idea": item_obj.to_dict()}, args.json)
                return 0
            item_obj = store.fail(
                idea_id=args.idea_id,
                worker_id=args.worker,
                lease_epoch=args.epoch,
                error_detail=args.error,
                retryable=args.retryable,
            )
            _emit({"idea": item_obj.to_dict()}, args.json)
            return 0
        if args.cmd == "cancel":
            item = client.cancel(idea_id=args.idea_id, reason=args.reason)
            _emit({"idea": item}, args.json)
            return 0
        if args.cmd in ("reap-expired", "reap"):
            res = client.reap_expired()
            _emit(res, args.json)
            return 0
        if args.cmd == "events":
            events = client.list_events(idea_id=args.idea_id, limit=args.limit)
            _emit({"events": events}, args.json)
            return 0
        if args.cmd == "doctor":
            _emit(client.doctor(), args.json)
            return 0
        if args.cmd == "tui":
            return run_tui(client)
        if args.cmd == "gui":
            return run_gui(client, web_url=args.web_url)
        if args.cmd == "serve":
            srv = create_server(bind=args.bind, db_path=args.db)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                srv.server_close()
            return 0
        if args.cmd == "lineage":
            if args.url:
                raise IwqError("command 'lineage' reads local SQLite directly; omit --url and pass --db")
            store = IdeaStore(db_path=args.db)
            if args.lineage_cmd == "export":
                graph, max_event_id = build_lineage_graph(store, since_event_id=0)
                if args.out:
                    out_path = Path(os.path.expanduser(args.out))
                    if args.export_format == "cypher":
                        stmts = to_opencypher_statements(graph)
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        out_path.write_text(";\n".join(stmts) + ";\n" if stmts else "", encoding="utf-8")
                        _emit(
                            {
                                "exported": True,
                                "out": str(out_path),
                                "format": "cypher",
                                "nodes": len(graph.nodes),
                                "edges": len(graph.edges),
                                "statements": len(stmts),
                                "max_event_id": max_event_id,
                            },
                            args.json,
                        )
                    else:
                        payload = graph.to_dict()
                        payload["max_event_id"] = max_event_id
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                        _emit(
                            {
                                "exported": True,
                                "out": str(out_path),
                                "format": "json",
                                "nodes": len(graph.nodes),
                                "edges": len(graph.edges),
                                "max_event_id": max_event_id,
                            },
                            args.json,
                        )
                elif args.export_format == "cypher":
                    stmts = to_opencypher_statements(graph)
                    if args.json:
                        _emit({"statements": stmts, "nodes": len(graph.nodes), "edges": len(graph.edges), "max_event_id": max_event_id}, True)
                    else:
                        if stmts:
                            print(";\n".join(stmts) + ";")
                else:
                    payload = graph.to_dict()
                    payload["max_event_id"] = max_event_id
                    _emit(payload, args.json)
                return 0
            if args.lineage_cmd == "project":
                cursor_path = Path(os.path.expanduser(args.cursor)) if args.cursor else None
                token_file = Path(os.path.expanduser(args.hydradb_token_file)) if args.hydradb_token_file else None
                projector = HydraDBProjector(
                    store,
                    cursor_path=cursor_path,
                    hydradb_url=args.hydradb_url,
                    graph_id=args.hydradb_graph,
                    cell_id=args.hydradb_cell,
                    token_file=token_file,
                    api_mode=args.hydradb_api_mode,
                )
                res = projector.project_once(dry_run=args.dry_run)
                _emit(res, args.json)
                return 0
            graph, _ = build_lineage_graph(store, since_event_id=0)
            if args.idea:
                _emit(graph.query_idea_lineage(args.idea), args.json)
            elif args.repo:
                _emit(graph.query_by_repo(args.repo), args.json)
            else:
                _emit(graph.query_by_capability(args.cap), args.json)
            return 0
    except (IwqError, json.JSONDecodeError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
        else:
            print(f"iwq error: {exc}", file=sys.stderr)
        return 1

    return 2
