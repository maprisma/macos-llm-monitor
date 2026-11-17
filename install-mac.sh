#!/usr/bin/env bash
# Build and install Maprisma LLM Monitor for macOS:
#   /Applications/Maprisma LLM Monitor.app   (or ~/Applications when /Applications is not writable)
# then start it. Turn on "Launch at login" in its window to start it with every login.
# Needs Xcode or the Command Line Tools (xcode-select --install); Python 3 from
# them or Homebrew runs the collector (standard library only). btop is optional.
set -euo pipefail
cd "$(dirname "$0")"

name="Maprisma LLM Monitor"
./build-mac.sh

target=/Applications
if [[ ! -w "$target" ]]; then
    target="$HOME/Applications"
    mkdir -p "$target"
fi

# Quit a running copy first, so the new one (and its collector) replaces it.
osascript -e "tell application id \"io.github.ubruckhaus.MaprismaLLMMonitor\" to quit" >/dev/null 2>&1 || true
pkill -f "$name.app/Contents/MacOS/MaprismaLLMMonitor" 2>/dev/null || true
sleep 1

rm -rf "$target/$name.app"
ditto "dist/$name.app" "$target/$name.app"
# Built here, not downloaded: no quarantine, so Gatekeeper does not ask.
xattr -dr com.apple.quarantine "$target/$name.app" 2>/dev/null || true

open "$target/$name.app"
echo "Installed $target/$name.app — look for the chip in the menu bar."
