#!/usr/bin/env bash
set -euo pipefail
if [ -n "${ASAC_RUN_ID:-}" ] && [ -f "docs/specs/${ASAC_RUN_ID}/SPEC.md" ]; then
  SPEC="docs/specs/${ASAC_RUN_ID}/SPEC.md"
elif [ -f "SPEC.md" ]; then
  SPEC="SPEC.md"
else
  echo "error: SPEC.md not found (expected docs/specs/\${ASAC_RUN_ID}/SPEC.md or SPEC.md)" >&2
  exit 1
fi
grep -q "## Acceptance criteria" "$SPEC" || { echo "missing ## Acceptance criteria in $SPEC" >&2; exit 1; }
