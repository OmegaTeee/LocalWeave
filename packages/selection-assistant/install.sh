#!/usr/bin/env zsh
# Build SelectionDaemon.app, install config + launchd agent.
# After install: grant Accessibility to ~/Applications/SelectionDaemon.app
# (System Settings -> Privacy & Security -> Accessibility).
set -euo pipefail

cd "${0:A:h}"
APP_DEST="${HOME}/Applications/SelectionDaemon.app"
CFG_DIR="${HOME}/.config/selection-daemon"

echo "==> swift build -c release"
swift build -c release

echo "==> assembling ${APP_DEST}"
rm -rf "${APP_DEST}"
mkdir -p "${APP_DEST}/Contents/MacOS" "${APP_DEST}/Contents/Resources"
cp ".build/release/SelectionDaemon" "${APP_DEST}/Contents/MacOS/SelectionDaemon"
cat > "${APP_DEST}/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>SelectionDaemon</string>
    <key>CFBundleIdentifier</key>
    <string>com.localweave.selectiondaemon</string>
    <key>CFBundleVersion</key>
    <string>1.0.0</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0.0</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
PLIST
# NOTE: ad-hoc signing with a designated requirement pinned to the bundle
# identifier. macOS ties TCC grants (Accessibility/Input Monitoring) to the
# designated requirement; pinning it to the identifier (instead of the
# per-build CDHash) means future rebuilds keep existing grants. If capture
# ever silently stops, remove + re-add the app in Privacy & Security.
codesign -s - --force --requirements '=designated => identifier "com.localweave.selectiondaemon"' "${APP_DEST}" >/dev/null 2>&1 || true

echo "==> config ${CFG_DIR}/actions.json"
mkdir -p "${CFG_DIR}"
if [[ ! -f "${CFG_DIR}/actions.json" ]]; then
  cp actions.default.json "${CFG_DIR}/actions.json"
  echo "    (seeded from actions.default.json)"
else
  echo "    (kept existing)"
fi

echo "==> launchd agent"
cp launchd/com.localweave.selectiondaemon.plist "${HOME}/Library/LaunchAgents/"
launchctl bootout "gui/$(id -u)/com.localweave.selectiondaemon" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${HOME}/Library/LaunchAgents/com.localweave.selectiondaemon.plist"
echo "done. Grant Accessibility to SelectionDaemon.app, then select text anywhere."
