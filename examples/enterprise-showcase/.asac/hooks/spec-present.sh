#!/bin/sh
set -eu
cd "${ASAC_WORKTREE:-$(dirname "$0")/../..}" || exit 1
SPEC_FILE="docs/specs/${ASAC_RUN_ID:-current}/SPEC.md"
if [ ! -s "$SPEC_FILE" ]; then
  echo "$SPEC_FILE is missing or empty" >&2
  exit 1
fi
if ! grep -qi "acceptance" "$SPEC_FILE"; then
  echo "$SPEC_FILE must include an Acceptance criteria section" >&2
  exit 1
fi
exit 0
