#!/bin/zsh
# Install runtime symlinks + LaunchAgent plists for the llama.cpp router
# from this repo copy. Canonical sources live in packages/llama-router/;
# ~/.llama-router/ keeps only runtime state (models/ staging, logs/, backups).
set -euo pipefail

SRC="${0:A:h}"
RUNTIME="$HOME/.llama-router"

mkdir -p "$RUNTIME/models" "$RUNTIME/logs" "$HOME/.local/bin" "$HOME/Library/LaunchAgents"

for f in load-model.sh unload-model.sh router-status.sh router-restart.sh model-aliases.inc README.md CHEAT-SHEET.md; do
  ln -sfn "$SRC/$f" "$RUNTIME/$f"
  echo "linked $RUNTIME/$f -> $SRC/$f"
done

# presets.ini is a template (${HOME} placeholders llama-server does not expand) — render it
rm -f "$RUNTIME/presets.ini"
sed "s|\${HOME}|$HOME|g" "$SRC/presets.ini" > "$RUNTIME/presets.ini"
echo "rendered $RUNTIME/presets.ini"

ln -sfn "$SRC/hf-link-models.py" "$HOME/.local/bin/hf-link-models.py"
ln -sfn "$SRC/load-model.sh" "$HOME/.local/bin/llama-load"
ln -sfn "$SRC/unload-model.sh" "$HOME/.local/bin/llama-unload"
ln -sfn "$SRC/router-status.sh" "$HOME/.local/bin/llama-status"
ln -sfn "$SRC/router-restart.sh" "$HOME/.local/bin/llama-restart"
echo "linked ~/.local/bin/{hf-link-models.py,llama-load,llama-unload,llama-status,llama-restart}"

LLAMA_BIN="${LLAMA_SERVER_BIN:-$HOME/llama.cpp/build/bin/llama-server}"
for p in com.localweave.llama-router com.localweave.hf-link-models; do
  sed -e "s|\${LLAMA_SERVER_BIN:-/usr/local/bin/llama-server}|$LLAMA_BIN|g" \
      -e "s|\${HOME}|$HOME|g" \
      "$SRC/launchd/$p.plist.template" > "$HOME/Library/LaunchAgents/$p.plist"
  echo "rendered ~/Library/LaunchAgents/$p.plist"
done
echo "reload services with:"
echo "  launchctl bootout gui/\$(id -u)/com.localweave.llama-router; launchctl bootstrap gui/\$(id -u) ~/Library/LaunchAgents/com.localweave.llama-router.plist"
echo "  launchctl bootout gui/\$(id -u)/com.localweave.hf-link-models; launchctl bootstrap gui/\$(id -u) ~/Library/LaunchAgents/com.localweave.hf-link-models.plist"
