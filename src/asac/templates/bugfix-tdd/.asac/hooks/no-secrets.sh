#!/bin/sh
set -eu
! grep -rnE '(AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)' . --exclude-dir=.git --exclude-dir=.asac-state
