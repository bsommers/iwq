# Architecture — `iwq`

## Layering

```
CLI (bin/iwq) ───────────┐
HTTP REST (bin/iwq-httpd)┼──► QueueBackend Protocol ──► SQLiteQueueBackend ──► IdeaStore (SQLite WAL)
MCP stdio/HTTP (iwq-mcp) ┘                         └──► TemporalQueueBackend (Phase 2)
```

## Concurrency & Fencing Model

1. Every mutating queue operation enters `BEGIN IMMEDIATE` on SQLite WAL (`busy_timeout=5000`), serializing writers without external lock files.
2. `claim` atomically transitions one `pending` row to `leased`, increments `attempt`, and increments `lease_epoch`.
3. Every `heartbeat`, `complete`, and `fail` passes `(worker_id, lease_epoch)`; mismatched values raise `FencingError` (exit code `1` in CLI, HTTP `409 Conflict`, MCP `isError: true`).
4. `reap_expired` resets expired leases back to `pending` (if `attempt < max_attempts`) or `dead_letter`, incrementing audit history without deleting rows.

## Security Guards

- `validate_loopback_bind` refuses any non-loopback address (`0.0.0.0`, LAN IPs) at server startup.
- `_guard_loopback` validates `Host` (`127.0.0.1`, `localhost`, `::1`) and rejects browser `Sec-Fetch-Site: cross-site|same-site` requests with `403`.
- Request bodies are capped at 2 MiB.
