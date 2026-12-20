#!/bin/zsh
# Run the LocalWeave headroom proxy in the foreground: OpenAI-compatible
# endpoint on 9170 that compresses agent/tool traffic before forwarding to
# the llama.cpp router on 9180. launchd runs this via
# com.localweave.headroom; run it by hand to debug (Ctrl-C to stop).
#
#   run-headroom.zsh [extra headroom proxy flags...]
#
# Flags (see README.md for why each is set):
#   --mode token               compress the latest tool results (tested: -38%
#                              on large JSON); `cache` mode compressed nothing
#   --disable-kompress-openai  no ML rewriting of prose
#   --code-aware               AST-based code compression (tree-sitter)
#   --no-rate-limit            default 60 rpm would throttle agent loops
#   --request-timeout-seconds  128k-token prefill at ~480 tok/s takes minutes
#
# Env: HEADROOM_BIN            headroom binary (default ~/.local/bin/headroom)
#      HEADROOM_LOCAL_PORT     listen port      (default 9170)
#      HEADROOM_UPSTREAM_URL   upstream router  (default http://127.0.0.1:9180)
set -euo pipefail

HEADROOM_BIN="${HEADROOM_BIN:-$HOME/.local/bin/headroom}"
PORT="${HEADROOM_LOCAL_PORT:-9170}"
UPSTREAM="${HEADROOM_UPSTREAM_URL:-http://127.0.0.1:9180}"
UPSTREAM="${UPSTREAM%/}"
UPSTREAM="${UPSTREAM%/v1}"

if [[ ! -x "$HEADROOM_BIN" ]]; then
  echo "headroom not found at $HEADROOM_BIN (uv tool install headroom-ai, or set HEADROOM_BIN)" >&2
  exit 1
fi

exec "$HEADROOM_BIN" proxy \
  --host 127.0.0.1 \
  --port "$PORT" \
  --openai-api-url "$UPSTREAM/v1" \
  --provider-name llama-router \
  --mode token \
  --disable-kompress-openai \
  --code-aware \
  --no-rate-limit \
  --request-timeout-seconds 1800 \
  --no-telemetry \
  --no-subscription-tracking \
  --no-learn \
  "$@"
