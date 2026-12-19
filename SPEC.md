# Part 1 Detailed Build Specification — `iwq` (Idea Work Queue)

- **Version**: `0.2.0`
- **Runtime**: Python 3.11+ standard-library-only (`dependencies = []`, zero npm/pip runtime deps)
- **Repository**: `https://github.com/bsommers/iwq`
- **Role**: Part 1 of the two-part Idea Work Queue architecture defined in `../iwq-umbrella/SPEC.md`

---

## 1. Purpose & Responsibility Boundary

`iwq` owns the **durable state, leasing, fencing, audit ledger, and multi-surface idea intake** for queued software project ideas. It does **not** spawn terminal panes, provision VMs, or run coding agents — those execution concerns live strictly in Part 2 (`dispatcher` / `iwq-dispatcher`).

## 2. Core Components

1. **Models (`src/iwq/models.py`)**:
   - `IdeaStatus`: `pending | leased | planning | building | verifying | awaiting_approval | completed | failed | dead_letter | cancelled`.
   - `IdeaItem`, `LeaseClaim`, `IdeaEvent`.
   - Typed errors: `IwqError`, `NotFoundError`, `FencingError`, `ValidationError`, `NotConfiguredError`.
   - Deterministic `compute_idempotency_key(title, spec_markdown, repo_target)` using SHA-256.
2. **SQLite WAL Store (`src/iwq/store.py`)**:
   - Configured with `journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`.
   - `BEGIN IMMEDIATE` transaction wrapping for `enqueue`, `claim`, `heartbeat`, `complete`, `fail`, `cancel`, and `reap_expired`.
   - Strict fencing validation (`_assert_lease`) requiring active lease state, exact `lease_owner == worker_id`, and exact `lease_epoch`.
3. **Backend Abstraction (`src/iwq/backends/`)**:
   - `QueueBackend` protocol (`base.py`).
   - `SQLiteQueueBackend` (`sqlite_backend.py`) — active `v0.2.0` implementation.
   - `TemporalQueueBackend` (`temporal_backend.py`) — Phase 2 durable workflow contract (`TemporalConfig`, `IdeaWorkflow`, `NotConfiguredError` when `temporalio` / server is absent).
4. **Shared Intake Facade (`src/iwq/intake.py`)**:
   - `IntakeClient`: unified queue client supporting local SQLite (`db_path`) or loopback HTTP (`base_url` / `--url` / `$IWQ_URL`).
   - `parse_idea_markdown`: parses optional `---` frontmatter (`title`, `priority`, `profile`/`target_profile`, `repo`/`repo_target`, `tags`, `caps`/`capabilities_required`, `max_attempts`, `idempotency_key`) and Markdown body.
   - `ingest_path` and `watch_ingest` (`interval`, `max_cycles`): idempotent Markdown file/folder ingestion and polling watcher.
   - `open_in_editor`: invokes `$VISUAL`/`$EDITOR` safely via `argv` (no `shell=True`).
5. **Loopback HTTP + Web UI + SSE + MCP (`src/iwq/httpd.py`, `src/iwq/web_ui.py`, `src/iwq/mcp_server.py`)**:
   - Default bind `127.0.0.1:8796` validated via `validate_loopback_bind`.
   - Rejects non-loopback `Host` headers and cross-site `Sec-Fetch-Site` headers (`403 Forbidden`).
   - **Web UI routes**: `GET /` (HTML), `GET /ui/app.css` (CSS), `GET /ui/app.js` (JS), each served with `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, and `Content-Security-Policy: default-src 'self'`.
   - **SSE stream**: `GET /v1/events/stream` (`Content-Type: text/event-stream`, `X-Content-Type-Options: nosniff`) with query params `since` (event ID cursor), `max_events` (bounded frame count), and `timeout` (seconds).
   - **REST + MCP**: `/health`, `/healthz`, `/v1/ideas*`, `/v1/reap`, `/mcp` JSON-RPC 2.0, and `iwq-mcp` stdio exposing 10 `iwq_*` tools (`iwq_enqueue`, `iwq_list`, `iwq_show`, `iwq_claim`, `iwq_heartbeat`, `iwq_complete`, `iwq_fail`, `iwq_reap_expired`, `iwq_events`, `iwq_cancel`).
6. **Interactive Surfaces (`src/iwq/tui.py`, `src/iwq/gui.py`)**:
   - **Curses TUI** (`iwq tui`, `iwq-tui`, `bin/iwq-tui`): headless `TuiController` + interactive `curses` UI supporting status filters, search, quick-add, `$VISUAL`/`$EDITOR` capture, cancel, and reap.
   - **Desktop GUI** (`iwq gui`, `iwq-gui`, `bin/iwq-gui`): headless `GuiViewModel` + native `tkinter`/`ttk` UI with queue filtering, Markdown capture form, audit inspector, and `--web-url` Web UI launcher.
7. **CLI (`src/iwq/cli.py`, `bin/iwq`)**:
   - Core queue commands: `init`, `enqueue`, `list`, `show`, `claim`, `heartbeat`, `complete`, `fail`, `cancel`, `reap-expired`, `events`, `doctor`, `serve`.
   - Intake & UI commands: `add`, `capture` (`--editor`, `--file`, stdin), `ingest` (`--watch`, `--interval`, `--max-cycles`), `tui`, `gui` (`--web-url`), plus `--url` / `$IWQ_URL` support.

## 3. Acceptance & Verification Gates

- `tests/smoke/test_cli_smoke.py`: Exercises real CLI subprocess execution (`init`, `enqueue`, `claim`, `heartbeat`, `complete`, `events`, `doctor`).
- `tests/unit/test_store_fencing.py`: Verifies idempotency deduplication, priority/FIFO ordering, stale `lease_epoch` rejection, worker mismatch rejection, retry -> `pending` -> `dead_letter` exhaustion, `reap_expired`, cancellation, and multi-threaded concurrent claim mutual exclusion.
- `tests/unit/test_mcp_and_backends.py`: Verifies MCP `initialize`, `tools/list`, `tools/call` (including `iwq_cancel`), loopback bind rejection of `0.0.0.0`, and `TemporalQueueBackend` `NotConfiguredError`.
- `tests/integration/test_http_lifecycle.py`: Boots live ephemeral `iwq-httpd`, runs full REST + `/mcp` + Web UI + SSE lifecycle over HTTP, verifies `409 Conflict` on stale epoch and `403 Forbidden` on spoofed `Host`.
- See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/DATA_MODEL.md](docs/DATA_MODEL.md), and [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) for architecture, DDL, and usage examples.
