#!/bin/sh
set -eu
cd "${ASAC_WORKTREE:-$(dirname "$0")/../..}" || exit 1
if [ ! -s SPEC.md ]; then
  echo "SPEC.md is missing or empty" >&2
  exit 1
fi
if ! grep -qi "acceptance" SPEC.md; then
  echo "SPEC.md must include an Acceptance criteria section" >&2
  exit 1
fi
exit 0
