#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="$ROOT_DIR/target/verify"
mkdir -p "$OUT_DIR"

QUICK=0
if [[ "${1:-}" == "--quick" ]]; then
  QUICK=1
fi

SUMMARY="$OUT_DIR/summary.tsv"
REPORT="$OUT_DIR/report.md"
printf "stage\tstatus\tdetails\n" > "$SUMMARY"

run_stage() {
  local name="$1"
  shift
  local log="$OUT_DIR/${name}.log"
  if "$@" >"$log" 2>&1; then
    printf "%s\tPASS\t%s\n" "$name" "ok" >> "$SUMMARY"
  else
    printf "%s\tFAIL\tsee %s\n" "$name" "$log" >> "$SUMMARY"
    cat "$log" >&2
    return 1
  fi
}

cd "$ROOT_DIR"
run_stage "smoke" python3 -m unittest discover -s tests/smoke -t . -v
run_stage "unit" python3 -m unittest discover -s tests/unit -t . -v
if [[ "$QUICK" -eq 0 ]]; then
  run_stage "integration" python3 -m unittest discover -s tests/integration -t . -v
fi

{
  echo "# Verification Report — iwq"
  echo ""
  echo "| Stage | Status | Details |"
  echo "| --- | --- | --- |"
  tail -n +2 "$SUMMARY" | awk -F'\t' '{printf "| %s | %s | %s |\n", $1, $2, $3}'
} > "$REPORT"

cat "$REPORT"
