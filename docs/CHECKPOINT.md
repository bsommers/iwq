# Checkpoint — `iwq` (`v0.2.0`)

- **Repository**: `https://github.com/bsommers/iwq`
- **Status**: `v0.2.0` SQLite WAL + multi-surface intake (CLI `add`/`capture`/`ingest`, Web UI + SSE, `iwq-tui`, `iwq-gui`, `iwq-httpd`, `iwq-mcp` with `iwq_cancel`) complete
- **Runtime**: Python 3.11+ stdlib-only (`dependencies = []`, zero npm/pip runtime deps)
- **Verify Command**: `./scripts/verify.sh`
- **Docs**: [SPEC.md](../SPEC.md), [GETTING_STARTED.md](GETTING_STARTED.md), [CHANGELOG.md](CHANGELOG.md)
- **Next Phase**: Implement live `temporalio` activity workers behind `TemporalQueueBackend` when a Temporal server is provisioned.
