#!/bin/bash
# Restart the launchd-managed llama.cpp router (picks up presets.ini and
# staging-dir changes; drops all loaded model instances).
set -u
ROUTER_URL="${LLAMA_ROUTER_URL:-http://127.0.0.1:9180}"
LABEL="com.localweave.llama-router"

launchctl kickstart -k "gui/$(id -u)/$LABEL"
echo "restarting $LABEL, waiting for $ROUTER_URL ..."
for _ in $(seq 1 30); do
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$ROUTER_URL/v1/models" 2>/dev/null)"
  if [ "$code" = "200" ]; then
    echo "router back up"
    exit 0
  fi
  sleep 1
done
echo "router did not come back within 30s; check ~/.llama-router/logs/llama-router.log" >&2
exit 1
