#!/bin/bash
# Put a "Margin Mate" app in /Applications that opens Margin Mate from this
# folder:  bash install_mac_app.sh   (or give another folder, e.g. ~/Applications)
#
# The app is only a launcher. It runs this folder's own code, .venv, ledger and
# settings, so it always runs the latest version and never needs rebuilding.
# (build_mac.sh makes a self-contained PyInstaller app instead, which keeps its
# data in ~/Library/Application Support -- a separate ledger from this one.)
#
# Its output goes to ~/Library/Logs/Margin Mate.log, readable in Console.app.
# Moving this folder means running this script again.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="${1:-/Applications}/Margin Mate.app"

rm -rf "$DEST"
mkdir -p "$DEST/Contents/MacOS" "$DEST/Contents/Resources"
cp "$HERE/icon.icns" "$DEST/Contents/Resources/MarginMate.icns"

cat > "$DEST/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>               <string>Margin Mate</string>
  <key>CFBundleDisplayName</key>        <string>Margin Mate</string>
  <key>CFBundleIdentifier</key>         <string>local.marginmate.launcher</string>
  <key>CFBundleExecutable</key>         <string>MarginMate</string>
  <key>CFBundleIconFile</key>           <string>MarginMate</string>
  <key>CFBundlePackageType</key>        <string>APPL</string>
  <key>CFBundleShortVersionString</key> <string>1.0</string>
  <key>CFBundleVersion</key>            <string>1</string>
  <key>LSMinimumSystemVersion</key>     <string>11.0</string>
  <key>NSHighResolutionCapable</key>    <true/>
</dict>
</plist>
PLIST

cat > "$DEST/Contents/MacOS/MarginMate" <<LAUNCHER
#!/bin/bash
APP_DIR="$HERE"
LOG="\$HOME/Library/Logs/Margin Mate.log"
# Opened from Finder, an app gets a bare PATH; give it the usual tool folders.
export PATH="/opt/homebrew/bin:/usr/local/bin:/opt/anaconda3/bin:\$PATH"

if [ ! -x "\$APP_DIR/.venv/bin/python" ]; then
  /usr/bin/osascript -e 'display alert "Margin Mate is not set up yet" message "Open the margin-mate folder and double-click start.command once, then open Margin Mate again."'
  exit 1
fi

# Already open: a second copy would start on a random port, where the eBay
# sign-in callback cannot reach it.
if /usr/bin/curl -s -m 2 -o /dev/null "http://127.0.0.1:8770/api/email/status"; then
  /usr/bin/osascript -e 'display notification "It is already open." with title "Margin Mate"'
  exit 0
fi

# Keep one old log, not an ever-growing one.
if [ -f "\$LOG" ] && [ "\$(/usr/bin/stat -f%z "\$LOG")" -gt 5000000 ]; then
  mv -f "\$LOG" "\$LOG.1"
fi
echo "=== Margin Mate started \$(date) ===" >> "\$LOG"

cd "\$APP_DIR"
exec ./.venv/bin/python app.py >> "\$LOG" 2>&1
LAUNCHER
chmod +x "$DEST/Contents/MacOS/MarginMate"

# Tell Finder and the Dock about the new app and its icon.
touch "$DEST"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$DEST" >/dev/null 2>&1 || true

echo "Installed: $DEST"
echo "It runs Margin Mate from: $HERE"
