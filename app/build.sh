#!/bin/zsh
# Construit « FLAC to Apple.app » à la racine du projet.
# Utilisation : zsh app/build.sh
set -e
ICI="${0:A:h}"
RACINE="${ICI:h}"
APP="$RACINE/FLAC to Apple.app"
TMP="$(mktemp -d -t flac-to-apple-build)"
trap 'rm -rf "$TMP"' EXIT

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# 1. Compilation
swiftc -O -swift-version 5 -parse-as-library "$ICI/FLACtoApple.swift" \
    -o "$APP/Contents/MacOS/FLAC to Apple"

# 2. Script Python embarqué (copié à chaque build)
cp "$RACINE/flac_to_apple.py" "$APP/Contents/Resources/"

# 3. Icône
swift "$ICI/icone.swift" "$TMP/icone.png"
mkdir "$TMP/AppIcon.iconset"
for t in 16 32 128 256 512; do
  sips -z $t $t "$TMP/icone.png" --out "$TMP/AppIcon.iconset/icon_${t}x${t}.png" >/dev/null
  sips -z $((t*2)) $((t*2)) "$TMP/icone.png" --out "$TMP/AppIcon.iconset/icon_${t}x${t}@2x.png" >/dev/null
done
iconutil -c icns "$TMP/AppIcon.iconset" -o "$APP/Contents/Resources/AppIcon.icns"

# 4. Info.plist (accepte les dossiers déposés sur l'icône)
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>FLAC to Apple</string>
  <key>CFBundleDisplayName</key><string>FLAC to Apple</string>
  <key>CFBundleIdentifier</key><string>fr.dynamicpage.flac-to-apple</string>
  <key>CFBundleExecutable</key><string>FLAC to Apple</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>CFBundleVersion</key><string>0.1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>CFBundleDocumentTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeName</key><string>Dossier</string>
      <key>CFBundleTypeRole</key><string>Viewer</string>
      <key>LSItemContentTypes</key><array><string>public.folder</string></array>
    </dict>
  </array>
</dict>
</plist>
PLIST

# 5. Signature locale (ad hoc)
codesign --force --deep --sign - "$APP"
echo "OK : $APP"
