#!/usr/bin/env bash
set -euo pipefail
if [ -d "tests" ] && find tests -name "test_*.py" -maxdepth 3 | grep -q .; then
  python3 -m unittest discover -s tests -p "test_*.py"
elif [ -f "package.json" ]; then
  npm test
else
  echo "ok: no test suite detected yet"
fi
