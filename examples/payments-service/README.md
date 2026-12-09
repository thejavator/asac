# Exemple : service de paiements (Parcours C : Jira → Daemon → Worker → Portail → MR)

Un service critique qui illustre le **Parcours C** de bout en bout : un ticket Jira (`Story` avec
label `asac-enabled`) déclenche un pipeline à 4 étapes (`requirements` → `development` →
`verification` → `release`), avec étapes déléguées Docker, gate `quality` évaluée par Rego
(`.asac/policies/qa-gate.rego`) et livraison MR/PR gouvernée.

```bash
cd examples/payments-service
asac validate
asac plan -p feature
cp asac.vars.yaml.example asac.vars.yaml
asac vars check
```

## Pipeline `feature`

| Étape | Mode | Preuves / Contrôles | Gate |
|---|---|---|---|
| `requirements` | `assist` | `spec_reviewed`, `secret-scan`, `deps-verify` | `human` (`product_owner`, 24h) |
| `development` | `delegate` (Docker) | `tests_green`, `mr_created`, `deps_verified`, `no_regression` | — |
| `verification` | `assist` | `coverage_passed`, `sast_clean`, `qa_approved` | `quality` (`qa_engineer`, `qa-gate.rego`) |
| `release` | `delegate` (Docker) | `deployed` | `human` (`product_owner`, 48h) |

## Tester de bout en bout (Webhook + File + Worker + Portail)

### 1. Préparer une copie Git isolée

```bash
export WORK="$(mktemp -d)/payments-service"
cp -R examples/payments-service "$WORK" && cd "$WORK"
cp asac.vars.yaml.example asac.vars.yaml
git init -q -b main && git add -A && git commit -qm "init payments-service"
asac validate
```

### 2. Démarrer le portail, le daemon webhook (`--enqueue`) et le worker

```bash
# Terminal 1 : portail en mode dev (http://127.0.0.1:8080/)
ASAC_ENV=dev asac portal --host 127.0.0.1 --port 8080 \
  --data /tmp/asac-payments-portal \
  --project payments="$WORK/asac.yaml" \
  --harness fake

# Terminal 2 : daemon webhook qui pousse dans la file (jamais dans la requête HTTP)
ASAC_WEBHOOK_SECRET=devsecret asac daemon -f "$WORK/asac.yaml" --port 8081 --enqueue

# Terminal 3 : worker qui dépile la file
asac worker -f "$WORK/asac.yaml"
```

### 3. Simuler un webhook Jira signé (`Story` + `asac-enabled`)

```bash
BODY='{"webhookEvent":"jira:issue_created","issue":{"key":"PAY-42","fields":{"summary":"Support SEPA instant payouts","description":"Implement instant payout endpoint with idempotency key.","issuetype":{"name":"Story"},"labels":["asac-enabled"],"reporter":{"displayName":"Alice"}}}}'
SIG=$(python3 -c "import hmac, hashlib, sys; print('sha256=' + hmac.new(b'devsecret', sys.argv[1].encode(), hashlib.sha256).hexdigest())" "$BODY")

curl -i -X POST \
  -H "Content-Type: application/json" \
  -H "X-Hub-Signature-256: $SIG" \
  -d "$BODY" \
  http://127.0.0.1:8081/webhooks/jira
```

Le daemon répond `202` avec `run_feature_jira_PAY-42`, le worker dépile le job, écrit `REQUEST.md` dans le worktree et ouvre `gate_run_feature_jira_PAY-42_requirements`.

### 4. Relire les livrables, décider et tester la gouvernance L0 / G0 dans le portail

- Connecte-toi en **`po`** sur **http://127.0.0.1:8080/** → **Decision Room** → clique **View** sur les fichiers modifiés, puis **Approve**.
- Connecte-toi en **`admin`** pour inspecter le plancher d'organisation (`GET /api/v1/governance/floor`) et le profil du projet (`GET/PUT /api/v1/projects/payments/governance`).
- Pour activer le push + ouverture automatique de la MR + gate de fusion (`gate_<run>__merge`) en fin de pipeline, ajoute `deliver: true`, `forge_kind`, `forge_repo` et `forge_token: ${vault.forge/token}` dans `asac.vars.yaml` (voir [../PORTAL_E2E.md](../PORTAL_E2E.md), Scénario B).
- Pour tester la vérification centrale et les bundles signés, voir [../PORTAL_E2E.md](../PORTAL_E2E.md) (Scénario E).
