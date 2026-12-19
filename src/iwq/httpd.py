"""Loopback-only HTTP REST + Streamable HTTP MCP server (`iwq-httpd`)."""

from __future__ import annotations

import argparse
import ipaddress
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import __version__
from .mcp_server import handle_jsonrpc
from .models import FencingError, NotFoundError, ValidationError
from .store import IdeaStore

DEFAULT_BIND = "127.0.0.1:8796"


def validate_loopback_bind(bind: str) -> tuple[str, int]:
    """Validate and split a loopback-only HOST:PORT bind string."""
    if bind.startswith("["):
        if "]:" not in bind:
            raise ValueError(f"invalid IPv6 bind address: {bind}")
        host, port_s = bind[1:].split("]:", 1)
    elif ":" in bind:
        host, port_s = bind.rsplit(":", 1)
    else:
        host, port_s = bind, "8796"

    port = int(port_s)
    if not (0 <= port <= 65535):
        raise ValueError(f"port out of range: {port}")

    if host != "localhost":
        addr = ipaddress.ip_address(host)
        if not addr.is_loopback:
            raise ValueError(f"refusing non-loopback bind host: {host}")
    return host, port


def _allowed_host_header(host_header: str) -> bool:
    if not host_header:
        return True
    host = host_header.split(":", 1)[0].strip("[]").lower()
    return host in ("127.0.0.1", "localhost", "::1")


class IwqHttpServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding an IdeaStore instance."""

    def __init__(self, server_address: tuple[str, int], store: IdeaStore) -> None:
        self.store = store
        super().__init__(server_address, IwqHttpHandler)


class IwqHttpHandler(BaseHTTPRequestHandler):
    """REST + Streamable HTTP MCP handler for IWQ."""

    server_version = f"iwq-httpd/{__version__}"
    server: IwqHttpServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: Any) -> None:
        body = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _guard_loopback(self) -> bool:
        if not _allowed_host_header(self.headers.get("Host", "")):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden Host header"})
            return False
        sec_fetch = self.headers.get("Sec-Fetch-Site", "").lower()
        if sec_fetch in ("cross-site", "same-site"):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "cross-site requests rejected"})
            return False
        return True

    def _read_json_body(self) -> Any:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValidationError("request body exceeds 2 MiB limit")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        if not self._guard_loopback():
            return
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        path = parsed.path

        try:
            if path in ("/health", "/healthz"):
                doc = self.server.store.doctor()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "service": "iwq-httpd",
                        "version": __version__,
                        "backend": "sqlite-wal",
                        "loopback_only": True,
                        "total_ideas": doc["total_ideas"],
                        "pending_ideas": doc["pending_ideas"],
                    },
                )
                return

            if path == "/v1/ideas":
                status = qs.get("status", [None])[0]
                limit = int(qs.get("limit", ["50"])[0])
                items = self.server.store.list_ideas(status=status, limit=limit)
                self._send_json(HTTPStatus.OK, {"ideas": [i.to_dict() for i in items]})
                return

            if path.startswith("/v1/ideas/"):
                parts = [p for p in path.split("/") if p]
                if len(parts) == 3:
                    item = self.server.store.get_idea(parts[2])
                    self._send_json(HTTPStatus.OK, {"idea": item.to_dict()})
                    return
                if len(parts) == 4 and parts[3] == "events":
                    limit = int(qs.get("limit", ["100"])[0])
                    events = self.server.store.list_events(idea_id=parts[2], limit=limit)
                    self._send_json(HTTPStatus.OK, {"events": [e.to_dict() for e in events]})
                    return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"not found: {path}"})
        except NotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ValidationError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        if not self._guard_loopback():
            return
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
            if path == "/mcp":
                resp = handle_jsonrpc(body, self.server.store)
                if resp is None:
                    self._send_json(HTTPStatus.NO_CONTENT, {})
                else:
                    self._send_json(HTTPStatus.OK, resp)
                return

            if path == "/v1/ideas":
                item, dedup = self.server.store.enqueue(
                    title=str(body["title"]),
                    spec_markdown=str(body.get("spec_markdown", "")),
                    priority=int(body.get("priority", 50)),
                    target_profile=str(body.get("target_profile", "auto")),
                    repo_target=str(body.get("repo_target", "")),
                    tags=list(body.get("tags") or []),
                    capabilities_required=list(body.get("capabilities_required") or []),
                    max_attempts=int(body.get("max_attempts", 3)),
                    idempotency_key=body.get("idempotency_key"),
                    actor=str(body.get("actor", "http")),
                )
                status = HTTPStatus.OK if dedup else HTTPStatus.CREATED
                self._send_json(status, {"idea": item.to_dict(), "deduplicated": dedup})
                return

            if path == "/v1/ideas/claim":
                claim = self.server.store.claim(
                    worker_id=str(body["worker_id"]),
                    ttl_sec=int(body.get("ttl_sec", 300)),
                    profiles=body.get("profiles"),
                )
                self._send_json(HTTPStatus.OK, claim.to_dict())
                return

            if path == "/v1/reap":
                res = self.server.store.reap_expired(actor=str(body.get("actor", "http-reaper")))
                self._send_json(HTTPStatus.OK, res)
                return

            if path.startswith("/v1/ideas/"):
                parts = [p for p in path.split("/") if p]
                if len(parts) == 4:
                    idea_id, action = parts[2], parts[3]
                    if action == "heartbeat":
                        item = self.server.store.heartbeat(
                            idea_id=idea_id,
                            worker_id=str(body["worker_id"]),
                            lease_epoch=int(body["lease_epoch"]),
                            ttl_sec=int(body.get("ttl_sec", 300)),
                            status=body.get("status"),
                        )
                        self._send_json(HTTPStatus.OK, {"idea": item.to_dict()})
                        return
                    if action == "complete":
                        item = self.server.store.complete(
                            idea_id=idea_id,
                            worker_id=str(body["worker_id"]),
                            lease_epoch=int(body["lease_epoch"]),
                            result_summary=body.get("result_summary"),
                        )
                        self._send_json(HTTPStatus.OK, {"idea": item.to_dict()})
                        return
                    if action == "fail":
                        item = self.server.store.fail(
                            idea_id=idea_id,
                            worker_id=str(body["worker_id"]),
                            lease_epoch=int(body["lease_epoch"]),
                            error_detail=str(body["error_detail"]),
                            retryable=bool(body.get("retryable", True)),
                        )
                        self._send_json(HTTPStatus.OK, {"idea": item.to_dict()})
                        return
                    if action == "cancel":
                        item = self.server.store.cancel(
                            idea_id=idea_id,
                            reason=str(body.get("reason", "")),
                            actor=str(body.get("actor", "http")),
                        )
                        self._send_json(HTTPStatus.OK, {"idea": item.to_dict()})
                        return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"not found: {path}"})
        except KeyError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"missing required field: {exc}"})
        except (ValidationError, json.JSONDecodeError, ValueError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except NotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except FencingError as exc:
            self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})


def create_server(
    *,
    bind: str = DEFAULT_BIND,
    db_path: str | Path | None = None,
) -> IwqHttpServer:
    """Create and initialize an IwqHttpServer bound to loopback."""
    host, port = validate_loopback_bind(bind)
    store = IdeaStore(db_path=db_path)
    store.init_db()
    return IwqHttpServer((host, port), store)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="iwq-httpd", description="IWQ loopback HTTP + MCP server")
    p.add_argument("--bind", default=DEFAULT_BIND, help=f"Loopback HOST:PORT (default {DEFAULT_BIND})")
    p.add_argument("--db", help="Path to SQLite database (defaults to $IWQ_DB or ~/.local/share/iwq/iwq.db)")
    args = p.parse_args(argv)
    srv = create_server(bind=args.bind, db_path=args.db)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
