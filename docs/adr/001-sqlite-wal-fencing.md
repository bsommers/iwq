# ADR-001: SQLite WAL + `BEGIN IMMEDIATE` + Monotonic `lease_epoch`

- **Status**: Accepted
- **Date**: 2026-12-19

## Decision

Use SQLite in `WAL` mode with `BEGIN IMMEDIATE` transactions and an integer `lease_epoch` column incremented on every `claim`. All `heartbeat`, `complete`, and `fail` calls verify `(lease_owner, lease_epoch)` and raise `FencingError` on mismatch.

## Rationale

Provides `SELECT FOR UPDATE`-equivalent mutual exclusion in a single file with zero daemon dependencies, mirroring `mads` (`~/src/meso/mads`), while preventing stale-worker split-brain overwrites.
