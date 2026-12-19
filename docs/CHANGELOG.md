# Changelog

All notable changes to `iwq` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-19

### Added
- Zero-dependency Python 3.11+ SQLite WAL queue store (`src/iwq/store.py`) with `BEGIN IMMEDIATE` atomic lease claiming, monotonic `lease_epoch` fencing, SHA-256 `idempotency_key` deduplication, `reap_expired`, and append-only `idea_events` audit log.
- Pluggable `QueueBackend` protocol (`SQLiteQueueBackend` + Phase 2 `TemporalQueueBackend` contract).
- CLI entrypoint (`bin/iwq`) supporting `init`, `enqueue`, `list`, `show`, `claim`, `heartbeat`, `complete`, `fail`, `cancel`, `reap-expired`, `events`, `doctor`, and `serve`.
- Loopback-only HTTP + Streamable MCP server (`bin/iwq-httpd` on `127.0.0.1:8796`) and stdio MCP server (`bin/iwq-mcp`) exposing 9 `iwq_*` tools.
- Hierarchical smoke, unit, and integration test suite plus `scripts/verify.sh`.
