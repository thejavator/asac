#!/usr/bin/env sh
set -eu
if grep -rnE '(sk-ant-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})' . 2>/dev/null; then
  echo "possible secret detected" >&2
  exit 1
fi
