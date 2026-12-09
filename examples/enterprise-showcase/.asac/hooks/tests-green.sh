#!/bin/sh
set -eu
cd "${ASAC_WORKTREE:-$(dirname "$0")/../..}" || exit 1
python3 -m unittest discover -s tests -p "test_*.py" -q >&2
