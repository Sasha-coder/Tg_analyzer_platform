#!/bin/bash
# Build once on this Mac with the Apple command line tools. No system-wide installation.
set -euo pipefail
cd "$(dirname "$0")/../.."
app="$PWD/.native/TG Radar.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>TG Radar</string>
  <key>CFBundleDisplayName</key><string>TG Radar</string>
  <key>CFBundleIdentifier</key><string>local.tgradar.PersonalAlerts</string>
  <key>CFBundleExecutable</key><string>RadarAlerts</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>CFBundleDevelopmentRegion</key><string>ru</string>
  <key>CFBundleIconFile</key><string>Radar.icns</string>
</dict></plist>
PLIST
export CLANG_MODULE_CACHE_PATH="$PWD/.native/cache"
xcrun swiftc -swift-version 5 -target "$(uname -m)-apple-macosx13.0" -O native/macos/Alerts.swift -o "$app/Contents/MacOS/RadarAlerts"
xcrun swift native/macos/Icon.swift "$PWD/.native/Radar.iconset"
iconutil -c icns "$PWD/.native/Radar.iconset" -o "$app/Contents/Resources/Radar.icns"
plutil -lint "$app/Contents/Info.plist"
codesign --force --sign - --identifier local.tgradar.PersonalAlerts "$app"
codesign --verify --strict "$app"
echo "Готово · $app"
