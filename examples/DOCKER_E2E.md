# Tester ASAC 100 % dans Docker (Zéro CLI développeur)

Ce runbook décrit comment lancer **l'ensemble de la chaîne ASAC dans Docker** :
- Le **portail web** tourne dans Docker (`http://127.0.0.1:8080/`).
- Le **daemon webhook** tourne dans Docker (`http://127.0.0.1:8090/`).
- Le **worker** tourne dans Docker, consomme la file PostgreSQL et exécute chaque étape du pipeline dans un **conteneur éphémère `asac-agent:0.1.0`** (`mode: delegate`, `execution: { runner: docker }`).
- **Zéro implication du développeur dans le CLI** : le déclenchement se fait depuis le portail (**Start a run** avec Request) ou via un webhook GitHub/GitLab/Jira ; la relecture des livrables, du rapport de l'agent (**Agent report**) et les validations de gates se font entièrement dans la **Decision Room** du portail.

---

## Architecture & invariants de sécurité

```text
  Navigateur (PO / Tech Lead)          GitHub / GitLab / Jira
              │                                  │
              ▼                                  ▼
   ┌─────────────────────┐            ┌─────────────────────┐
   │  portal (read_only) │            │  daemon (read_only) │
   │  /project:ro        │            │  /project:ro        │
   │  PAS de docker.sock │            │  PAS de docker.sock │
   │  PAS de clé LLM     │            │  PAS de clé LLM     │
   │  --enqueue          │            │  --enqueue          │
   └──────────┬──────────┘            └──────────┬──────────┘
              │          ┌──────────────┐        │
              └─────────►│  PostgreSQL  │◄───────┘
                         │ state + jobs │
                         └──────┬───────┘
                                │ poll
                                ▼
                    ┌───────────────────────┐
                    │   worker (isolé)      │
                    │   docker.sock (seul)  │
                    │   git worktree + PR   │
                    └───────────┬───────────┘
                                │ docker run --read-only --cap-drop ALL --user 10001:10001
                                ▼
                    ┌───────────────────────┐
                    │  asac-agent:0.1.0     │
                    │  (éphémère par étape) │
                    │  SEUL /work monté     │
                    │  (pas d'asac.yaml)    │
                    └───────────────────────┘
```

- `portal` et `daemon` n'ont **jamais** accès à `/var/run/docker.sock`, tournent en `read_only: true`, montent `/project:ro` et ne portent **aucune clé LLM**.
- Chaque conteneur `asac-agent:0.1.0` est jetable, non-root (`10001:10001`), `--read-only`, `--cap-drop ALL`, `--no-new-privileges`, et ne voit **que le worktree du run (`/work`)** — jamais `asac.yaml`, jamais `.asac/hooks/`, jamais `.git` du dépôt principal.

---

## Prérequis

- Docker Desktop / OrbStack / Colima démarré (`docker info` OK).
- Une clé LLM (`ANTHROPIC_API_KEY`, ou votre passerelle `ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN` + `ANTHROPIC_MODEL`).
- *(Optionnel — livraison PR/MR)* Un PAT GitHub/GitLab (`ASAC_VAULT_FORGE_TOKEN`).

---

## Lancement en 3 étapes (copier-coller)

Placez-vous à la racine du dépôt ASAC :

```bash
cd /Users/elmehditahri/workspace/perso/projects/asac
```

### Étape 1 — Construire l'image agent `asac-agent:0.1.0` (une seule fois)

```bash
docker build -t asac-agent:0.1.0 \
  --build-arg ASAC_VERSION=0.1.0 \
  --build-arg CLAUDE_CODE_VERSION=latest \
  src/asac/docker/agent
```

> **Note** : `--build-arg CLAUDE_CODE_VERSION=latest` garantit d'installer la dernière version publiée sur npm (ou figez une version précise comme `2.1.x`).

### Étape 2 — Préparer un dépôt projet de test avec `asac.docker.yaml`

