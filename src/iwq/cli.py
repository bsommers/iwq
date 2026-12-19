"""CLI entrypoint (`iwq`) for the Idea Work Queue."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .httpd import DEFAULT_BIND, create_server
from .models import IwqError
from .store import IdeaStore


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

    sub.add_parser("reap-expired", parents=[common], help="Requeue or dead-letter expired leases")

    p_ev = sub.add_parser("events", parents=[common], help="List audit events")
    p_ev.add_argument("idea_id", nargs="?", default=None, help="Optional idea ID filter")
    p_ev.add_argument("--limit", type=int, default=100, help="Maximum events")

    sub.add_parser("doctor", parents=[common], help="Verify SQLite WAL store health")

    p_srv = sub.add_parser("serve", parents=[common], help="Start loopback HTTP + MCP server")
    p_srv.add_argument("--bind", default=DEFAULT_BIND, help=f"Loopback HOST:PORT (default {DEFAULT_BIND})")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = IdeaStore(db_path=args.db)

    try:
        if args.cmd == "init":
            store.init_db()
            _emit({"ok": True, "db_path": str(store.db_path)}, args.json)
            return 0
        if args.cmd == "enqueue":
            item, dedup = store.enqueue(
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
            _emit({"idea": item.to_dict(), "deduplicated": dedup}, args.json)
            return 0
        if args.cmd == "list":
            items = store.list_ideas(status=args.status, limit=args.limit)
            _emit({"ideas": [i.to_dict() for i in items]}, args.json)
            return 0
        if args.cmd == "show":
            item = store.get_idea(args.idea_id)
            out: dict[str, Any] = {"idea": item.to_dict()}
            if args.events:
                out["events"] = [e.to_dict() for e in store.list_events(idea_id=args.idea_id)]
            _emit(out, args.json)
            return 0
        if args.cmd == "claim":
            profiles = _split_csv(args.profiles) or None
            claim = store.claim(worker_id=args.worker, ttl_sec=args.ttl, profiles=profiles)
            _emit(claim.to_dict(), args.json)
            return 0
        if args.cmd == "heartbeat":
            item = store.heartbeat(
                idea_id=args.idea_id,
                worker_id=args.worker,
                lease_epoch=args.epoch,
                ttl_sec=args.ttl,
                status=args.status,
            )
            _emit({"idea": item.to_dict()}, args.json)
            return 0
        if args.cmd == "complete":
            summary = json.loads(args.result_json) if args.result_json else {}
            item = store.complete(
                idea_id=args.idea_id,
                worker_id=args.worker,
                lease_epoch=args.epoch,
                result_summary=summary,
            )
            _emit({"idea": item.to_dict()}, args.json)
            return 0
        if args.cmd == "fail":
            item = store.fail(
                idea_id=args.idea_id,
                worker_id=args.worker,
                lease_epoch=args.epoch,
                error_detail=args.error,
                retryable=args.retryable,
            )
            _emit({"idea": item.to_dict()}, args.json)
            return 0
        if args.cmd == "cancel":
            item = store.cancel(idea_id=args.idea_id, reason=args.reason)
            _emit({"idea": item.to_dict()}, args.json)
            return 0
        if args.cmd == "reap-expired":
            res = store.reap_expired()
            _emit(res, args.json)
            return 0
        if args.cmd == "events":
            events = store.list_events(idea_id=args.idea_id, limit=args.limit)
            _emit({"events": [e.to_dict() for e in events]}, args.json)
            return 0
        if args.cmd == "doctor":
            _emit(store.doctor(), args.json)
            return 0
        if args.cmd == "serve":
            srv = create_server(bind=args.bind, db_path=args.db)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                srv.server_close()
            return 0
    except (IwqError, json.JSONDecodeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
        else:
            print(f"iwq error: {exc}", file=sys.stderr)
        return 1

    return 2
