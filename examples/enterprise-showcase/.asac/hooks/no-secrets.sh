#!/bin/sh
set -eu
cd "${ASAC_WORKTREE:-$(dirname "$0")/../..}" || exit 1
! grep -rnE '(AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)' . --exclude-dir=.git --exclude-dir=.asac-state
