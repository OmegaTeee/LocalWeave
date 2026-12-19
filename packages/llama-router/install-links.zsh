#!/bin/zsh
# Install runtime symlinks + LaunchAgent plists for the llama.cpp router
# from this repo copy, then load the services. Canonical sources live in
# packages/llama-router/; ~/.llama-router/ keeps only runtime state
# (models/ staging, logs/, backups).
#
#   install-links.zsh [--reload] [--no-load]
#
# A service is (re)loaded only when it is not loaded yet, when its rendered
# plist changed, or (llama-router only) when presets.ini changed. Otherwise it
# is left running, so re-running this script does not drop loaded models.
# --reload forces a reload of both; --no-load only renders and links.
# After loading, waits up to 60s for llama-router to answer /v1/models.
#
# Env: LLAMA_SERVER_BIN  llama-server path (default ~/llama.cpp/build/bin/llama-server)
#      LLAMA_ROUTER_URL  health-check URL   (default http://127.0.0.1:9180)
#      Testing only: LOCALWEAVE_LABEL_PREFIX (default com.localweave),
#      LLAMA_INSTALL_SERVICES (default "llama-router hf-link-models")
set -euo pipefail

RELOAD=0 NO_LOAD=0
for arg in "$@"; do
  case "$arg" in
    --reload) RELOAD=1 ;;
    --no-load) NO_LOAD=1 ;;
    -h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) print -r -- "unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

SRC="${0:A:h}"
RUNTIME="$HOME/.llama-router"

mkdir -p "$RUNTIME/models" "$RUNTIME/logs" "$HOME/.local/bin" "$HOME/Library/LaunchAgents"

for f in load-model.sh unload-model.sh router-status.sh router-restart.sh model-aliases.inc README.md CHEAT-SHEET.md; do
  ln -sfn "$SRC/$f" "$RUNTIME/$f"
  echo "linked $RUNTIME/$f -> $SRC/$f"
done

# presets.ini is a template (${HOME} placeholders llama-server does not expand) — render it
PRESETS_CHANGED=0
_ini_new="$(sed "s|\${HOME}|$HOME|g" "$SRC/presets.ini")"
if [[ -L "$RUNTIME/presets.ini" || ! -f "$RUNTIME/presets.ini" ]] \
   || [[ "$(<"$RUNTIME/presets.ini")" != "$_ini_new" ]]; then
  PRESETS_CHANGED=1
fi
rm -f "$RUNTIME/presets.ini"
print -r -- "$_ini_new" > "$RUNTIME/presets.ini"
echo "rendered $RUNTIME/presets.ini$( (( PRESETS_CHANGED )) && echo ' (changed)')"

ln -sfn "$SRC/hf-link-models.py" "$HOME/.local/bin/hf-link-models.py"
ln -sfn "$SRC/load-model.sh" "$HOME/.local/bin/llama-load"
ln -sfn "$SRC/unload-model.sh" "$HOME/.local/bin/llama-unload"
ln -sfn "$SRC/router-status.sh" "$HOME/.local/bin/llama-status"
ln -sfn "$SRC/router-restart.sh" "$HOME/.local/bin/llama-restart"
echo "linked ~/.local/bin/{hf-link-models.py,llama-load,llama-unload,llama-status,llama-restart}"

LLAMA_BIN="${LLAMA_SERVER_BIN:-$HOME/llama.cpp/build/bin/llama-server}"
PREFIX="${LOCALWEAVE_LABEL_PREFIX:-com.localweave}"
SERVICES=(${=LLAMA_INSTALL_SERVICES:-llama-router hf-link-models})
ROUTER_URL="${LLAMA_ROUTER_URL:-http://127.0.0.1:9180}"
DOMAIN="gui/$(id -u)"
typeset -A PLIST_CHANGED

# Check before rendering, so a bad path never lands in the live plist.
if (( ${SERVICES[(Ie)llama-router]} )) && (( ! NO_LOAD )) && [[ ! -x "$LLAMA_BIN" ]]; then
  echo "llama-server not found at $LLAMA_BIN (set LLAMA_SERVER_BIN); nothing rendered or loaded" >&2
  exit 1
fi

for svc in $SERVICES; do
  label="$PREFIX.$svc"
  plist="$HOME/Library/LaunchAgents/$label.plist"
  rendered="$(sed -e "s|\${LLAMA_SERVER_BIN:-/usr/local/bin/llama-server}|$LLAMA_BIN|g" \
      -e "s|\${HOME}|$HOME|g" \
      -e "s|<string>com.localweave.$svc</string>|<string>$label</string>|" \
      "$SRC/launchd/com.localweave.$svc.plist.template")"
  if [[ -f "$plist" && "$(<"$plist")" == "$rendered" ]]; then
    PLIST_CHANGED[$svc]=0
    echo "rendered $plist (unchanged)"
  else
    PLIST_CHANGED[$svc]=1
    print -r -- "$rendered" > "$plist"
    echo "rendered $plist (changed)"
  fi
done

if (( NO_LOAD )); then
  echo "--no-load: services not (re)loaded"
  exit 0
fi

loaded() { launchctl print "$DOMAIN/$1" >/dev/null 2>&1; }

# bootout + bootstrap; bootstrap can race a slow shutdown (I/O error) — retry
reload_service() {
  local label="$1" plist="$2" try
  launchctl bootout "$DOMAIN/$label" 2>/dev/null || true
  for try in 1 2 3 4 5; do
    launchctl bootstrap "$DOMAIN" "$plist" 2>/dev/null && return 0
    sleep 3
  done
  launchctl bootstrap "$DOMAIN" "$plist"   # last try, error visible
}

ROUTER_RELOADED=0
for svc in $SERVICES; do
  label="$PREFIX.$svc"
  plist="$HOME/Library/LaunchAgents/$label.plist"
  reason=""
  if (( RELOAD )); then reason="--reload"
  elif ! loaded "$label"; then reason="not loaded"
  elif (( PLIST_CHANGED[$svc] )); then reason="plist changed"
  elif [[ "$svc" == llama-router ]] && (( PRESETS_CHANGED )); then reason="presets.ini changed"
  fi
  if [[ -z "$reason" ]]; then
    echo "$label: loaded and unchanged; left running"
    continue
  fi
  echo "$label: reloading ($reason)"
  reload_service "$label" "$plist"
  [[ "$svc" == llama-router ]] && ROUTER_RELOADED=1
done

if (( ROUTER_RELOADED )); then
  for _ in {1..30}; do
    if [[ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 "$ROUTER_URL/v1/models" 2>/dev/null)" == 200 ]]; then
      echo "llama-router healthy on $ROUTER_URL"
      exit 0
    fi
    sleep 2
  done
  echo "llama-router did not answer $ROUTER_URL/v1/models within 60s; check $RUNTIME/logs/llama-router.log" >&2
  exit 1
fi
