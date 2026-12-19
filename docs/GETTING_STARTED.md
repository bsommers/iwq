# Getting Started — `iwq`

## Prerequisites

- Python 3.11+ (stdlib only)

## Basic CLI Workflow

```bash
# 1. Initialize database
./bin/iwq init --db /tmp/iwq-demo.db --json

# 2. Enqueue an idea
./bin/iwq enqueue --db /tmp/iwq-demo.db \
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

## HTTP + MCP Server

```bash
./bin/iwq-httpd --db /tmp/iwq-demo.db --bind 127.0.0.1:8796
curl -sS http://127.0.0.1:8796/health
```
