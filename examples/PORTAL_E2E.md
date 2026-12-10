# Runbook maître : tester ASAC de bout en bout (CLI + Portail + toutes les fonctionnalités)

Ce runbook couvre tous les cas de test de bout en bout, du démarrage local rapide jusqu'aux capacités entreprise (livraison MR/PR, gouvernance L0/G0, `denyWritePaths`, `asac eval run`, vérification centrale V1–V5, bundles Ed25519, registre signé, concurrence L5 bis et graphes L1–L2).

Le frontend React est déjà précompilé dans `src/asac/portal/spa` : Node/npm n'est pas requis pour lancer le portail.

> **Prérequis terminal** (depuis la racine du dépôt ASAC) :
> ```bash
> export ASAC_REPO="$(pwd)"
> export PATH="$ASAC_REPO/.venv/bin:$PATH"
> which asac && asac version
> ```
> Pour le statut exact (**Proven** vs **Works**), voir [docs/project/status.md](../docs/project/status.md).

---

## Scénario A — Parcours local complet avec le portail (`--local`), lecture des livrables et reprise d'un run en échec

Teste : `asac init`, `--request` (`REQUEST.md`), worktree isolé, hooks bloquants, Decision Room, contrôle de rôle (`gate.denied`), **prévisualisation inline des livrables (View)**, **reprise d'un run en échec (Resume run)** et `/app/overview`.

### 1. Créer un projet de démonstration Git

```bash
rm -rf /tmp/asac-demo && mkdir -p /tmp/asac-demo && cd /tmp/asac-demo
git init -b main

asac init . --template feature --name demo
cat > asac.vars.yaml <<'EOF'
tool: claude-code
EOF

mkdir -p tests
touch tests/__init__.py
cat > tests/test_demo.py <<'EOF'
import unittest


class DemoTest(unittest.TestCase):
    def test_ok(self) -> None:
        self.assertEqual(2 + 2, 4)
EOF

git add . && git commit -m "init demo"
asac validate
```

### 2. Lancer le portail en mode local (Terminal 1)

```bash
cd /tmp/asac-demo
asac portal --local --port 8080 --harness fake
```

Ouvre **http://127.0.0.1:8080/** et choisis un persona (`dev`, `po`, `auditor`, `admin`).

### 3. Lancer un run avec demande structurée et tester les hooks + livrables (Terminal 2)

```bash
cd /tmp/asac-demo
asac apply -p feature --harness fake --run-id demo1 \
  --request "Ajouter le calcul de TVA à 20%"
```

1. **Vérifier `REQUEST.md` et soumettre l'étape `requirements`** :
   ```bash
   cat .asac-state/worktrees/demo1/REQUEST.md
   cat > .asac-state/worktrees/demo1/SPEC.md <<'EOF'
   # Spec TVA 20%

   ## Acceptance criteria
   - `vat(100)` retourne `20.0`
   EOF
   asac submit demo1 --by dev
   ```
   *(Astuce : si tu omets `Acceptance criteria`, le hook `spec-present` bloque proprement avec explication.)*

2. **Tester la Decision Room + lecture inline du livrable + séparation des rôles** :
   - Connecte-toi en **`dev`** : ouvre **Decision Room** → la gate `gate_demo1_requirements` est visible en lecture seule (et toute tentative API renvoie `403` + `gate.denied`).
   - Connecte-toi en **`po`** : sous **What this step changed**, clique sur **View** à côté de `SPEC.md` pour lire la spec directement dans le portail, puis clique sur **Approve**. Le run avance vers `development`.

3. **Terminer `development` et consulter les livrables** :
   ```bash
   cat > .asac-state/worktrees/demo1/vat.py <<'EOF'
   def vat(amount: float) -> float:
       return round(amount * 0.20, 2)
   EOF
   cat > .asac-state/worktrees/demo1/tests/test_vat.py <<'EOF'
   import unittest
   from vat import vat


   class VatTest(unittest.TestCase):
       def test_vat_20(self) -> None:
           self.assertEqual(vat(100), 20.0)
   EOF
   asac submit demo1 --by dev
   ```
   - Dans le portail (**Decision Room** en **`po`**) : clique sur **View** pour inspecter `vat.py` et `tests/test_vat.py`, puis **Approve** → run `completed`.
   - Ouvre le run `demo1` → onglet **Deliverables** : **View** sur `SPEC.md`, `vat.py`, `REQUEST.md` + onglets **Evidence**, **Audit** et **`/app/overview`**.

