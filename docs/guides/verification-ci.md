# Central Verification in CI (V2–V5)

This guide explains how to wire `asac verify` into protected CI so that branch code cannot bypass
rules, fake commit statuses, or forge attestations. For what is proven versus tested with doubles,
see [Status](../project/status.md).

## Threat model enforced

1. **Protected rules (V1 / P1):** `asac verify <ref>` reads `asac.yaml`, `asac.vars.yaml`, and
   `.asac/` strictly from `--protected` (e.g. `origin/main`) via `git archive`. Any change to those
   paths on the branch under review is flagged as a violation.
2. **Protected CI definition (V2):** Host the CI workflow in a protected organisation repository,
   never only in the feature branch:
   - GitHub: reusable workflow ([`src/asac/templates/ci/github-asac-verify.yml`](../../src/asac/templates/ci/github-asac-verify.yml)) enforced via an Organization Ruleset.
   - GitLab: Pipeline Execution Policy / Compliance Pipeline ([`src/asac/templates/ci/gitlab-asac-verify.yml`](../../src/asac/templates/ci/gitlab-asac-verify.yml)).
3. **Secret separation:** The verification container runs untrusted project tests/hooks with **zero**
   signing keys. Attestation signing runs in a second job that never executes branch code.
4. **Source-bound commit status (V3):** Configure branch protection to require `asac/verified` **only**
   from the trusted CI / GitHub App identity (`has_trusted_status`). A status posted by any other
   user is ignored.
5. **Hash-chained traces (V4):** Local SQLite and central Postgres audit tables chain every entry
   (`prev_hash` → `entry_hash`). Traces can be exported to `refs/asac/trace/<run_id>` and anchored
   inside the signed attestation (`trace_head`).
6. **Signed in-toto v1 / DSSE attestations (V5):**

```bash
# Produce a signed attestation alongside verification
asac verify "$COMMIT_SHA" \
  --protected origin/main \
  --project-id payments-service \
  --sign-key /run/secrets/asac-attest.pem \
  --key-id org-ci-2026 \
  --attestation-out attestation.dsse.json

# Verify an attestation at merge time with the organisation public key
asac attest verify attestation.dsse.json \
  --pubkey org-attest.pub \
  --sha "$COMMIT_SHA"
```
