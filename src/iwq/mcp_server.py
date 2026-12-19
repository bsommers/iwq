"""JSON-RPC 2.0 Model Context Protocol (MCP) server for IWQ."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .models import IwqError
from .store import IdeaStore

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "iwq-mcp", "version": __version__}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "iwq_enqueue",
        "description": "Enqueue a software project idea (idempotent by idempotency_key).",
        "inputSchema": {
            "type": "object",
            "required": ["title", "spec_markdown"],
            "properties": {
                "title": {"type": "string"},
                "spec_markdown": {"type": "string"},
                "priority": {"type": "integer", "minimum": 0, "maximum": 100, "default": 50},
                "target_profile": {"type": "string", "default": "auto"},
                "repo_target": {"type": "string", "default": ""},
                "tags": {"type": "array", "items": {"type": "string"}},
                "capabilities_required": {"type": "array", "items": {"type": "string"}},
                "max_attempts": {"type": "integer", "minimum": 1, "default": 3},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "iwq_list",
        "description": "List queued ideas ordered by priority DESC, created_at ASC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            },
        },
    },
    {
        "name": "iwq_show",
        "description": "Inspect one IdeaItem by idea_id.",
        "inputSchema": {
            "type": "object",
            "required": ["idea_id"],
            "properties": {"idea_id": {"type": "string"}},
        },
    },
    {
        "name": "iwq_claim",
        "description": "Atomically claim the highest-priority pending idea with a lease and epoch.",
        "inputSchema": {
            "type": "object",
            "required": ["worker_id"],
            "properties": {
                "worker_id": {"type": "string"},
                "ttl_sec": {"type": "integer", "minimum": 1, "default": 300},
                "profiles": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "iwq_heartbeat",
        "description": "Renew lease and optionally transition active status, fenced by worker_id and lease_epoch.",
        "inputSchema": {
            "type": "object",
            "required": ["idea_id", "worker_id", "lease_epoch"],
            "properties": {
                "idea_id": {"type": "string"},
                "worker_id": {"type": "string"},
                "lease_epoch": {"type": "integer", "minimum": 1},
                "ttl_sec": {"type": "integer", "minimum": 1, "default": 300},
                "status": {"type": "string"},
            },
        },
    },
    {
        "name": "iwq_complete",
        "description": "Mark a leased idea completed, fenced by worker_id and lease_epoch.",
        "inputSchema": {
            "type": "object",
            "required": ["idea_id", "worker_id", "lease_epoch"],
            "properties": {
                "idea_id": {"type": "string"},
                "worker_id": {"type": "string"},
                "lease_epoch": {"type": "integer", "minimum": 1},
                "result_summary": {"type": "object"},
            },
        },
    },
    {
        "name": "iwq_fail",
        "description": "Record a failure and requeue or dead-letter, fenced by worker_id and lease_epoch.",
        "inputSchema": {
            "type": "object",
            "required": ["idea_id", "worker_id", "lease_epoch", "error_detail"],
            "properties": {
                "idea_id": {"type": "string"},
                "worker_id": {"type": "string"},
                "lease_epoch": {"type": "integer", "minimum": 1},
                "error_detail": {"type": "string"},
                "retryable": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "iwq_reap_expired",
        "description": "Requeue or dead-letter active leases whose lease_expires_at has passed.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "iwq_events",
        "description": "Query append-only IdeaEvent audit entries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "idea_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
            },
        },
    },
    {
        "name": "iwq_cancel",
        "description": "Cancel a non-terminal queued or leased idea.",
        "inputSchema": {
            "type": "object",
            "required": ["idea_id"],
            "properties": {
                "idea_id": {"type": "string"},
                "reason": {"type": "string", "default": ""},
            },
        },
    },
]


def call_tool(store: IdeaStore, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Execute one MCP tool call against IdeaStore."""
    if name == "iwq_enqueue":
        item, dedup = store.enqueue(
            title=str(args["title"]),
            spec_markdown=str(args["spec_markdown"]),
            priority=int(args.get("priority", 50)),
            target_profile=str(args.get("target_profile", "auto")),
            repo_target=str(args.get("repo_target", "")),
            tags=list(args.get("tags") or []),
            capabilities_required=list(args.get("capabilities_required") or []),
            max_attempts=int(args.get("max_attempts", 3)),
            idempotency_key=args.get("idempotency_key"),
            actor="mcp",
        )
        return {"idea": item.to_dict(), "deduplicated": dedup}
    if name == "iwq_list":
        items = store.list_ideas(
            status=args.get("status"),
            limit=int(args.get("limit", 50)),
        )
        return {"ideas": [i.to_dict() for i in items]}
    if name == "iwq_show":
        item = store.get_idea(str(args["idea_id"]))
        return {"idea": item.to_dict()}
    if name == "iwq_claim":
        claim = store.claim(
            worker_id=str(args["worker_id"]),
            ttl_sec=int(args.get("ttl_sec", 300)),
            profiles=args.get("profiles"),
        )
        return claim.to_dict()
    if name == "iwq_heartbeat":
        item = store.heartbeat(
            idea_id=str(args["idea_id"]),
            worker_id=str(args["worker_id"]),
            lease_epoch=int(args["lease_epoch"]),
            ttl_sec=int(args.get("ttl_sec", 300)),
            status=args.get("status"),
        )
        return {"idea": item.to_dict()}
    if name == "iwq_complete":
        item = store.complete(
            idea_id=str(args["idea_id"]),
            worker_id=str(args["worker_id"]),
            lease_epoch=int(args["lease_epoch"]),
            result_summary=args.get("result_summary"),
        )
        return {"idea": item.to_dict()}
    if name == "iwq_fail":
        item = store.fail(
            idea_id=str(args["idea_id"]),
            worker_id=str(args["worker_id"]),
            lease_epoch=int(args["lease_epoch"]),
            error_detail=str(args["error_detail"]),
            retryable=bool(args.get("retryable", True)),
        )
        return {"idea": item.to_dict()}
    if name == "iwq_reap_expired":
        return store.reap_expired(actor="mcp-reaper")
    if name == "iwq_events":
        events = store.list_events(
            idea_id=args.get("idea_id"),
            limit=int(args.get("limit", 100)),
        )
        return {"events": [e.to_dict() for e in events]}
    if name == "iwq_cancel":
        item = store.cancel(
            idea_id=str(args["idea_id"]),
            reason=str(args.get("reason", "")),
            actor="mcp",
        )
        return {"idea": item.to_dict()}
    raise KeyError(f"unknown tool: {name}")


def handle_jsonrpc(req: dict[str, Any], store: IdeaStore) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 MCP message."""
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "serverInfo": SERVER_INFO,
                "capabilities": {"tools": {}},
            },
        }
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": TOOLS},
        }
    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = dict(params.get("arguments") or {})
        try:
            structured = call_tool(store, tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(structured, indent=2)}],
                    "structuredContent": structured,
                    "isError": False,
                },
            }
        except (KeyError, IwqError, ValueError, TypeError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio(db_path: str | Path | None = None) -> int:
    """Run JSON-RPC 2.0 MCP loop over stdin/stdout."""
    store = IdeaStore(db_path=db_path)
    store.init_db()
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_jsonrpc(req, store)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="iwq-mcp", description="IWQ Model Context Protocol server")
    p.add_argument("--db", help="Path to SQLite database (defaults to $IWQ_DB or ~/.local/share/iwq/iwq.db)")
    p.add_argument("--stdio", action="store_true", help="Run JSON-RPC 2.0 over stdin/stdout (default)")
    args = p.parse_args(argv)
    return run_stdio(db_path=args.db)