```bash
# 1. Créer le dépôt de travail et le dossier d'état hôte (accessible à UID 10001)
rm -rf /tmp/asac-docker-repo /tmp/asac-docker-state
cp -R examples/enterprise-showcase /tmp/asac-docker-repo
cp /tmp/asac-docker-repo/asac.docker.yaml /tmp/asac-docker-repo/asac.yaml
mkdir -p /tmp/asac-docker-state
chmod -R a+rwx /tmp/asac-docker-repo /tmp/asac-docker-state

# 2. Initialiser Git (sur votre repo ou ce repo local de démo)
git -C /tmp/asac-docker-repo init -b main
git -C /tmp/asac-docker-repo config user.name "ASAC Demo"
git -C /tmp/asac-docker-repo config user.email "demo@asac.local"
git -C /tmp/asac-docker-repo add -A
git -C /tmp/asac-docker-repo commit -m "chore: initial showcase for docker e2e"
```

> **Livraison GitHub/GitLab réelle (optionnel)** : si vous voulez pousser une vraie branche et ouvrir une vraie PR, créez `/tmp/asac-docker-repo/asac.vars.yaml` (non commité) :
> ```yaml
> tool: claude-code
> deliver: true
> merge_role: product_owner
> forge_kind: github
> forge_repo: <owner>/<repo>
> forge_token: ${vault.forge/token}
> tracker_kind: github
> tracker_project: <owner>/<repo>
> tracker_token: ${vault.forge/token}
> ```
> Et configurez le remote `origin` (`git -C /tmp/asac-docker-repo remote add origin https://github.com/<owner>/<repo>.git`). Sans `deliver: true`, tout le pipeline (`requirements` → `development` → `review`) s'exécute localement dans Docker jusqu'à `completed`.

### Étape 3 — Démarrer toute la stack Docker (`postgres` + `portal` + `daemon` + `worker`)

```bash
export ASAC_PROJECT_DIR="$HOME/asac-docker-demo/repo"
export ASAC_HOST_STATE_DIR="$HOME/asac-docker-demo/state"
export POSTGRES_PASSWORD="choose-a-local-dev-password"

# Renseignez vos identifiants LLM (Anthropic direct OU passerelle entreprise)
export ANTHROPIC_API_KEY="sk-ant-..."
# Optionnel — passerelle / modèle personnalisé :
# export ANTHROPIC_BASE_URL="https://..."
# export ANTHROPIC_AUTH_TOKEN="..."
# export ANTHROPIC_MODEL="..."

# Optionnel — livraison PR/MR GitHub/GitLab :
# export ASAC_VAULT_FORGE_TOKEN="ghp_..."

docker compose -f compose.docker-e2e.yaml up --build -d
```

Vérifier que les 4 services sont démarrés :

```bash
docker compose -f compose.docker-e2e.yaml ps
docker compose -f compose.docker-e2e.yaml logs -f worker portal
```

---

## Scénario d'utilisation (100 % navigateur — Zéro CLI)

