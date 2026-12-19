# Temporal Adapter Specification (Phase 2)

`src/iwq/backends/temporal_backend.py` defines `TemporalConfig` and `TemporalQueueBackend` matching `QueueBackend`.

## Workflow Mapping (`IdeaWorkflow`)

- **Workflow ID**: `idea_id` (naturally deduplicates via Temporal `WorkflowIdReusePolicy`).
- **Task Queue**: `iwq-ideas` (configurable via `TemporalConfig.task_queue`).
- **Activities**:
  1. `EnrichIdea` — query `dboot-mcp` / `coordinator` to populate `capabilities_required` and target repo context.
  2. `SpecGate` — verify `spec_markdown` completeness / ambiguity budget.
  3. `ProvisionWorkspace` — create `cvm` branch or `prov-vm` guest; register Saga compensation `DestroyWorkspace`.
  4. `DispatchWorker` — run `darkos` / `bilterm` / `mad` worker with `activity.heartbeat()` every `30s`.
  5. `VerifyGate` — run project `scripts/verify.sh` inside isolated sandbox.
  6. `ShipApproval` — pause via `approve_ship` Temporal Signal until human approval.
- **Signals**: `approve_ship`, `pause_execution`, `resume_execution`, `cancel_idea`.

## Local Temporal with SQLite Caveats

When running locally with `temporal server start-dev --db-filename ~/.local/share/iwq/temporal.db`, SQLite persistence is suitable for single-node development only. Production multi-worker deployments should target PostgreSQL-backed Temporal Server.
