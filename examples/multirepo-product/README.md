# Multi-repo Product Demo — Portail UX (P0), Onboarding Day-0 (P2), Produits L5 (P3) & Web ↔ CLI (P4)

Cet exemple contient **deux dépôts autonomes** (`billing-api` + `checkout-web`) et leur manifeste de produit [product.yaml](product.yaml) pour tester de bout en bout :

- **Phase 0 — Refonte UX Portail (shadcn Zinc + Indigo)** : vue Projets Grille/Tableau, FinOps **Costs & Budgets** (`cost_unknown_runs` jamais comptés comme \$0), **Inbox** pleine largeur, décision inline dans l'écran Run, **Settings** projet 4 onglets, **Admin** 7 onglets.
- **Phase 2 — Day-0 Onboarding & Registre OCI** : wizard **Onboard new project** (template `bootstrap`, `sdd-feature`, etc.) depuis l'écran Projets.
- **Phase 3 — Produits & Initiatives Multi-dépôts (L5)** : topologie `billing-api` (publie `openapi:billing-v2`, **Wave 1**) → `checkout-web` (consomme `openapi:billing-v2`, `merge_after: [billing-api]`, **Wave 2**), verrouillage de fusion inter-dépôts, détection de dérive contrat et export GitOps `product.yaml`.
- **Phase 4 — Symétrie Web ↔ CLI (Escape Hatches sous R1)** : bouton **Take over in CLI** sur un run, `asac login`, `asac checkout`, travail local, puis `asac submit --remote` avec re-vérification P8 obligatoire côté worker.

---

## Préparation (copier-coller)

```bash
export PATH="/Users/elmehditahri/workspace/perso/projects/asac/.venv/bin:$PATH"

rm -rf /tmp/asac-multirepo-demo /tmp/asac-multirepo-portal
cp -R examples/multirepo-product /tmp/asac-multirepo-demo

for repo in billing-api checkout-web; do
  cp "/tmp/asac-multirepo-demo/$repo/asac.vars.yaml.example" "/tmp/asac-multirepo-demo/$repo/asac.vars.yaml"
  git -C "/tmp/asac-multirepo-demo/$repo" init -b main
  git -C "/tmp/asac-multirepo-demo/$repo" config user.name "ASAC Demo"
  git -C "/tmp/asac-multirepo-demo/$repo" config user.email "demo@asac.local"
  git -C "/tmp/asac-multirepo-demo/$repo" add -A
  git -C "/tmp/asac-multirepo-demo/$repo" commit -m "chore: initial $repo"
  asac validate -f "/tmp/asac-multirepo-demo/$repo/asac.yaml"
done
```

---

## Démarrer le portail multi-projets (2 dépôts simultanés)

```bash
ASAC_ENV=dev asac portal \
  --data /tmp/asac-multirepo-portal \
  --project billing-api=/tmp/asac-multirepo-demo/billing-api/asac.yaml \
  --project checkout-web=/tmp/asac-multirepo-demo/checkout-web/asac.yaml \
  --harness fake \
  --port 8080
```

> Ouvrir [http://127.0.0.1:8080/](http://127.0.0.1:8080/) et se connecter avec un persona **Admin / Tech Lead**.

---

## Scénario 1 — Refonte UX Portail (Phase 0)

1. **Projets (`/`)** : basculer entre la vue **Grid** et la vue **Table**, vérifier la présence de `billing-api` et `checkout-web`, ouvrir la palette `⌘K`.
2. **Paramètres projet** : ouvrir `billing-api` → **Settings** → parcourir les 4 onglets (`Configuration`, `Variables`, `Pipeline`, `Audit`).
3. **Coûts & Budgets (`/costs`)** : basculer la fenêtre `7d` / `30d` / `90d` / `all` et vérifier les KPIs FinOps (incluant `Unmeasured runs`).
4. **Admin (`/admin`)** : vérifier les 7 onglets en tant qu'Admin, puis basculer sur un persona non-Admin pour confirmer le mode lecture seule.
5. **Inbox & Décision inline** : démarrer un run `feature` sur `billing-api`, ouvrir **Inbox** (liste pleine largeur sans panneau latéral), cliquer sur la décision → approuver directement dans l'encart Indigo de l'écran Run.

---

## Scénario 2 — Day-0 Onboarding Web (Phase 2)

1. Sur `/`, cliquer sur **Onboard new project**.
2. Choisir un template du catalogue (ex. `bootstrap` ou `sdd-feature`), renseigner `project_id` et un chemin cible local (ou repo forge), puis valider.
3. Vérifier que le nouveau projet est généré, enregistré dans le portail et visible immédiatement dans la grille.

---

## Scénario 3 — Produits & Initiatives Multi-dépôts L5 (Phase 3)

1. Ouvrir **Products** dans la sidebar → cliquer **New Product** :
   - ID : `commerce-platform`
   - Dépôts :
     - `billing-api` (`publishes: openapi:billing-v2`)
     - `checkout-web` (`consumes: openapi:billing-v2`, `merge_after: billing-api`)
2. Vérifier le calcul automatique des vagues topologiques :
   - **Wave 1** : `billing-api`
   - **Wave 2** : `checkout-web`
3. Cliquer **Export product.yaml** pour vérifier l'export GitOps déclaratif (identique à [product.yaml](product.yaml)).
4. Cliquer **Start Initiative** (ex. `Ajouter la devise EUR/USD dans billing-v2`) :
   - Constater que `checkout-web` affiche un **verrou `merge_after`** (`can_merge: false`, bloqueur `waiting on billing-api`).
   - Enregistrer la fusion de `billing-api` (Wave 1) → le verrou sur `checkout-web` (Wave 2) se lève automatiquement !

---

## Scénario 4 — Symétrie Web ↔ CLI sous R1 (Phase 4)

1. Ouvrir un run en cours sur `billing-api` dans le portail.
2. Cliquer sur **Take over in CLI** :
   - Le portail journalise `run.handoff_local` et affiche la commande `asac checkout <run_id> --project billing-api`.
3. Dans votre terminal (flux sortant uniquement, aucun port entrant sur le poste) :
   ```bash
   # 1. Enregistrer l'URL du portail et votre jeton/cookie de session (stocké en 0600)
   asac login http://127.0.0.1:8080 --token "<votre-cookie-asac_session>"

   # 2. Récupérer la branche & le contexte du run
   asac checkout <run_id> --project billing-api --repo /tmp/asac-multirepo-demo/billing-api

   # 3. Après un commit local, rendre la main au portail (déclenche la re-vérification P8 worker)
   asac submit <run_id> --remote --project billing-api --step development --sha "$(git -C /tmp/asac-multirepo-demo/billing-api rev-parse HEAD)"
   ```
4. Recharger le run dans le portail → vérifier les événements d'audit `run.handoff_local` et `step.submitted_remote`.