1. **Ouvrir le portail** : [http://127.0.0.1:8080/](http://127.0.0.1:8080/)
   - Connectez-vous avec le persona **Dev PO** (`product_owner`).
2. **Démarrer un run** :
   - Ouvrez le projet **enterprise** → onglet **Runs** → cliquez sur **Start a run**.
   - Choisissez le pipeline `feature`.
   - Dans **Request**, saisissez la demande (ex. : `Ajouter le calcul de TVA à 20% dans app/pricing.py avec tests unitaires dans tests/test_pricing.py`).
   - Cliquez sur **Start**.
3. **Exécution automatique en conteneur `asac-agent`** :
   - Le portail enregistre `run.created` + `REQUEST.md` et place le job dans PostgreSQL (`run.enqueued`) **sans toucher au dépôt**.
   - Dans les 1,5 s suivantes, le `worker` réclame le job, crée le worktree isolé, lance un conteneur éphémère `asac-agent:0.1.0` pour l'étape `requirements`, vérifie le hook `spec-present` et le confinement `denyWritePaths: ["app/**", "tests/**"]`, commite `SPEC.md`, puis ouvre la gate `product_owner`.
4. **Valider `requirements` (PO)** :
   - Allez dans la **Decision Room**.
   - Consultez **SPEC.md** (bouton **View**) et l'**Agent report**, puis cliquez sur **Approve**.
   - Le portail remet automatiquement le run en file (`run.enqueued`) ; le `worker` lance un nouveau conteneur `asac-agent` pour `development` (avec boucle `loop` jusqu'à 3 tours sur `tests-green` + gate automatique `auto-dev.rego`), puis un troisième conteneur `asac-agent` en mode lecture seule (`--permission-mode plan`) pour `review` !
5. **Valider `review` (Tech Lead)** :
   - Déconnectez-vous → connectez-vous avec le persona **Dev Tech Lead** (`tech_lead`).
   - Dans la **Decision Room**, consultez les fichiers modifiés, le diff et l'**Agent report** du reviewer, puis cliquez sur **Approve**.
   - Si `deliver: true` est activé, le `worker` pousse la branche, ouvre la PR/MR et ouvre la gate finale de fusion (`merge_role: product_owner`) ; le PO clique **Approve** pour fusionner la PR depuis le portail.

---

## Déclenchement 100 % automatique par webhook (sans même cliquer Start)

Le service `daemon` écoute sur `http://127.0.0.1:8090/webhooks/github` (secret par défaut `devsecret`, configurable via `ASAC_WEBHOOK_SECRET`). Un événement GitHub `issues` (`action: opened`, label `asac-enabled`) déclenche automatiquement le pipeline `feature` en plaçant un job pour le `worker` :

```bash
PAYLOAD='{"action":"opened","issue":{"number":42,"title":"Ajouter le calcul de TVA à 20%","body":"Calculer TTC = HT * 1.20 dans app/pricing.py avec tests.","labels":[{"name":"asac-enabled"}],"user":{"login":"po-user"}}}'
SIG="sha256=$(printf '%s' "$PAYLOAD" | openssl dgst -sha256 -hmac "devsecret" | awk '{print $NF}')"

curl -sS -X POST http://127.0.0.1:8090/webhooks/github \
  -H "Content-Type: application/json" \
  -H "X-GitHub-Event: issues" \
  -H "X-Hub-Signature-256: $SIG" \
  -d "$PAYLOAD"
```

Le run `run_feature_github_42` apparaît immédiatement dans le portail, exécuté par le `worker` dans des conteneurs `asac-agent:0.1.0`.

---

## Test ultra-rapide sans clé LLM (`fake` harness)

Pour vérifier toute la tuyauterie Docker (`postgres` + `portal` + `daemon` + `worker`) en 10 secondes sans consommer de tokens LLM :

```bash
ASAC_HARNESS=fake ASAC_RUNNER=fake \
  docker compose -f compose.docker-e2e.yaml up --build -d
```

---

## Tester les nouvelles features dans Docker (`Spec Studio` IA, Multi-projets & `asac-llm-proxy`)

1. **Activer le `grill-me` IA dans `Spec Studio` (mode API readonly)** :
   Le conteneur `portal` n'a pas le binaire `claude`. Pour activer le `grill-me` IA live dans le chat web sans exposer `docker.sock`, passez un endpoint LLM/gateway (ex. votre passerelle DSI ou `asac-llm-proxy`) :
   ```bash
   export ASAC_SPEC_GRILLER_MODE=api
   export ASAC_LLM_BASE_URL="https://votre-gateway-llm.internal"
   export ASAC_LLM_API_KEY="..."
   docker compose -f compose.docker-e2e.yaml up -d portal
   ```
2. **Démarrer le sidecar gouverné `asac-llm-proxy` (Phase 5)** :
   ```bash
   export ASAC_UPSTREAM_API_KEY="$ANTHROPIC_API_KEY"
   docker compose -f compose.docker-e2e.yaml --profile proxy up --build -d
   curl -sS http://127.0.0.1:8095/healthz
   ```
3. **Worker multi-projets dynamique (Phase 1)** :
   Le service `worker` tourne déjà avec `--multi-project --data=/state/portal`. Tout nouveau projet ajouté depuis le portail (ou via le wizard **Onboard new project**) est automatiquement pris en charge sans redémarrer le worker.

---

## Arrêt et nettoyage

```bash
docker compose -f compose.docker-e2e.yaml down -v
rm -rf /tmp/asac-docker-repo /tmp/asac-docker-state
```
