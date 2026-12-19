# Changelog

All notable changes to `iwq` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-19

### Added
- Shared multi-surface intake facade (`src/iwq/intake.py`): `IntakeClient` (local SQLite or `--url` / `$IWQ_URL` HTTP client), `parse_idea_markdown` (`---` frontmatter + Markdown body), `ingest_path` / `watch_ingest` (`interval`, `max_cycles`), and `open_in_editor` (`$VISUAL`/`$EDITOR` via `argv`).
- CLI intake & interactive subcommands: `add`, `capture` (`--editor`, `--file`, stdin), `ingest` (`--watch`, `--interval`, `--max-cycles`), `tui`, `gui` (`--web-url`), plus `--url` / `$IWQ_URL` HTTP routing.
- Embedded zero-dependency Web UI (`src/iwq/web_ui.py`) served by `iwq-httpd` at `GET /`, `GET /ui/app.css`, and `GET /ui/app.js` with `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'self'`.
- Live Server-Sent Events stream at `GET /v1/events/stream` supporting `since`, `max_events`, and `timeout` query parameters.
- Interactive stdlib `curses` TUI (`src/iwq/tui.py`, `iwq-tui`, `bin/iwq-tui`) with headless `TuiController`.
- Native stdlib `tkinter`/`ttk` desktop GUI (`src/iwq/gui.py`, `iwq-gui`, `bin/iwq-gui`) with headless `GuiViewModel` and `--web-url` launcher.
- `iwq_cancel` MCP tool in `src/iwq/mcp_server.py` (now 10 `iwq_*` tools total).

## [0.1.0] - 2026-12-19

### Added
- Zero-dependency Python 3.11+ SQLite WAL queue store (`src/iwq/store.py`) with `BEGIN IMMEDIATE` atomic lease claiming, monotonic `lease_epoch` fencing, SHA-256 `idempotency_key` deduplication, `reap_expired`, and append-only `idea_events` audit log.
- Pluggable `QueueBackend` protocol (`SQLiteQueueBackend` + Phase 2 `TemporalQueueBackend` contract).
- CLI entrypoint (`bin/iwq`) supporting `init`, `enqueue`, `list`, `show`, `claim`, `heartbeat`, `complete`, `fail`, `cancel`, `reap-expired`, `events`, `doctor`, and `serve`.
- Loopback-only HTTP + Streamable MCP server (`bin/iwq-httpd` on `127.0.0.1:8796`) and stdio MCP server (`bin/iwq-mcp`) exposing 9 `iwq_*` tools.
- Hierarchical smoke, unit, and integration test suite plus `scripts/verify.sh`.
