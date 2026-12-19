# Getting Started — `iwq`

## Prerequisites

- Python 3.11+ (stdlib only, `dependencies = []`, zero npm or pip runtime dependencies)

## Entrypoints & Scripts

- `iwq` / `./bin/iwq` — Unified CLI (supports `--db` for local SQLite or `--url` / `$IWQ_URL` for `iwq-httpd`)
- `iwq-httpd` / `./bin/iwq-httpd` — Loopback HTTP REST, Web UI, SSE stream, and Streamable MCP server (`127.0.0.1:8796`)
- `iwq-mcp` / `./bin/iwq-mcp` — Stdio JSON-RPC 2.0 MCP server (10 `iwq_*` tools)
- `iwq-tui` / `./bin/iwq-tui` (or `./bin/iwq tui`) — Interactive stdlib `curses` TUI
- `iwq-gui` / `./bin/iwq-gui` (or `./bin/iwq gui`) — Native stdlib `tkinter`/`ttk` desktop GUI

## Basic CLI Workflow

```bash
# 1. Initialize database
./bin/iwq init --db /tmp/iwq-demo.db --json

# 2. Enqueue an idea (enqueue or quick add alias)
./bin/iwq add --db /tmp/iwq-demo.db \
  --title "JSON Diff CLI" \
  --spec "Build a CLI to diff two JSON files." \
  --priority 90 --profile darkos-cvm --json

# 3. Claim, heartbeat, and complete
./bin/iwq claim --db /tmp/iwq-demo.db --worker worker-1 --ttl 120 --json
./bin/iwq heartbeat <idea_id> --db /tmp/iwq-demo.db --worker worker-1 --epoch 1 --status building --json
./bin/iwq complete <idea_id> --db /tmp/iwq-demo.db --worker worker-1 --epoch 1 --result-json '{"verify_passed":true}' --json

# 4. Inspect audit trail
./bin/iwq show <idea_id> --db /tmp/iwq-demo.db --events --json
```

## Multi-Surface Idea Intake (`v0.2.0`)

### Capture via Editor, File, or Stdin

```bash
# Open $VISUAL / $EDITOR with Markdown frontmatter template
./bin/iwq capture --db /tmp/iwq-demo.db --editor

# Capture from a Markdown file or stdin (supports YAML-style --- frontmatter)
./bin/iwq capture --db /tmp/iwq-demo.db --file ./idea.md
printf -- "---\ntitle: Log Tailer\npriority: 80\nprofile: auto\n---\n\nBuild a log tailer.\n" | ./bin/iwq capture --db /tmp/iwq-demo.db
```

### Ingest & Watch Folder

```bash
# One-shot idempotent ingest of a file or directory of *.md files
./bin/iwq ingest ~/ideas --db /tmp/iwq-demo.db --json

# Watch directory for new or modified *.md files
./bin/iwq ingest ~/ideas --db /tmp/iwq-demo.db --watch --interval 2.0 --max-cycles 10
```

### HTTP Client Mode (`--url` / `$IWQ_URL`)

```bash
export IWQ_URL="http://127.0.0.1:8796"
./bin/iwq add --url http://127.0.0.1:8796 --title "Remote Idea" --spec "Submitted via HTTP." --json
./bin/iwq capture --file ./idea.md
```

### TUI & Desktop GUI

```bash
# Curses TUI (local SQLite or HTTP server)
./bin/iwq-tui --db /tmp/iwq-demo.db
./bin/iwq tui --url http://127.0.0.1:8796

# Native tkinter desktop GUI (with Open Web UI button)
./bin/iwq-gui --url http://127.0.0.1:8796
./bin/iwq gui --url http://127.0.0.1:8796 --web-url http://127.0.0.1:8796/
```

## HTTP, Web UI, SSE & MCP Server

```bash
./bin/iwq-httpd --db /tmp/iwq-demo.db --bind 127.0.0.1:8796
curl -sS http://127.0.0.1:8796/health

# Web UI routes (served with X-Content-Type-Options: nosniff and Content-Security-Policy: default-src 'self')
#   GET /
#   GET /ui/app.css
#   GET /ui/app.js

# Live SSE event stream (supports since, max_events, timeout query params)
curl -sS -N "http://127.0.0.1:8796/v1/events/stream?since=0&max_events=5&timeout=5"
```

See [SPEC.md](../SPEC.md) and [ARCHITECTURE.md](ARCHITECTURE.md) for protocol, security guards, and MCP tool schemas (including `iwq_cancel`).
