#!/usr/bin/env sh
set -eu
SPEC="SPEC.md"
if [ -n "${ASAC_RUN_ID:-}" ] && [ -f "docs/specs/${ASAC_RUN_ID}/SPEC.md" ]; then
  SPEC="docs/specs/${ASAC_RUN_ID}/SPEC.md"
fi
if [ ! -f "$SPEC" ]; then
  echo "$SPEC is missing" >&2
  exit 1
fi
if ! grep -qi "acceptance criteria" "$SPEC"; then
  echo "$SPEC has no acceptance criteria" >&2
  exit 1
fi
