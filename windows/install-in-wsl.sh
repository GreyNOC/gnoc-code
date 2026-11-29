#!/usr/bin/env bash
# Run by install-windows.ps1 inside WSL: unpack the Linux package it was handed and install it for this user.
set -euo pipefail
tarball="$1"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
tar -xzf "$tarball" -C "$work"
bash "$work"/gnoc-code-*/install.sh --no-setup --no-desktop
