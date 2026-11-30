#!/usr/bin/env bash
# Remove gnoc code for this user. Your sessions stay unless you add --purge. gnoc chat, its workspace (~/.gnoc)
# and its keys (~/.config/gnoc) are never touched: uninstall gnoc chat separately if you want it gone too.
set -euo pipefail
PURGE=0
[ "${1:-}" = "--purge" ] && PURGE=1
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN="${GNOC_CODE_BIN:-$HOME/.local/bin}"

HOMEDIR="${GNOC_CODE_HOME:-$DATA/gnoc-code}"     # where sessions live; install.sh honours GNOC_CODE_HOME too

# Stop a running server first, so no worker is left behind. The pid in server.json is only trusted when that
# process really is a gnoc code server (a stale file can name a pid that now belongs to something else), and the
# uninstall waits for it to go: a server still shutting down would write a session's log back after --purge.
if [ -f "$HOMEDIR/server.json" ]; then
  pid="$(python3 -c 'import json,sys; print(int(json.load(open(sys.argv[1]))["pid"]))' "$HOMEDIR/server.json" 2>/dev/null || true)"
  if [ -n "$pid" ] && [ -r "/proc/$pid/cmdline" ] && tr '\0' ' ' < "/proc/$pid/cmdline" | grep -q 'gnoccode\.cli.* serve'; then
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 100); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.1
    done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
  fi
fi

link="$BIN/gnoc-code"
if [ -L "$link" ] && case "$(readlink "$link")" in *gnoc-code-app*) true ;; *) false ;; esac; then rm -f "$link"; fi
rm -rf "$DATA/gnoc-code-app"
rm -f "$DATA/applications/gnoc-code.desktop" "$DATA/icons/hicolor/512x512/apps/gnoc-code.png"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$DATA/applications" || true
# The two lines install.sh added to your shell's start-up file (its marker and the export under it), and only
# those. Left in place when the folder still holds other commands of yours? It is harmless either way: the line
# only puts a folder on PATH, so it goes with gnoc code.
for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
  if [ -f "$rc" ] && grep -q '^# gnoc code: add .* to PATH$' "$rc"; then
    tmp="$(mktemp)"
    awk 'skip && /^export PATH=/ { skip = 0; next }
         { skip = 0 }
         /^# gnoc code: add .* to PATH$/ { skip = 1; next }
         { print }' "$rc" > "$tmp"
    cat "$tmp" > "$rc"      # written in place: the file keeps its owner, its mode and, if it is one, its link
    rm -f "$tmp"
  fi
done
if [ "$PURGE" = 1 ]; then
  rm -rf "$HOMEDIR"
  echo "gnoc code and its sessions were removed."
else
  echo "gnoc code was removed. Your sessions are still in $HOMEDIR (uninstall.sh --purge removes them)."
fi
