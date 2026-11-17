#!/usr/bin/env bash
# Build "dist/Maprisma LLM Monitor.app" (macOS 13+, Apple Silicon or Intel):
#   swift build -c release, an Info.plist with LSUIElement (menu bar only, no Dock
#   icon), the collector and the catalogs in Contents/Resources, ad-hoc signed.
# UNIVERSAL=1 ./build-mac.sh builds one binary for arm64 and x86_64.
set -euo pipefail
cd "$(dirname "$0")"

if [[ "$(uname -s)" != Darwin ]]; then
    echo "build-mac.sh builds the macOS app and needs macOS with Xcode or the Command Line Tools." >&2
    exit 1
fi

name="Maprisma LLM Monitor"
executable=MaprismaLLMMonitor
bundle_id=io.github.ubruckhaus.MaprismaLLMMonitor
version="${VERSION:-$(git describe --tags --always 2>/dev/null | sed 's/^v//' || true)}"
[[ "$version" =~ ^[0-9]+(\.[0-9]+)*$ ]] || version=1.0.0
build=$(git rev-list --count HEAD 2>/dev/null || echo 1)

arch_flags=()
if [[ "${UNIVERSAL:-0}" == 1 ]]; then
    arch_flags=(--arch arm64 --arch x86_64)
fi

swift build -c release ${arch_flags[@]+"${arch_flags[@]}"}
bin_dir="$(swift build -c release ${arch_flags[@]+"${arch_flags[@]}"} --show-bin-path)"

app="dist/$name.app"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/scripts" "$app/Contents/Resources/translations"
install -m 755 "$bin_dir/$executable" "$app/Contents/MacOS/$executable"
install -m 644 scripts/llm-monitor.py "$app/Contents/Resources/scripts/llm-monitor.py"
cp -R translations/. "$app/Contents/Resources/translations/"

cat > "$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key><string>en</string>
    <key>CFBundleDisplayName</key><string>$name</string>
    <key>CFBundleName</key><string>$name</string>
    <key>CFBundleExecutable</key><string>$executable</string>
    <key>CFBundleIdentifier</key><string>$bundle_id</string>
    <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>$version</string>
    <key>CFBundleVersion</key><string>$build</string>
    <key>CFBundleLocalizations</key>
    <array><string>en</string><string>de</string><string>fr</string><string>es</string><string>it</string><string>pt</string><string>nl</string><string>pl</string></array>
    <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
    <key>LSMinimumSystemVersion</key><string>13.0</string>
    <key>LSUIElement</key><true/>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSHumanReadableCopyright</key><string>MIT License, Uwe Bruckhaus</string>
</dict>
</plist>
EOF
plutil -lint "$app/Contents/Info.plist" >/dev/null

# Ad-hoc signature: runs on this Mac (and on Apple Silicon at all, which requires
# a signature); other Macs need right click › Open once (no notarization).
codesign --force --deep --sign - "$app"
codesign --verify --deep --strict "$app"

echo "Built $app"
