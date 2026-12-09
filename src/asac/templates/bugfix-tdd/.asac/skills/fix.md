# Fix the bug without editing tests

1. Make the failing regression test pass by fixing the implementation only.
2. Writing to `tests/**` is denied by ASAC (`scope.denyWritePaths`).
3. Ensure the entire test suite passes cleanly.
