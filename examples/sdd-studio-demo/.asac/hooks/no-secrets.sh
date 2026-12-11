#!/usr/bin/env bash
set -euo pipefail
if grep -rnE '(sk-ant-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})' app tests 2>/dev/null; then
  echo "error: secret pattern detected in source files" >&2
  exit 1
fi
