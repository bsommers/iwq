# AGENTS.md — iwq

Repository guidance for AI coding agents working in `iwq` (`https://github.com/bsommers/iwq`).

## Scope

Part 1 of the Idea Work Queue system (master spec in `../iwq-umbrella/SPEC.md`). Owns durable queue state, atomic leases, `lease_epoch` fencing, CLI (`bin/iwq`), loopback HTTP (`bin/iwq-httpd` `:8796`), and MCP (`bin/iwq-mcp`).

## Constraints

1. Keep `iwq` core strictly Python 3.11+ standard-library-only (`dependencies = []`).
2. Never bind `iwq-httpd` to non-loopback addresses or weaken `Host`/`Sec-Fetch-Site` checks.
3. Preserve all `BEGIN IMMEDIATE` fencing checks on `heartbeat`, `complete`, and `fail`.
4. Run `./scripts/verify.sh` locally and verify 100% pass before committing or pushing.
5. Keep `docs/CHANGELOG.md` updated with behavioral changes.