### 4. Tester le bouton « Resume run » depuis le portail (run en échec)

1. Crée un échec volontaire (ex. mauvais nom d'outil `tool: claude` dans `asac.vars.yaml`) et démarre un run depuis le portail (**Runs → Start run**) → le run passe `failed` (`harness 'claude' has no adapter`).
2. Corrige `asac.vars.yaml` (`tool: claude-code`) — et redémarre le portail avec `--harness fake` ou `--harness claude-code`.
3. Ouvre la page du run en échec dans le portail et clique sur **Resume run** : l'étape `failed` est relancée sans perdre les étapes/gates déjà validées (`run.resumed` dans l'audit).

---

## Scénario B — Livraison automatique MR/PR et gate de fusion (`deliver: true`)

Aucune étape supplémentaire n'est à ajouter dans `asac.yaml` : la livraison est pilotée par la plateforme hors sandbox.

Ajoute dans `/tmp/asac-demo/asac.vars.yaml` (ou depuis **Variables** dans le portail) :

```yaml
tool: claude-code
deliver: true
merge_role: product_owner
forge_kind: github                # ou gitlab, gitea, forgejo, bitbucket, azure_devops
forge_repo: mon-org/mon-repo      # GitLab: groupe/projet
forge_token: ${vault.forge/token}
# forge_api: https://gitlab.entreprise.com/api/v4   # si self-hosted
```

Puis démarre le portail ou la CLI avec le jeton en environnement (jamais sur disque) :

```bash
export ASAC_VAULT_FORGE_TOKEN="ghp_..."   # ou glpat-...
asac portal --local --port 8080 --harness fake
```

