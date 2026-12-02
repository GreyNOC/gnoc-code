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
# The packages go to a scratch folder unless GNOC_CODE_DIST names one (CI names gnoc-code/dist, which it uploads).
# build.py starts by deleting its output folder, and on a maintainer's machine dist/ holds the SIGNED release.
GNOC_CODE_DIST="${GNOC_CODE_DIST:-$(mktemp -d)}" python3 build.py
