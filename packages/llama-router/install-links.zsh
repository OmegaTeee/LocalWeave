#!/bin/zsh
# Install runtime symlinks + LaunchAgent plists for the llama.cpp router
# from this repo copy. Canonical sources live in packages/llama-router/;
# ~/.llama-router/ keeps only runtime state (models/ staging, logs/, backups).
set -euo pipefail

SRC="${0:A:h}"
RUNTIME="$HOME/.llama-router"

mkdir -p "$RUNTIME/models" "$RUNTIME/logs" "$HOME/.local/bin" "$HOME/Library/LaunchAgents"

for f in presets.ini load-model.sh unload-model.sh router-status.sh router-restart.sh model-aliases.inc README.md CHEAT-SHEET.md; do
  ln -sfn "$SRC/$f" "$RUNTIME/$f"
  echo "linked $RUNTIME/$f -> $SRC/$f"
done

ln -sfn "$SRC/hf-link-models.py" "$HOME/.local/bin/hf-link-models.py"
ln -sfn "$SRC/load-model.sh" "$HOME/.local/bin/llama-load"
ln -sfn "$SRC/unload-model.sh" "$HOME/.local/bin/llama-unload"
ln -sfn "$SRC/router-status.sh" "$HOME/.local/bin/llama-status"
ln -sfn "$SRC/router-restart.sh" "$HOME/.local/bin/llama-restart"
echo "linked ~/.local/bin/{hf-link-models.py,llama-load,llama-unload,llama-status,llama-restart}"

cp "$SRC/launchd/com.localweave.llama-router.plist" "$HOME/Library/LaunchAgents/"
cp "$SRC/launchd/com.localweave.hf-link-models.plist" "$HOME/Library/LaunchAgents/"
echo "plists installed to ~/Library/LaunchAgents/"
echo "reload services with:"
echo "  launchctl bootout gui/\$(id -u)/com.localweave.llama-router; launchctl bootstrap gui/\$(id -u) ~/Library/LaunchAgents/com.localweave.llama-router.plist"
echo "  launchctl bootout gui/\$(id -u)/com.localweave.hf-link-models; launchctl bootstrap gui/\$(id -u) ~/Library/LaunchAgents/com.localweave.hf-link-models.plist"
