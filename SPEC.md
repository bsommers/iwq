# Part 1 Detailed Build Specification — `iwq` (Idea Work Queue)

- **Version**: `0.1.0`
- **Repository**: `https://github.com/bsommers/iwq`
- **Role**: Part 1 of the two-part Idea Work Queue architecture defined in `../iwq-umbrella/SPEC.md`

---

## 1. Purpose & Responsibility Boundary

`iwq` owns the **durable state, leasing, fencing, and audit ledger** for queued software project ideas. It does **not** spawn terminal panes, provision VMs, or run coding agents — those execution concerns live strictly in Part 2 (`dispatcher` / `iwq-dispatcher`).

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
   - `SQLiteQueueBackend` (`sqlite_backend.py`) — active `v0.1.0` implementation.
   - `TemporalQueueBackend` (`temporal_backend.py`) — Phase 2 durable workflow contract (`TemporalConfig`, `IdeaWorkflow`, `NotConfiguredError` when `temporalio` / server is absent).
4. **Loopback HTTP + MCP (`src/iwq/httpd.py`, `src/iwq/mcp_server.py`)**:
   - Default bind `127.0.0.1:8796` validated via `validate_loopback_bind`.
   - Rejects non-loopback `Host` headers and cross-site `Sec-Fetch-Site` headers (`403 Forbidden`).
   - REST routes under `/health`, `/v1/ideas*`, `/v1/reap`, plus `/mcp` JSON-RPC 2.0 and `iwq-mcp` stdio.
5. **CLI (`src/iwq/cli.py`, `bin/iwq`)**:
   - `init`, `enqueue`, `list`, `show`, `claim`, `heartbeat`, `complete`, `fail`, `cancel`, `reap-expired`, `events`, `doctor`, `serve`.

## 3. Acceptance & Verification Gates

- `tests/smoke/test_cli_smoke.py`: Exercises real CLI subprocess execution (`init`, `enqueue`, `claim`, `heartbeat`, `complete`, `events`, `doctor`).
- `tests/unit/test_store_fencing.py`: Verifies idempotency deduplication, priority/FIFO ordering, stale `lease_epoch` rejection, worker mismatch rejection, retry -> `pending` -> `dead_letter` exhaustion, `reap_expired`, cancellation, and multi-threaded concurrent claim mutual exclusion.
- `tests/unit/test_mcp_and_backends.py`: Verifies MCP `initialize`, `tools/list`, `tools/call`, loopback bind rejection of `0.0.0.0`, and `TemporalQueueBackend` `NotConfiguredError`.
- `tests/integration/test_http_lifecycle.py`: Boots live ephemeral `iwq-httpd`, runs full REST + `/mcp` lifecycle over HTTP, verifies `409 Conflict` on stale epoch and `403 Forbidden` on spoofed `Host`.
