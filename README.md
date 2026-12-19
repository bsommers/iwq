# iwq — Idea Work Queue (Part 1)

Durable SQLite WAL idea work queue, CLI, loopback HTTP/MCP server (`127.0.0.1:8796`), and Temporal durable-execution adapter contract.

- **Status**: `v0.1.0` operational stdlib core
- **License**: Apache-2.0
- **Repository**: `https://github.com/bsommers/iwq`
- **Umbrella Spec**: [`../iwq-umbrella`](https://github.com/bsommers/iwq-umbrella)
- **Part 2 Dispatcher**: [`../dispatcher`](https://github.com/bsommers/iwq-dispatcher)

## Features

- **Zero-dependency Python 3.11+ stdlib core**: SQLite WAL (`PRAGMA journal_mode=WAL;`) with `BEGIN IMMEDIATE` atomic lease acquisition.
- **Monotonic Fencing Tokens (`lease_epoch`)**: Stale or split-brain workers cannot overwrite leases (`FencingError` / HTTP `409 Conflict`).
- **Idempotent Enqueue**: Deduplicates submissions via SHA-256 `idempotency_key`.
- **Append-Only Audit Ledger (`idea_events`)**: Every state transition, heartbeat, failure, reap, and cancellation is durably recorded.
- **Loopback HTTP + Streamable MCP (`iwq-httpd` / `iwq-mcp`)**: Exposes REST `/v1/ideas*` and JSON-RPC 2.0 MCP tools (`iwq_enqueue`, `iwq_claim`, `iwq_heartbeat`, `iwq_complete`, `iwq_fail`, `iwq_reap_expired`, `iwq_events`) with `Host` and `Sec-Fetch-Site` DNS-rebinding guards.
- **Pluggable Backend Contract**: `QueueBackend` supports `SQLiteQueueBackend` (`v0.1.0`) and `TemporalQueueBackend` (Phase 2 Temporal `IdeaWorkflow` adapter).

## Quickstart

```bash
# Run hierarchical verification suite (smoke, unit, integration)
./scripts/verify.sh

# Initialize queue DB and enqueue an idea
./bin/iwq init --db /tmp/iwq.db
./bin/iwq enqueue --db /tmp/iwq.db --title "Sample CLI" --spec "Build a CLI tool." --json

# Start loopback HTTP + MCP server on 127.0.0.1:8796
./bin/iwq-httpd --db /tmp/iwq.db --bind 127.0.0.1:8796
```

## Documentation

- [SPEC.md](SPEC.md) — Part 1 Detailed Build Specification
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Internal layers, concurrency model, security guards
- [docs/DATA_MODEL.md](docs/DATA_MODEL.md) — SQLite DDL, indexes, state transitions
- [docs/TEMPORAL_ADAPTER.md](docs/TEMPORAL_ADAPTER.md) — Phase 2 Temporal `IdeaWorkflow` + Saga specification
- [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) — Installation and CLI/HTTP/MCP examples
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — Version history
- [docs/CHECKPOINT.md](docs/CHECKPOINT.md) — Baseline checkpoint
- [AGENTS.md](AGENTS.md) — Agent constraints and verify commands
