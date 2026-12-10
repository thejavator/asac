# Exemple : Enterprise Showcase — Du ticket jusqu'à la PR/MR fusionnée

Un projet Python prêt à exécuter qui regroupe **toutes les nouvelles fonctionnalités d'ASAC** dans un seul dépôt, pensé pour tester le **flux complet du ticket jusqu'à la PR/MR** :

- **Parcours C (Ticket → PR → Fusion → Retour ticket)** : `trigger` webhook GitHub/GitLab/Jira, `REQUEST.md` immutable, `deliver: true`, `merge_role`, push hors sandbox sans `--force`, ouverture de la PR/MR, gate humaine `gate_<run>__merge` liée au `actionDigest`, fusion et commentaire dans le ticket.
- **Portail web** : champ **Request** dans *Start a run*, lecture inline des livrables (**View** sur `SPEC.md`, `app/*.py`, `tests/*.py`, `REQUEST.md`), bouton **Resume run**, lien **MR/PR** direct.
- **Confinement `scope.denyWritePaths`** (P3) : `requirements` et `review` ne peuvent pas modifier `app/**` ni `tests/**` ; `bugfix-tdd.fix` verrouille `tests/**`.
- **Boucle automatique `loop`** : `development` relance l'agent jusqu'à 3 fois tant que `tests-green` échoue.
- **Gate `automated`** (L0/G0) : `development` utilise `gate: { type: automated, policy: .asac/policies/auto-dev.rego }` (escaladée vers un humain si le plancher d'organisation ou le contexte l'exige).
- **Évaluations `asac eval run`** (P5) : dossier `evals/smoke-feature.json`.
- **Graphe conditionnel L2** : pipeline `autofix-graph` avec `next` / `when` / `maxVisits` / `goalGate` (`ASAC030`).
- **Vérification centrale & bundles Ed25519 (V1–V5, P1)** : `asac verify` + `asac attest verify`.

```bash
cd examples/enterprise-showcase
asac validate
asac plan -p feature
asac plan -p bugfix-tdd
```

---

## Runbook 1 — Flux complet « Ticket → PR → Fusion » contre un vrai dépôt GitHub ou GitLab

### 1. Cloner ou copier dans un dépôt relié à GitHub / GitLab

```bash
export WORK="$(mktemp -d)/enterprise-showcase"
cp -R examples/enterprise-showcase "$WORK" && cd "$WORK"
git init -q -b main
git remote add origin https://github.com/<TON-ORG>/<TON-REPO>.git
git add -A && git commit -qm "init enterprise-showcase"
git push -u origin main
```

### 2. Configurer `asac.vars.yaml` (livraison PR + forge + tracker)

```bash
cat > asac.vars.yaml <<'EOF'
tool: claude-code
autorun: true
sandbox: true
sandbox_domains:
  - api.anthropic.com
# Ajoute ici l'hôte de ta passerelle modèle si besoin (ex. api.servicesessentials.ibm.com)

# Active la livraison automatique (push -> PR/MR -> gate de fusion -> merge -> commentaire ticket)
deliver: true
merge_role: product_owner

# Forge + tracker GitHub (pour GitLab: forge_kind: gitlab, tracker_kind: gitlab)
forge_kind: github
forge_repo: <TON-ORG>/<TON-REPO>
forge_token: ${vault.forge/token}
tracker_kind: github
tracker_project: <TON-ORG>/<TON-REPO>
tracker_token: ${vault.forge/token}
EOF

export ASAC_VAULT_FORGE_TOKEN="ghp_..."        # PAT avec droits repo + pull_requests + issues
export ASAC_WEBHOOK_SECRET="devsecret"
```

### 3. Lancer le portail, le daemon webhook (`--enqueue`) et le worker

```bash
# Terminal 1 : portail (http://127.0.0.1:8080/)
asac portal --local --port 8080 --harness claude-code

# Terminal 2 : daemon webhook qui met en file sans bloquer la requête
asac daemon -f "$WORK/asac.yaml" --port 8081 --enqueue

# Terminal 3 : worker qui dépile et exécute les runs
asac worker -f "$WORK/asac.yaml"
```

