#!/bin/bash
# Show llama.cpp router model statuses (loaded first).
# Env: LLAMA_ROUTER_URL (default http://127.0.0.1:9180)
set -u
ROUTER_URL="${LLAMA_ROUTER_URL:-http://127.0.0.1:9180}"

curl -s "$ROUTER_URL/models" | jq -r '
  .data as $d
  | "total: \($d | length)  loaded: \($d | map(select(.status.value=="loaded")) | length)",
    "---",
    ($d | sort_by(.status.value, .id)[] | "\(.status.value)\t\(.source // "?")\t\(.id)")'
