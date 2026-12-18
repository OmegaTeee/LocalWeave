#!/bin/bash
# Unload a model from the llama.cpp router by alias or preset id.
# Usage: unload-model.sh <alias|preset-id>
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
  exit 2
fi

MODEL="$(resolve_model_id "$1")"
echo "unloading $MODEL via $ROUTER_URL ..."
resp="$(curl -s -X POST "$ROUTER_URL/models/unload" \
  -H 'Content-Type: application/json' \
  -d "{\"model\": \"$MODEL\"}")"
echo "$resp" | head -c 300; echo
case "$resp" in
  *'"success":true'*) ;;
  *) echo "unload request rejected for $MODEL" >&2; exit 1 ;;
esac

for _ in $(seq 1 15); do
  st="$(curl -s "$ROUTER_URL/models" | jq -r --arg m "$MODEL" '.data[] | select(.id==$m or ((.aliases // []) | index($m))) | .status.value' 2>/dev/null)"
  if [ -z "$st" ]; then
    echo "error: $MODEL not found in router model list" >&2
    exit 1
  fi
  if [ "$st" = "unloaded" ]; then
    echo "unloaded: $MODEL"
    exit 0
  fi
  sleep 2
done

echo "timed out waiting for $MODEL to unload (last status: ${st:-unknown})" >&2
exit 1