### 4. Déclencher depuis un ticket (webhook GitHub simulé ou réel)

```bash
BODY='{"action":"opened","issue":{"number":42,"title":"Ajouter le calcul de TVA à 20% dans app/billing.py","body":"Ajouter vat(amount, rate=0.20) et total_with_vat(prices, rate=0.20) avec tests unitaires.","html_url":"https://github.com/<TON-ORG>/<TON-REPO>/issues/42","user":{"login":"alice"},"labels":[{"name":"asac-enabled"}]}}'
SIG=$(python3 -c "import hmac, hashlib, sys; print('sha256=' + hmac.new(b'devsecret', sys.argv[1].encode(), hashlib.sha256).hexdigest())" "$BODY")

curl -i -X POST \
  -H "Content-Type: application/json" \
  -H "X-GitHub-Event: issues" \
  -H "X-Hub-Signature-256: $SIG" \
  -d "$BODY" \
  http://127.0.0.1:8081/webhooks/github
```

*(Tu peux aussi démarrer le même flux directement depuis le portail via **Runs → Start a run** en saisissant la demande dans le champ **Request**.)*

### 5. Suivre et approuver dans le portail jusqu'à la PR fusionnée

1. **Étape `requirements`** : Claude lit `REQUEST.md` et écrit `SPEC.md` (bloqué s'il touche `app/` ou `tests/` grâce à `scope.denyWritePaths`).
   → Dans le portail (**Decision Room**, persona **`po`**) : clique **View** sur `SPEC.md`, puis **Approve**.
2. **Étape `development`** : Claude implémente dans `app/billing.py` et ajoute les tests dans `tests/` (boucle `loop` automatique jusqu'à 3 tours si `tests-green` échoue), puis la gate `automated` évalue `auto-dev.rego`.
3. **Étape `review`** : passe de revue en lecture seule (`autonomy: readonly`, `denyWritePaths: ["app/**", "tests/**"]`).
   → Dans le portail (**Decision Room**) : clique **View** sur le code et les tests, puis **Approve** (`tech_lead` ou `admin`).
4. **Livraison PR/MR automatique (`__merge`)** :
   - ASAC pousse `asac/run_feature_github_42` sans `--force` (`branch.pushed`).
   - ASAC ouvre la PR sur GitHub (`cr.opened`) — le lien **MR/PR** apparaît en haut de la page du run.
   - ASAC ouvre la gate humaine de fusion **`gate_run_feature_github_42__merge`** liée au SHA exact poussé (`actionDigest`).
   - Approuve cette gate en **`po`** dans la Decision Room → ASAC vérifie que le commit de tête n'a pas bougé (sinon `gate.stale`), **fusionne la PR** (`cr.merged`) et **poste un commentaire dans le ticket #42** (`tracker.updated`).

---

## Runbook 2 — Tester 100 % en local (sans compte GitHub/GitLab)

```bash
export WORK="$(mktemp -d)/enterprise-showcase"
cp -R examples/enterprise-showcase "$WORK" && cd "$WORK"
cp asac.vars.yaml.example asac.vars.yaml
git init -q -b main && git add -A && git commit -qm "init"

# 1. Validation & évals de non-régression (P5)
asac validate
asac eval run --dir evals --harness fake --json

# 2. Portail local (http://127.0.0.1:8080/)
asac portal --local --port 8080 --harness fake

# 3. Vérification centrale (V1) sur une branche de run terminée
asac verify asac/<run_id> --protected main --pipeline feature --json
```

Pour tester le flux complet **ticket → push sur dépôt bare → ouverture MR → gate fusion → merge → retour ticket** de manière automatisée sans accès réseau :

```bash
GIT_CONFIG_GLOBAL=/dev/null pytest -q tests/test_parcours_c.py
```
