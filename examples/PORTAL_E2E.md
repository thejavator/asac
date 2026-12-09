# Tester ASAC de bout en bout avec le portail web

Ce guide présente trois parcours pour tester ASAC de bout en bout avec son portail web.
Le frontend React est déjà précompilé dans `src/asac/portal/spa` : Node/npm n'est pas requis pour lancer le portail.

> **Prérequis** : depuis la racine du dépôt, utilise `uv run asac` ou `.venv/bin/asac` (noté `asac` ci-dessous).
> Pour l'état exact de ce qui est prouvé vs testé avec des doubles, voir [docs/project/status.md](../docs/project/status.md).

---

## Option 1 — Parcours E2E rapide en local (`asac portal --local`, sans clé LLM)

Permet de valider tout le cycle **projet → run → demande (`REQUEST.md`) → soumission → Decision Room → contrôle de rôle → audit → overview** en 2 minutes, sans Docker ni OIDC.

### 1. Créer un projet de démonstration Git

```bash
mkdir -p /tmp/asac-demo && cd /tmp/asac-demo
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

*(Variante : utilise `--template bugfix-tdd` pour tester le Golden Path TDD qui verrouille `tests/**` pendant l'étape `fix` via `scope.denyWritePaths`.)*

### 2. Lancer le portail en mode local (Terminal 1)

```bash
cd /tmp/asac-demo
asac portal --local --port 8080 --harness fake
```

Ouvre **http://127.0.0.1:8080/** dans ton navigateur. L'écran de connexion propose quatre personas locaux :
- **Developer (`dev`)** : lancer des runs, proposer des brouillons de pipeline
- **Product owner (`po`)** : approuver ou rejeter les gates `product_owner` dans la Decision Room
- **Auditor (`auditor`)** : consulter et exporter l'audit CSV
- **Admin (`admin`)** : gérer les projets et les règles de gouvernance

### 3. Dérouler le scénario complet (Terminal 2 + Navigateur)

1. **Démarrer un run** (depuis le portail via *Runs → Start run*, ou depuis la CLI — le mode `--local` lit le même état SQLite) :
   ```bash
   cd /tmp/asac-demo
   asac apply -p feature --harness fake --run-id demo1 \
     --request "Ajouter le calcul de TVA à 20%"
   ```

2. **Produire la spécification dans le worktree isolé et soumettre l'étape `requirements`** :
   ```bash
   cat .asac-state/worktrees/demo2/REQUEST.md
   cat > .asac-state/worktrees/demo2/SPEC.md <<'EOF'
   # Spec TVA 20%

   ## Acceptance criteria
   - `vat(100)` retourne `20.0`
   EOF
   asac submit demo1 --by dev
   ```
   Les hooks `no-secrets` et `spec-present` s'exécutent, le commit d'étape est créé et la gate `gate_demo1_requirements` s'ouvre.

3. **Tester la Decision Room et la séparation des rôles** :
   - Connecte-toi en **`dev`** et tente d'approuver la gate : le serveur refuse (`gate.denied` enregistré dans l'audit, car le rôle exigé est `product_owner`).
   - Reconnecte-toi en **`po`** et **approuve** la gate : le run reprend automatiquement sur l'étape `development`.

4. **Terminer l'étape `development` et contrôler les preuves** :
   ```bash
   echo "def vat(x): return x * 0.2" > .asac-state/worktrees/demo1/vat.py
   asac submit demo1 --by dev
   ```
   - Approuve `gate_demo1_development` en **`po`** dans le portail → le run passe `completed`.
   - Consulte **`/app/overview`** et **`Audit`** (chaîné par hash `prev_hash` → `entry_hash`).
   - Vérifie indépendamment la branche depuis les règles de la branche protégée :
     ```bash
     asac verify asac/demo1 --protected main
     ```

---

## Option 2 — Mode plateforme multi-projets, webhooks et worker (`ASAC_ENV=dev`)

Permet de tester le parcours **ticket → daemon webhook (`--enqueue`) → file de jobs → worker → portail** ainsi que la gouvernance d'organisation (L0 / G0).

```bash
# Terminal 1 : portail multi-projets en mode dev (personas activés)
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

Points à tester dans ce mode :
- Envoyer un webhook signé Jira, GitHub ou GitLab vers `http://127.0.0.1:8081/webhooks/{jira|github|gitlab}` : le daemon met le run en file et le worker le traite.
- Connecté en **`admin`** sur le portail, inspecter/configurer le plancher d'organisation (`GET/PUT /api/v1/governance/floor`) et le profil projet (`GET/PUT /api/v1/projects/demo/governance`) : toute tentative d'affaiblir le plancher renvoie HTTP `422`.

---

## Option 3 — Avec un vrai agent (`claude-code`) ou Docker Compose

### Avec Claude Code
Remplace `--harness fake` par `--harness claude-code` (avec `ANTHROPIC_API_KEY` configuré et, si souhaité, `autorun: true` dans `asac.vars.yaml`). Pour les étapes `mode: delegate`, ajoute `runner_kind: docker` dans `asac.vars.yaml` (voir [docs/guides/delegate.md](../docs/guides/delegate.md)).

#### Lancer une étape manuellement dans le terminal avec `claude -p` (mode `assist`)
Quand une étape s'arrête en `handoff` (ex. `demo1`, étape `requirements` ou `development`), ASAC a déjà préparé le worktree, monté `CLAUDE.md` + le skill dans `.claude/skills/`, et généré le brief dans `.asac-state/briefs/<run_id>/<step>.md`. Tu peux exécuter Claude en une seule commande depuis le worktree puis soumettre :

```bash
# Exemple pour le run `demo1` et l'étape en cours (`requirements` ou `development`)
RUN_ID=demo2
STEP=development

(
  cd "/tmp/asac-demo/.asac-state/worktrees/$RUN_ID" && \
  claude -p "$(cat "/tmp/asac-demo/.asac-state/briefs/$RUN_ID/$STEP.md")" \
    --permission-mode acceptEdits
)

# Une fois que Claude a terminé, soumets l'étape pour lancer les hooks et ouvrir la gate :
cd /tmp/asac-demo && asac submit "$RUN_ID" --by dev
```

*(Pour une étape en lecture seule / revue, remplace `--permission-mode acceptEdits` par `--permission-mode plan`. Pour obtenir la sortie JSON avec le coût comme le fait ASAC en interne, ajoute `--output-format json`.)*

#### Lancer une étape manuellement dans le terminal avec `claude -p` (mode `assist`)
Quand une étape s'arrête en `handoff` (ex. `demo1`, étape `requirements` ou `development`), ASAC a déjà préparé le worktree, monté `CLAUDE.md` + le skill dans `.claude/skills/`, et généré le brief dans `.asac-state/briefs/<run_id>/<step>.md`. Tu peux exécuter Claude en une seule commande depuis le worktree puis soumettre :

```bash
# Exemple pour le run `demo1` et l'étape en cours (`requirements` ou `development`)
RUN_ID=demo1
STEP=development

(
  cd "/tmp/asac-demo/.asac-state/worktrees/$RUN_ID" && \
  claude -p "$(cat "/tmp/asac-demo/.asac-state/briefs/$RUN_ID/$STEP.md")" \
    --permission-mode acceptEdits
)

# Une fois que Claude a terminé, soumets l'étape pour lancer les hooks et ouvrir la gate :
cd /tmp/asac-demo && asac submit "$RUN_ID" --by dev
```

*(Pour une étape en lecture seule / revue, remplace `--permission-mode acceptEdits` par `--permission-mode plan`. Pour obtenir la sortie JSON avec le coût comme le fait ASAC en interne, ajoute `--output-format json`.)*

### Avec Docker Compose (`compose.yaml`, Postgres + portail)
```bash
docker compose up --build
```

> **Limite connue** ([docs/project/status.md](../docs/project/status.md)) : l'image Docker du portail n'embarque pas `git`. Un run ayant besoin de `git` pour créer son worktree, les runs démarrés depuis le portail dans Docker sont refusés ; lance le portail ou la CLI sur une machine disposant de `git` connectée à la même base Postgres (`ASAC_DATABASE_URL`).
