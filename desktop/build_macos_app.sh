#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BUILD_DIR="$SCRIPT_DIR/build"
APP_BUNDLE="$BUILD_DIR/Moonlight.app"
INSTALL_DEST="/Applications/Moonlight.app"
ICON_ICNS="$SCRIPT_DIR/assets/AppIcon.icns"
SWIFT_SRC="$SCRIPT_DIR/macos/MoonlightApp.swift"

echo "==> Building Moonlight.app (native Apple Silicon WKWebView desktop app)"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"

if [[ ! -f "$ICON_ICNS" ]]; then
  echo "ERROR: Missing $ICON_ICNS" >&2
  exit 1
fi

cp "$ICON_ICNS" "$APP_BUNDLE/Contents/Resources/AppIcon.icns"

cat > "$APP_BUNDLE/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleDisplayName</key>
  <string>Moonlight</string>
  <key>CFBundleExecutable</key>
  <string>Moonlight</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>com.ckirchhoff2021.moonlight</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>Moonlight</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>0.1.0</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSMicrophoneUsageDescription</key>
  <string>Moonlight uses the microphone for local offline voice input transcription via SenseVoiceSmall.</string>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
  </dict>
  <key>MoonlightDaemonURL</key>
  <string>http://127.0.0.1:4800</string>
  <key>MoonlightRepoPath</key>
  <string>${REPO_ROOT}</string>
</dict>
</plist>
EOF

swiftc \
  -O \
  -framework Cocoa \
  -framework WebKit \
  "$SWIFT_SRC" \
  -o "$APP_BUNDLE/Contents/MacOS/Moonlight"

codesign --force --deep --sign - "$APP_BUNDLE" >/dev/null 2>&1 || true

if [[ "${1:-}" == "--install" ]]; then
  echo "==> Installing to $INSTALL_DEST"
  rm -rf "$INSTALL_DEST"
  cp -R "$APP_BUNDLE" "$INSTALL_DEST"
  touch "$INSTALL_DEST"
  echo "Installed: $INSTALL_DEST"
else
  echo "Built: $APP_BUNDLE (run with --install to copy to /Applications/Moonlight.app)"
fi
