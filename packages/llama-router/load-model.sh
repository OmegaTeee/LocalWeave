#!/bin/bash
# Load a model in the llama.cpp router by alias or preset id.
# Usage: load-model.sh <alias|preset-id>     (aliases: qwopus ornith qwen4 lfm2 lfm26 daemon nemotron deepseek)
# Env:   LLAMA_ROUTER_URL (default http://127.0.0.1:9180)
set -u
SOURCE="${BASH_SOURCE[0]:-$0}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  case "$SOURCE" in /*) ;; *) SOURCE="$DIR/$SOURCE" ;; esac
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
# shellcheck source=model-aliases.inc
. "$SCRIPT_DIR/model-aliases.inc"
ROUTER_URL="${LLAMA_ROUTER_URL:-http://127.0.0.1:9180}"

if [ $# -lt 1 ]; then
  echo "usage: $0 <alias|preset-id>" >&2
  echo "presets:" >&2
  list_preset_ids | sed 's/^/  /' >&2
  exit 2
fi

MODEL="$(resolve_model_id "$1")"
SELECT='.data[] | select(.id==$m or ((.aliases // []) | index($m)))'
status_of() {
  curl -s "$ROUTER_URL/models" | jq -r --arg m "$MODEL" "$SELECT | .status.value" 2>/dev/null
}

echo "loading $MODEL via $ROUTER_URL ..."
resp="$(curl -s -X POST "$ROUTER_URL/models/load" \
  -H 'Content-Type: application/json' \
  -d "{\"model\": \"$MODEL\"}")"
echo "$resp" | head -c 300; echo
case "$resp" in
  *'"success":true'*) ;;
  *)
    if [ "$(status_of)" = "loaded" ]; then
      echo "already loaded: $MODEL"
      exit 0
    fi
    echo "load request rejected for $MODEL" >&2; exit 1 ;;
esac

for _ in $(seq 1 60); do
  st="$(status_of)"
  case "$st" in
    loaded)
      echo "loaded: $MODEL"
      curl -s "$ROUTER_URL/models" | jq -r --arg m "$MODEL" "$SELECT | \"args: \(.status.args)\""
      exit 0 ;;
    failed|error*)
      echo "load FAILED (status: $st) for $MODEL" >&2
      exit 1 ;;
  esac
  sleep 2
done

echo "timed out waiting for $MODEL (last status: ${st:-unknown})" >&2
exit 1
