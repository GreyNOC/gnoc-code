#!/usr/bin/env bash
# Everything CI runs, in one command:  ci/check.sh
# The engine and browser tests need gnoc chat's source (GNOC_CHAT_APP, default ../greynoc/gnoc-chat) with its
# requirements installed; without it they are skipped, and the rest still runs.
set -euo pipefail
cd "$(dirname "$0")/.."
ruff check .
mypy --ignore-missing-imports gnoccode build.py release.py
shellcheck -s sh gnoc-code
shellcheck install.sh uninstall.sh windows/install-in-wsl.sh
shellcheck -s sh windows/prepare-wsl.sh
(cd tests && python3 -m unittest -q)
python3 build.py
