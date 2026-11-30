#!/usr/bin/env bash
# gnoc code installer for Linux (and for Ubuntu inside WSL, which the Windows installer runs it in).
# Installs for this user only: nothing goes in system folders and nothing needs root. Safe to run again; a new
# version installs beside the old one and the command moves to it.
#
#   ./install.sh                 install, then run the first-run setup (asks before installing anything)
#   ./install.sh --no-setup      install only; the first `gnoc-code` run does the setup
#   ./install.sh --no-desktop    no app-menu entry (the Windows installer makes its own Start menu entry)
#   GNOC_CODE_INSTALL_DRY_RUN=1  print every change and make none
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="$(cat "$HERE/VERSION")"
DRY="${GNOC_CODE_INSTALL_DRY_RUN:-0}"
SETUP=1
DESKTOP=1
for a in "$@"; do
  case "$a" in
    --no-setup) SETUP=0 ;;
    --no-desktop) DESKTOP=0 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

case "$(uname -s)" in
  Linux) ;;
  *) echo "gnoc code supports Linux, and Windows through WSL. This is $(uname -s)." >&2; exit 1 ;;
esac

DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
LIB="$DATA/gnoc-code-app"
DEST="$LIB/$VERSION"
BIN="${GNOC_CODE_BIN:-$HOME/.local/bin}"

say() { printf '%s\n' "$*"; }
act() { if [ "$DRY" = 1 ]; then say "  [dry run] $*"; else "$@"; fi; }

say "gnoc code installer  (version $VERSION)"
say "  program files:  $DEST"
say "  command:        $BIN/gnoc-code"
[ "$DRY" = 1 ] && say "  dry run:        nothing will be changed"

if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  say ""
  say "gnoc code needs Python 3.10 or newer. The first run of gnoc-code offers to install it."
fi

# Copy the program files into a folder of their own, then switch the `current` link in one step, so a running
# gnoc code keeps its files until it is restarted.
act mkdir -p "$LIB" "$BIN"
if [ "$HERE" != "$DEST" ]; then
  act rm -rf "$DEST.partial"
  act mkdir -p "$DEST.partial"
  for item in gnoc-code gnoccode web VERSION LICENSE README.md CHANGELOG.md SECURITY.md PRIVACY.md \
              THIRD-PARTY-NOTICES.md install.sh uninstall.sh gnoc-code.png gnoc-code.desktop; do
    [ -e "$HERE/$item" ] && act cp -R "$HERE/$item" "$DEST.partial/"
  done
  act rm -rf "$DEST"
  act mv "$DEST.partial" "$DEST"
fi
act chmod 0755 "$DEST/gnoc-code" "$DEST/install.sh" "$DEST/uninstall.sh"
act ln -sfn "$DEST" "$LIB/current"
act ln -sf "$LIB/current/gnoc-code" "$BIN/gnoc-code"

if [ "$DESKTOP" = 1 ]; then
  APPS="$DATA/applications"
  ICONS="$DATA/icons/hicolor/512x512/apps"
  act mkdir -p "$APPS" "$ICONS"
  act cp "$DEST/gnoc-code.png" "$ICONS/gnoc-code.png"
  if [ "$DRY" = 1 ]; then
    say "  [dry run] write $APPS/gnoc-code.desktop"
  else
    # The command, quoted the way the desktop entry format asks (a path with a space, or with a character sed
    # would read as its own, must still launch): written by awk from a variable, never spliced into a pattern.
    awk -v cmd="$BIN/gnoc-code" 'function q(s) { gsub(/[\\"`$]/, "\\\\&", s); return "\"" s "\"" }
         /^Exec=/ { print "Exec=" q(cmd); next } { print }' "$DEST/gnoc-code.desktop" > "$APPS/gnoc-code.desktop"
    chmod 0644 "$APPS/gnoc-code.desktop"
  fi
  command -v update-desktop-database >/dev/null 2>&1 && act update-desktop-database -q "$APPS" || true
fi

# Remove versions older than the one before this, so upgrades do not pile up. A version a running gnoc code server
# still uses is kept too: deleting its files under it breaks the open window, and it may be in the middle of a turn.
# The next launch replaces that server once it is idle, and a later install removes the version.
running_v=""
SERVER_JSON="${GNOC_CODE_HOME:-$DATA/gnoc-code}/server.json"
if [ -f "$SERVER_JSON" ]; then
  running_v="$(python3 - "$SERVER_JSON" <<'PY' 2>/dev/null || true
import json, os, sys
try:
    info = json.load(open(sys.argv[1]))
    os.kill(int(info["pid"]), 0)
    print(str(info.get("version", "")))
except Exception:
    pass
PY
)"
fi
if [ "$DRY" != 1 ]; then
  versions=()
  for d in "$LIB"/*/; do
    v="$(basename "$d")"
    [[ "$v" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] && [ ! -L "${d%/}" ] && versions+=("$v")
  done
  keep_prev=""
  if [ "${#versions[@]}" -gt 0 ]; then
    keep_prev="$(printf '%s\n' "${versions[@]}" | sort -V | grep -vx "$VERSION" | tail -n 1 || true)"
  fi
  for v in "${versions[@]}"; do
    [ "$v" = "$VERSION" ] || [ "$v" = "$keep_prev" ] || [ "$v" = "$running_v" ] || rm -rf "${LIB:?}/$v"
  done
fi

case ":$PATH:" in
  *":$BIN:"*) ;;
  *)
    rc="$HOME/.bashrc"
    [ -n "${ZSH_VERSION:-}" ] || [ "$(basename "${SHELL:-}")" = zsh ] && rc="$HOME/.zshrc"
    if ! grep -qs "# gnoc code: add $BIN to PATH" "$rc"; then
      if [ "$DRY" = 1 ]; then
        say "  [dry run] append to $rc: export PATH=\"$BIN:\$PATH\""
      else
        # shellcheck disable=SC2016 # $PATH is written literally, for the shell that reads the rc file
        printf '\n# gnoc code: add %s to PATH\nexport PATH="%s:$PATH"\n' "$BIN" "$BIN" >> "$rc"
      fi
      say "  added $BIN to your PATH in $rc (new terminals will find gnoc-code)"
    fi
    ;;
esac

say ""
say "Installed gnoc code $VERSION."
if [ "$SETUP" = 1 ] && [ "$DRY" != 1 ] && [ -t 0 ] && [ -t 2 ]; then
  say ""
  "$DEST/gnoc-code" setup || say "Setup did not finish. Run  gnoc-code setup  to try again."
else
  say "Start it from your apps menu, or run:  gnoc-code"
fi
