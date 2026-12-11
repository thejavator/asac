# SDD Studio Demo — `grill-me` IA readonly, Mémoire L9 & Routage L4 / Proxy (Phases 2 bis & 5)

Ce projet d'exemple permet de tester de bout en bout :
- **Phase 2 bis — Atelier SDD (`Specs & Chat`)** : sessions `grill-me` pilotées par un vrai analyste IA en lecture seule (`claude -p --permission-mode plan` ou API directe via `ModelGateway`), escalade PO ↔ Dev, gel cryptographique `spec_sha256` et lancement de run confirmé (`sdd-feature` avec composition multi-skills `skills: [grill-me, write-a-prd, vertical-slice]`).
- **Phase 2 bis — Mémoire gouvernée (L9)** : proposition de conventions projet, revue/approbation par le Tech Lead et vérification que seules les notes `approved` sont injectées dans `Spec Studio`.
- **Phase 5 — Routage multi-modèles (L4) & `asac-llm-proxy`** : table `routing:` dans `asac.vars.yaml`, séparation auteur/critique G6 (`anthropic` vs `mistral`), `asac models list|test`, et sidecar gouverné `asac proxy` (tokens éphémères, DLP, budget HTTP `429`, métriques P8 `verified`).

---

## Préparation (copier-coller)

```bash
export PATH="/Users/elmehditahri/workspace/perso/projects/asac/.venv/bin:$PATH"

rm -rf /tmp/asac-sdd-demo
cp -R examples/sdd-studio-demo /tmp/asac-sdd-demo
cp /tmp/asac-sdd-demo/asac.vars.yaml.example /tmp/asac-sdd-demo/asac.vars.yaml

git -C /tmp/asac-sdd-demo init -b main
git -C /tmp/asac-sdd-demo config user.name "ASAC Demo"
git -C /tmp/asac-sdd-demo config user.email "demo@asac.local"
git -C /tmp/asac-sdd-demo add -A
git -C /tmp/asac-sdd-demo commit -m "chore: initial sdd studio demo"

# Valider le manifeste multi-skills (`agent.skills`) et la couche 2
asac validate -f /tmp/asac-sdd-demo/asac.yaml
```

---

## Scénario 1 — Mémoire gouvernée (L9) + `Specs & Chat` (`grill-me` IA live)

1. **Démarrer le portail local** :
   ```bash
   # Mode live avec Claude Code (lecture seule `--permission-mode plan`) :
   asac portal --local -f /tmp/asac-sdd-demo/asac.yaml --harness claude-code --port 8080

   # OU mode API directe (sans CLI claude) :
   # export ANTHROPIC_API_KEY="sk-ant-..."
   # ASAC_SPEC_GRILLER_MODE=api asac portal --local -f /tmp/asac-sdd-demo/asac.yaml --port 8080

   # OU mode hors-ligne déterministe (sans clé ni tokens) :
   # ASAC_SPEC_GRILLER_MODE=deterministic asac portal --local -f /tmp/asac-sdd-demo/asac.yaml --harness fake --port 8080
   ```
2. **Ouvrir [http://127.0.0.1:8080/](http://127.0.0.1:8080/)**, se connecter en **Product Owner** :
   - Aller dans **Memory** → proposer une convention :
     - Titre : `Appliquer la remise avant TVA`
     - Corps : `Toute remise doit être calculée sur le montant HT arrondi au centime avant d'appliquer vat(). Ne jamais modifier subtotal() ni vat().`
     - Vérifier son statut `pending` et que le PO ne peut pas l'approuver seul.
3. **Passer en Tech Lead** → onglet **Memory** → cliquer **Approve & promote**.
   - Proposer une seconde note et la laisser `pending` (pour vérifier qu'elle n'est **pas** injectée dans le prompt IA).
4. **Ouvrir `Specs & Chat` → cliquer `New SDD Spec`** :
   - Titre : `Ajouter des paliers de remise fidélité`
   - Request : `Ajouter apply_loyalty_discount(prices, tier) dans app/discounts.py avec des paliers bronze/silver/gold.`
   - **Observer Round 1** : l'analyste IA readonly inspecte `app/discounts.py` + `tests/test_discounts.py` et la note L9 approuvée, puis génère des questions ciblées (`Q1` PO, `Q2` Tech Lead), met à jour `INTENT.md` / `SPEC.md` / `PLAN.md` et affiche le coût cumulé (`$0.0xxx`).
5. **Itérer dans le chat & escalader** :
   - Poster une précision dans le fil de discussion (ex. : `Bronze = 5%, Silver = 10%, Gold = 15%, cumul interdit`).
   - Observer Round 2 (réponse IA + raffinement du contrat).
   - Cliquer **Escalate to Dev (Inbox)** sur une question technique → vérifier que le statut passe à `needs_dev`.
   - Cliquer **Ask AI analyst** pour lancer un round de vérification supplémentaire.
6. **Figer la spec & lancer le run** :
   - Résoudre toutes les questions ouvertes → le statut passe à `ready` avec un digest `sha256:...`.
   - Dans la carte **Confirm & launch governed run**, sélectionner `sdd-feature` → cliquer **Confirm & launch run**.
   - Le run démarre avec le contrat figé `SPEC.md + PLAN.md` injecté comme `REQUEST.md`.

---

## Scénario 2 — Routage multi-modèles L4 (`asac models`) & Sidecar gouverné (`asac proxy`)

### A. Inspecter et tester la table `routing:` (Phase 5)

```bash
# Lister toutes les règles L4 (step, capability, agent, provider, region, fallbacks)
asac models list -f /tmp/asac-sdd-demo/asac.yaml
asac models list -f /tmp/asac-sdd-demo/asac.yaml --json

# Sonder chaque endpoint configuré (latence, statut HTTP)
asac models test -f /tmp/asac-sdd-demo/asac.yaml
```

### B. Tester le sidecar gouverné `asac-llm-proxy` (DLP, budget 429, métriques P8)

```bash
# Terminal 1 : démarrer le proxy gouverné devant votre upstream LLM
export ASAC_UPSTREAM_API_KEY="sk-ant-..."   # ou clé de votre passerelle
asac proxy --host 127.0.0.1 --port 8095 --upstream https://api.anthropic.com

# Terminal 2 : vérifier l'état de santé et les métriques vérifiées P8 d'un run
curl -sS http://127.0.0.1:8095/healthz
curl -sS http://127.0.0.1:8095/metrics/run_demo_001

# Un appel sans token éphémère d'étape est refusé en fail-closed (HTTP 401) :
curl -i -X POST http://127.0.0.1:8095/v1/messages \
  -H "Content-Type: application/json" \
  -d '{"model":"claude-sonnet-4-6","messages":[]}'
```
