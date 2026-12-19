# iwq — Idea Work Queue (Part 1)

Durable SQLite WAL idea work queue, multi-surface intake (CLI, Web UI, curses TUI, tkinter GUI), loopback HTTP/MCP server (`127.0.0.1:8796`), and Temporal durable-execution adapter contract.

- **Status**: `v0.2.0` operational stdlib core + multi-surface intake
- **License**: Apache-2.0
- **Repository**: `https://github.com/bsommers/iwq`
- **Umbrella Spec**: [`../iwq-umbrella`](https://github.com/bsommers/iwq-umbrella)
- **Part 2 Dispatcher**: [`../dispatcher`](https://github.com/bsommers/iwq-dispatcher)

## Features

- **Zero-dependency Python 3.11+ stdlib core (`dependencies = []`)**: Zero npm or pip runtime dependencies; SQLite WAL (`PRAGMA journal_mode=WAL;`) with `BEGIN IMMEDIATE` atomic lease acquisition.
- **Monotonic Fencing Tokens (`lease_epoch`)**: Stale or split-brain workers cannot overwrite leases (`FencingError` / HTTP `409 Conflict`).
- **Idempotent Enqueue**: Deduplicates submissions via SHA-256 `idempotency_key`.
- **Append-Only Audit Ledger (`idea_events`)**: Every state transition, heartbeat, failure, reap, and cancellation is durably recorded.
- **Multi-Surface Idea Intake**:
  - **CLI (`bin/iwq`)**: `add`, `capture` (`--editor`, `--file`, stdin), `ingest` (`--watch`, `--interval`, `--max-cycles`), `tui`, `gui` (`--web-url`), plus `--url` / `$IWQ_URL` HTTP client mode.
  - **Web UI (`iwq-httpd`)**: Embedded dark-mode dashboard at `GET /` (`/ui/app.css`, `/ui/app.js`) with `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'self'`, starter templates, search/status filters, and live SSE updates (`GET /v1/events/stream`).
  - **Curses TUI (`iwq-tui` / `bin/iwq-tui` / `iwq tui`)**: Keyboard-driven terminal interface with headless `TuiController` and `$VISUAL`/`$EDITOR` capture.
  - **Desktop GUI (`iwq-gui` / `bin/iwq-gui` / `iwq gui`)**: Native `tkinter`/`ttk` desktop client with headless `GuiViewModel` and `--web-url` Web UI launcher.
- **Loopback HTTP + Streamable MCP (`iwq-httpd` / `iwq-mcp`)**: Exposes REST `/v1/ideas*`, SSE `/v1/events/stream`, and 10 JSON-RPC 2.0 MCP tools (`iwq_enqueue`, `iwq_list`, `iwq_show`, `iwq_claim`, `iwq_heartbeat`, `iwq_complete`, `iwq_fail`, `iwq_reap_expired`, `iwq_events`, `iwq_cancel`) with `Host` and `Sec-Fetch-Site` DNS-rebinding guards.
- **Pluggable Backend Contract**: `QueueBackend` supports `SQLiteQueueBackend` (`v0.2.0`) and `TemporalQueueBackend` (Phase 2 Temporal `IdeaWorkflow` adapter).

## Quickstart

```bash
# Run hierarchical verification suite (smoke, unit, integration)
./scripts/verify.sh

# Initialize queue DB and enqueue an idea
./bin/iwq init --db /tmp/iwq.db
./bin/iwq add --db /tmp/iwq.db --title "Sample CLI" --spec "Build a CLI tool." --json

# Start loopback HTTP + Web UI + SSE + MCP server on 127.0.0.1:8796
./bin/iwq-httpd --db /tmp/iwq.db --bind 127.0.0.1:8796

# Launch interactive TUI or desktop GUI against the running server
./bin/iwq-tui --url http://127.0.0.1:8796
./bin/iwq-gui --url http://127.0.0.1:8796
```

## Documentation

- [SPEC.md](SPEC.md) — Part 1 Detailed Build Specification
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Internal layers, concurrency model, security guards
- [docs/DATA_MODEL.md](docs/DATA_MODEL.md) — SQLite DDL, indexes, state transitions
- [docs/TEMPORAL_ADAPTER.md](docs/TEMPORAL_ADAPTER.md) — Phase 2 Temporal `IdeaWorkflow` + Saga specification
- [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) — Installation and CLI/Web/TUI/GUI/HTTP/MCP examples
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — Version history
- [docs/CHECKPOINT.md](docs/CHECKPOINT.md) — Baseline checkpoint
- [AGENTS.md](AGENTS.md) — Agent constraints and verify commands
