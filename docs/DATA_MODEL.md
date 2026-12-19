# Data Model — `iwq`

## SQLite Tables

### `ideas`

| Column | Type | Constraints | Notes |
| --- | --- | --- | --- |
| `idea_id` | `TEXT` | `PRIMARY KEY` | Format `idea-YYYYMMDD-<8hex>` |
| `idempotency_key` | `TEXT` | `UNIQUE NOT NULL` | SHA-256 of normalized `(title, spec_markdown, repo_target)` or caller-supplied |
| `title` | `TEXT` | `NOT NULL` | 1..160 chars |
| `spec_markdown` | `TEXT` | `NOT NULL` | Prose or structured specification |
| `priority` | `INTEGER` | `NOT NULL DEFAULT 50` | `0..100` (higher claims first) |
| `status` | `TEXT` | `NOT NULL` | Enum of 10 states |
| `target_profile` | `TEXT` | `NOT NULL DEFAULT 'auto'` | Dispatch routing hint |
| `repo_target` | `TEXT` | `NOT NULL DEFAULT ''` | Optional target repo path/slug |
| `tags_json` | `TEXT` | `NOT NULL DEFAULT '[]'` | JSON string array |
| `capabilities_json` | `TEXT` | `NOT NULL DEFAULT '[]'` | JSON string array |
| `attempt` | `INTEGER` | `NOT NULL DEFAULT 0` | Incremented on `claim` |
| `max_attempts` | `INTEGER` | `NOT NULL DEFAULT 3` | Dead-letter threshold |
| `lease_owner` | `TEXT` | nullable | Active worker ID |
| `lease_epoch` | `INTEGER` | `NOT NULL DEFAULT 0` | Monotonic fencing token |
| `lease_expires_at` | `TEXT` | nullable | ISO-8601 UTC timestamp |
| `result_json` | `TEXT` | nullable | JSON result summary |
| `error_detail` | `TEXT` | nullable | Latest error summary |
| `created_at` | `TEXT` | `NOT NULL` | ISO-8601 UTC timestamp |
| `updated_at` | `TEXT` | `NOT NULL` | ISO-8601 UTC timestamp |

### `idea_events`

Append-only audit trail (`event_id AUTOINCREMENT`, `idea_id` FK, `event_type`, `actor`, `lease_epoch`, `payload_json`, `created_at`).

## Indexes

- `idx_ideas_status_priority` on `(status, priority DESC, created_at ASC)` for O(log N) priority claim lookup.
- `idx_ideas_lease_expires` on `(status, lease_expires_at)` for fast `reap_expired` sweeps.
- `idx_idea_events_idea_id` on `(idea_id, event_id ASC)` for per-idea audit reads.
