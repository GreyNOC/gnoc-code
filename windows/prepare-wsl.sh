#!/bin/sh
# Run as root inside WSL by the Windows setup program (wsl.exe -u root needs no password), before gnoc code
# is installed there: what gnoc code's own first-run setup would otherwise ask a sudo password for.
# It installs only what is missing, only with apt, and says what it did.
set -eu
need=""
if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  need="$need python3"
fi
python3 -c 'import venv, ensurepip' >/dev/null 2>&1 || need="$need python3-venv"
command -v git >/dev/null 2>&1 || need="$need git"
command -v curl >/dev/null 2>&1 || need="$need curl"
if [ -z "$need" ]; then
  echo "  Linux side: Python, venv and git are already there"
  exit 0
fi
if ! command -v apt-get >/dev/null 2>&1; then
  echo "  Linux side: this distribution has no apt. Install these yourself, then run setup again:$need"
  exit 0
fi
echo "  Linux side: installing$need"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null 2>&1 || true
# shellcheck disable=SC2086 # a list of package names, split on purpose
apt-get install -y -qq $need >/dev/null
echo "  Linux side: done"
