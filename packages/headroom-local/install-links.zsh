#!/bin/zsh
# Render + load the com.localweave.headroom LaunchAgent: a headroom proxy on
# 9170 in front of the llama.cpp router on 9180, for agent/code traffic.
# Unlike `headroom install`, this edits no shell start-up files and stores
# no keys: the plist only runs run-headroom.zsh from this repo copy.
#
#   install-links.zsh [--reload] [--no-load]
#
# The service is (re)loaded only when it is not loaded yet or its rendered
# plist changed; --reload forces it, --no-load only renders. Flag changes in
# run-headroom.zsh need --reload (the plist does not change). After loading,
# waits up to 60s for /readyz.
#
# Env: HEADROOM_BIN           headroom binary (default ~/.local/bin/headroom)
#      HEADROOM_LOCAL_PORT    listen port      (default 9170)
#      HEADROOM_UPSTREAM_URL  upstream router  (default http://127.0.0.1:9180; not
#                             LLAMA_ROUTER_URL, so a stale shell value is ignored)
#      Testing only: LOCALWEAVE_LABEL_PREFIX (default com.localweave)
set -euo pipefail

RELOAD=0 NO_LOAD=0
for arg in "$@"; do
  case "$arg" in
    --reload) RELOAD=1 ;;
    --no-load) NO_LOAD=1 ;;
    -h|--help) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) print -r -- "unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

SRC="${0:A:h}"
HEADROOM_BIN="${HEADROOM_BIN:-$HOME/.local/bin/headroom}"
PORT="${HEADROOM_LOCAL_PORT:-9170}"
ROUTER_URL="${HEADROOM_UPSTREAM_URL:-http://127.0.0.1:9180}"
PREFIX="${LOCALWEAVE_LABEL_PREFIX:-com.localweave}"
LABEL="$PREFIX.headroom"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

# Check before rendering, so a bad path never lands in the live plist.
if (( ! NO_LOAD )) && [[ ! -x "$HEADROOM_BIN" ]]; then
  echo "headroom not found at $HEADROOM_BIN (uv tool install headroom-ai, or set HEADROOM_BIN); nothing rendered or loaded" >&2
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/.local/state/localweave"

rendered="$(sed -e "s|\${HEADROOM_LOCAL_SRC}|$SRC|g" \
    -e "s|\${HEADROOM_BIN}|$HEADROOM_BIN|g" \
    -e "s|\${HEADROOM_LOCAL_PORT}|$PORT|g" \
    -e "s|\${HEADROOM_UPSTREAM_URL}|$ROUTER_URL|g" \
    -e "s|\${HOME}|$HOME|g" \
    -e "s|<string>com.localweave.headroom</string>|<string>$LABEL</string>|" \
    "$SRC/launchd/com.localweave.headroom.plist.template")"
CHANGED=1
if [[ -f "$PLIST" && "$(<"$PLIST")" == "$rendered" ]]; then
  CHANGED=0
  echo "rendered $PLIST (unchanged)"
else
  print -r -- "$rendered" > "$PLIST"
  echo "rendered $PLIST (changed)"
fi

if (( NO_LOAD )); then
  echo "--no-load: service not (re)loaded"
  exit 0
fi

reason=""
if (( RELOAD )); then reason="--reload"
elif ! launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then reason="not loaded"
elif (( CHANGED )); then reason="plist changed"
fi
if [[ -z "$reason" ]]; then
  echo "$LABEL: loaded and unchanged; left running"
  exit 0
fi

echo "$LABEL: reloading ($reason)"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
# bootstrap can race a slow shutdown (I/O error) — retry
for try in 1 2 3 4 5; do
  launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null && break
  sleep 3
  (( try == 5 )) && launchctl bootstrap "$DOMAIN" "$PLIST"
done

# headroom loads its ONNX/tree-sitter models at start-up: allow 60s
for _ in {1..30}; do
  if [[ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 "http://127.0.0.1:$PORT/readyz" 2>/dev/null)" == 200 ]]; then
    echo "headroom healthy on http://127.0.0.1:$PORT (upstream $ROUTER_URL)"
    exit 0
  fi
  sleep 2
done
echo "headroom did not answer http://127.0.0.1:$PORT/readyz within 60s; check ~/.local/state/localweave/headroom.log" >&2
exit 1
