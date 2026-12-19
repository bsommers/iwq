# ADR-002: Temporal `IdeaWorkflow` Activity & Signal Model

- **Status**: Accepted (Phase 2 Contract)
- **Date**: 2026-12-19

## Decision

Isolate Temporal integration behind `QueueBackend` (`src/iwq/backends/temporal_backend.py`) defining `IdeaWorkflow` with six coarse activities (`EnrichIdea`, `SpecGate`, `ProvisionWorkspace`, `DispatchWorker`, `VerifyGate`, `ShipApproval`) and four signals (`approve_ship`, `pause_execution`, `resume_execution`, `cancel_idea`).

## Rationale

Keeps v0.1.0 offline-capable and dependency-free while guaranteeing Phase 2 Temporal adoption preserves all CLI, HTTP, and MCP contracts.
