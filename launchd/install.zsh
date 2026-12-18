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

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "bootstrapped $LABEL (auto-start at login, KeepAlive)"

# Verify the router answers on its configured port (default 9100)
for i in {1..30}; do
  if curl -s -m 3 http://127.0.0.1:9100/health >/dev/null 2>&1; then
    echo "healthy on http://127.0.0.1:9100"
    exit 0
  fi
  sleep 2
done
echo "router did not come up within 60s; check ~/.local/state/localweave/localweave.log" >&2
exit 1
