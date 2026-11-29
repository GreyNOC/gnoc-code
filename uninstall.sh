#!/usr/bin/env bash
# Remove gnoc code for this user. Your sessions stay unless you add --purge. gnoc chat, its workspace (~/.gnoc)
# and its keys (~/.config/gnoc) are never touched: uninstall gnoc chat separately if you want it gone too.
set -euo pipefail
PURGE=0
[ "${1:-}" = "--purge" ] && PURGE=1
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN="${GNOC_CODE_BIN:-$HOME/.local/bin}"

# Stop a running server first, so no worker is left behind.
if [ -f "$DATA/gnoc-code/server.json" ]; then
  pid="$(python3 -c 'import json,sys; print(int(json.load(open(sys.argv[1]))["pid"]))' "$DATA/gnoc-code/server.json" 2>/dev/null || true)"
  [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
fi

link="$BIN/gnoc-code"
if [ -L "$link" ] && case "$(readlink "$link")" in *gnoc-code-app*) true ;; *) false ;; esac; then rm -f "$link"; fi
rm -rf "$DATA/gnoc-code-app"
rm -f "$DATA/applications/gnoc-code.desktop" "$DATA/icons/hicolor/512x512/apps/gnoc-code.png"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$DATA/applications" || true
if [ "$PURGE" = 1 ]; then
  rm -rf "$DATA/gnoc-code"
  echo "gnoc code and its sessions were removed."
else
  echo "gnoc code was removed. Your sessions are still in $DATA/gnoc-code (uninstall.sh --purge removes them)."
fi
