# Checkpoint — `iwq` (`v0.2.1`)

- **Repository**: `https://github.com/bsommers/iwq`
- **Status**: `v0.2.1` (`d7b434b`) — SQLite WAL + multi-surface intake (CLI `add`/`capture`/`ingest`, Web UI + SSE, `iwq-tui`, `iwq-gui`, `iwq-httpd`, `iwq-mcp` with `iwq_cancel`), HydraDB `/v1/graphs/{graph_id}/query` batch projection + auth CLI, and live Temporal worker (`_temporal_sdk_defs.py`, `temporalio==1.38.0` in `iwq/.venv`)
- **Runtime**: Python 3.11+ stdlib-only (`dependencies = []`, zero npm/pip runtime deps); optional `iwq[temporal]` in gitignored `iwq/.venv` (Python `3.13.7`)
- **Live Verification** (2026-12-23):
  - `temporal-dev.service` (`127.0.0.1:7233`, UI `127.0.0.1:8233`): `IdeaWorkflow` `awaiting_approval` → `approve_ship` → `completed` (`event_count: 9`)
  - `iwq-hydradb` (`127.0.0.1:8443`, `graph=default`, `cell=cell-0`): `projected: true`, `hydradb_batches: 8`, read-back `gql_status: "00000"`
  - `./scripts/verify.sh` + `47` unit tests (`-W error::ResourceWarning`): PASS
- **Verify Command**: `./scripts/verify.sh`
- **Docs**: [SPEC.md](../SPEC.md), [GETTING_STARTED.md](GETTING_STARTED.md), [TEMPORAL_ADAPTER.md](TEMPORAL_ADAPTER.md), [CHANGELOG.md](CHANGELOG.md)
- **Next Phase**: Optional follow-up — integrate HydraDB projection and Temporal worker into automated CI/soak pipeline.