À la validation de la dernière étape (`development`), ASAC :
1. pousse `asac/<run_id>` sans `--force` (`branch.pushed`) ;
2. ouvre la MR/PR vers la branche par défaut (`cr.opened`) ;
3. ouvre la gate humaine de fusion `gate_<run_id>__merge` liée au condensé `(repo, mr, head_sha)` ;
4. fusionne après approbation (si un nouveau commit arrive entre-temps sur la branche, l'approbation devient `gate.stale` et repasse `pending`).

*(Sans forge réelle, tu peux exécuter le test bout-en-bout complet sur un dépôt Git bare + double HTTP : `GIT_CONFIG_GLOBAL=/dev/null pytest -q tests/test_parcours_c.py`.)*

---

## Scénario C — Mode plateforme multi-projets, webhooks, worker et gouvernance L0 / G0

Teste : portail multi-projets (`ASAC_ENV=dev`), `asac daemon --enqueue`, `asac worker`, plancher d'organisation (G11), refus serveur des jetons de service (G12) et quatre-yeux.

```bash
# Terminal 1 : portail multi-projets avec personas de dev
ASAC_ENV=dev asac portal \
  --host 127.0.0.1 --port 8080 \
  --data /tmp/asac-portal-data \
  --project demo=/tmp/asac-demo/asac.yaml \
  --harness fake

# Terminal 2 : daemon webhook qui met les runs en file
ASAC_WEBHOOK_SECRET=devsecret asac daemon \
  -f /tmp/asac-demo/asac.yaml --port 8081 --enqueue

# Terminal 3 : worker qui dépile et exécute les runs
asac worker -f /tmp/asac-demo/asac.yaml
```

### Vérifier les contrôles L0 / G0 sur l'API du portail

1. **Refus serveur d'un jeton de service (G12)** — doit renvoyer `403` et auditer `gate.denied` :
   ```bash
   curl -i -X POST \
     -H "Authorization: Bearer svc-automation-token" \
     -H "Content-Type: application/json" \
     -d '{"decision":"approve","comment":"auto"}' \
     http://127.0.0.1:8080/api/v1/projects/demo/gates/gate_demo1_requirements/decision
   ```
2. **Plancher d'organisation inviolable (G11)** : connecté en `admin`, `GET /api/v1/governance/floor` affiche les gates obligatoires (`["pr_merge"]`), les chemins sensibles (`deploy/`, `auth/`, `policy/`, `**/migrations/**`) et `max_auto_diff_lines` (`400`). Toute tentative de `PUT /api/v1/projects/demo/governance` qui tente de passer `pr_merge` à `auto` renvoie HTTP **`422`**.

---

## Scénario D — Confinement `scope.denyWritePaths` (`bugfix-tdd`) et `asac eval run`

### 1. Tester le Golden Path `bugfix-tdd` (P3)

```bash
rm -rf /tmp/asac-bugfix && mkdir -p /tmp/asac-bugfix && cd /tmp/asac-bugfix
git init -b main
asac init . --template bugfix-tdd --name bugfix-demo
cp asac.vars.yaml.example asac.vars.yaml
mkdir -p app tests && touch tests/__init__.py
printf 'def add(a, b):\n    return a - b\n' > app/calc.py
printf 'import unittest\nfrom app.calc import add\nclass T(unittest.TestCase):\n    def test_add(self): self.assertEqual(add(2, 3), 5)\n' > tests/test_calc.py
git add . && git commit -m "init buggy repo"
asac validate
asac plan -p bugfix
```

Dans `asac.yaml`, l'étape `fix` déclare `scope: { denyWritePaths: ["tests/**"] }` :
- si l'agent (ou un dev en `assist`) modifie un fichier sous `tests/` pendant `fix`, le moteur bloque avec `scope.violated` (code `3`) ;
- côté sandbox `srt`, `tests/**` est aussi injecté dans `filesystem.denyWrite`.

### 2. Tester le harnais d'évaluations de non-régression (`asac eval run`, P5)

```bash
mkdir -p /tmp/asac-demo/evals
cat > /tmp/asac-demo/evals/smoke.json <<'EOF'
{
  "id": "smoke-feature-spec-guard",
  "description": "Vérifie que spec-present bloque tant que SPEC.md est absent",
  "pipeline": "feature",
  "request": "Add healthcheck endpoint",
  "expected_exit": 3
}
EOF

asac eval run -f /tmp/asac-demo/asac.yaml --dir /tmp/asac-demo/evals --harness fake --out /tmp/eval-baseline.json
# Comparer une nouvelle exécution à la baseline :
asac eval run -f /tmp/asac-demo/asac.yaml --dir /tmp/asac-demo/evals --harness fake --baseline /tmp/eval-baseline.json --json
```

---

## Scénario E — Vérification centrale (`asac verify`), bundles Ed25519, traces V4 et attestations DSSE V5

### 1. Générer une paire de clés Ed25519 et un bundle signé d'organisation

```bash
python3 - <<'EOF'
from pathlib import Path
from asac.governance.bundle import (
    BudgetCeilings, CapabilityRequirement, GovernanceBundle, generate_keypair, sign_bundle,
)

priv, pub = generate_keypair()
Path("/tmp/org.key").write_bytes(priv)
Path("/tmp/org.pub").write_bytes(pub)

bundle = GovernanceBundle(
    version="2026.12.1",
    tenant_id="acme",
    expires_at="2027-01-01T00:00:00Z",
    key_id="acme-2026",
    budget_ceilings=BudgetCeilings(max_cost_usd=20.0),
    capability_requirements={
        "implementation": CapabilityRequirement(min_gate_type="human")
    },
)
Path("/tmp/org-bundle.json").write_text(sign_bundle(bundle, priv).model_dump_json(indent=2))
print("Wrote /tmp/org.key, /tmp/org.pub, /tmp/org-bundle.json")
EOF
```

### 2. Valider un projet contre le bundle (fusion stricte `ASAC029`)

```bash
asac validate -f /tmp/asac-demo/asac.yaml --bundle /tmp/org-bundle.json --pubkey /tmp/org.pub
```

### 3. Rejouer la vérification centrale + signer une attestation in-toto / DSSE + vérifier

```bash
cd /tmp/asac-demo

# Vérifie la branche asac/demo1 avec les règles de main + bundle signé + produit une attestation DSSE
asac verify asac/demo1 \
  --protected main \
  --bundle /tmp/org-bundle.json --pubkey /tmp/org.pub \
  --project-id demo --tenant-id acme \
  --sign-key /tmp/org.key --key-id acme-2026 \
  --attestation-out /tmp/demo1.attestation.dsse.json \
  --json

# Vérifie l'attestation avec la seule clé publique de l'organisation (exit 0 = VALID, exit 3 = INVALID)
SHA=$(git rev-parse asac/demo1)
asac attest verify /tmp/demo1.attestation.dsse.json --pubkey /tmp/org.pub --sha "$SHA"
```

Pour tester une **branche hostile**, modifie `asac.yaml` ou un hook dans une branche dérivée et relance `asac verify` : le vérifieur rejette avec le code de sortie **`3`** (règles lues depuis `main` via `git archive`).

Les templates CI protégés (V2) sont dans `src/asac/templates/ci/` et documentés dans [docs/guides/verification-ci.md](../docs/guides/verification-ci.md).

---

## Scénario F — Registre d'entreprise signé (`asac registry`)

```bash
mkdir -p /tmp/my-skill
cat > /tmp/my-skill/SKILL.md <<'EOF'
# OWASP SQL Review
Verify every SQL query uses bound parameters.
EOF

# Publier un skill signé Ed25519 (immuable + digest SHA-256)
asac registry publish /tmp/my-skill platform/sql-review@1.0.0 \
  --registry /tmp/asac-registry \
  --kind skill \
  --description "OWASP SQL injection review" \
  --sign-key /tmp/org.key

# Rechercher dans le registre
asac registry search sql --registry /tmp/asac-registry

# Installer avec vérification obligatoire de signature et digest
asac registry install platform/sql-review@1.0.0 \
  --registry /tmp/asac-registry \
  --pubkey /tmp/org.pub \
  --dest /tmp/installed-sql-review
```

---

## Scénario G — Expressivité L1–L2 (`next`/`when`/`ASAC030`, `fork`/`rewind`) et concurrence L5 bis

1. **Validation statique `ASAC030` d'un cycle non borné** : si une étape déclare `next` formant un cycle sans `maxVisits`, `asac validate` le refuse immédiatement avec le code `ASAC030` (G8).
2. **Rejouer les scénarios automatisés complets** (concurrence L5 bis, rebase sur base mouvante avec invalidation `gate.stale`, `fork`/`rewind` avec invalidation G1, graphe `next`/`when`/`goalGate`, traces chaînées V4) :
   ```bash
   cd "$ASAC_REPO"
   GIT_CONFIG_GLOBAL=/dev/null .venv/bin/python -m pytest -q \
     tests/test_parcours_c.py \
     tests/test_governance_l0_g0.py \
     tests/test_evidence_evals_scope.py \
     tests/test_verify_and_bundles.py \
     tests/test_verification_v2_v5.py \
     tests/test_concurrency_l5bis.py \
     tests/test_registry_and_templates.py \
     tests/test_checkpoints_and_graph.py \
     tests/test_api.py
   ```

---

## Scénario H — Avec un vrai agent (`claude-code`) ou Docker Compose

### Avec Claude Code (`assist` manuel, `autorun` ou `delegate` Docker)
- **Automatique local (`autorun`)** : mets `autorun: true` dans `asac.vars.yaml` (ou `ASAC_AUTORUN=1`) et passe `--harness claude-code`. ASAC lance lui-même `claude -p` dans la sandbox `srt` (macOS) puis exécute les hooks et ouvre la gate.
- **Délégué en conteneur (`mode: delegate`)** : ajoute `runner_kind: docker` dans `asac.vars.yaml` (voir [docs/guides/delegate.md](../docs/guides/delegate.md)).
- **Lancer une étape manuellement dans le terminal avec `claude -p` (mode `assist`)** :
  ```bash
  RUN_ID=demo1
  STEP=development

  (
    cd "/tmp/asac-demo/.asac-state/worktrees/$RUN_ID" && \
    claude -p "$(cat "/tmp/asac-demo/.asac-state/briefs/$RUN_ID/$STEP.md")" \
      --permission-mode acceptEdits
  )

  cd /tmp/asac-demo && asac submit "$RUN_ID" --by dev
  ```
  *(Pour une étape en lecture seule / revue, remplace `--permission-mode acceptEdits` par `--permission-mode plan` ; ajoute `--output-format json` pour obtenir le rapport structuré avec coût.)*

### Avec Docker Compose (`compose.yaml`, Postgres + portail)
```bash
docker compose up --build
```

> **Limite connue** ([docs/project/status.md](../docs/project/status.md)) : l'image Docker du portail n'embarque pas `git`. Un run ayant besoin de `git` pour créer son worktree, les runs démarrés depuis le portail dans Docker sont refusés ; lance le portail ou la CLI sur une machine disposant de `git` connectée à la même base Postgres (`ASAC_DATABASE_URL`).
