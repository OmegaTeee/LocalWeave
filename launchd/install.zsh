#!/bin/zsh
# Install + load the LocalWeave core router launchd service.
# Renders com.localweave.router.plist from the template in this directory
# (${HOME} placeholders are expanded at install time).
# Expects the deploy tree (with .venv) at ~/.local/share/localweave.
set -euo pipefail

SRC="${0:A:h}"
LABEL="com.localweave.router"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/.local/state/localweave"

sed "s|\${HOME}|$HOME|g" "$SRC/$LABEL.plist.template" > "$PLIST"
echo "rendered $PLIST"

# Log rotation via newsyslog: render, install to /etc/newsyslog.d if we can
NEWSYSLOG_RENDERED="$HOME/.local/state/localweave/newsyslog.d/com.localweave.conf"
mkdir -p "$(dirname "$NEWSYSLOG_RENDERED")"
sed -e "s|\${HOME}|$HOME|g" -e "s|\${USER}|$USER|g" "$SRC/newsyslog.conf.template" > "$NEWSYSLOG_RENDERED"
echo "rendered $NEWSYSLOG_RENDERED"
if sudo -n true 2>/dev/null; then
  sudo install -m 644 "$NEWSYSLOG_RENDERED" /etc/newsyslog.d/com.localweave.conf
  echo "installed /etc/newsyslog.d/com.localweave.conf"
else
  echo "newsyslog config needs one-time sudo install:"
  echo "  sudo install -m 644 $NEWSYSLOG_RENDERED /etc/newsyslog.d/com.localweave.conf"
fi

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
# Supervisor shutdown is slow (~seconds); bootstrap can race it (I/O error) — retry
for _try in 1 2 3 4 5; do
  if launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null; then
    break
  fi
  sleep 3
  if [[ "$_try" == 5 ]]; then
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
  fi
done
echo "bootstrapped $LABEL (auto-start at login, KeepAlive)"

# Verify the router answers on its configured port (from deploy .env, default 9100)
PORT=9100
ENV_FILE="$HOME/.local/share/localweave/.env"
if [[ -f "$ENV_FILE" ]]; then
  _p=$( { grep -E '^PORT=' "$ENV_FILE" | tail -n 1 | cut -d= -f2-; } || true )
  [[ "$_p" =~ ^[0-9]+$ ]] && PORT="$_p"
fi
for i in {1..30}; do
  if curl -s -m 3 "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
    echo "healthy on http://127.0.0.1:${PORT}"
    exit 0
  fi
  sleep 2
done
echo "router did not come up within 60s; check ~/.local/state/localweave/localweave.log" >&2
exit 1
