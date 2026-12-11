#!/usr/bin/env sh
set -eu
if [ ! -f ARCHITECTURE.md ]; then
  echo "ARCHITECTURE.md is missing" >&2
  exit 1
fi
if ! grep -qi "decisions" ARCHITECTURE.md; then
  echo "ARCHITECTURE.md must include a Decisions section" >&2
  exit 1
fi
