# Parcours 100 % Web, Multi-dépôts et Issues de Secours CLI

**Statut : conception validée le 2026-12-10 par le porteur.** Rien de ce document n'est dit « fait » : l'état réel de ce qui est implémenté reste uniquement dans [status.md](../project/status.md).

Documents liés :
- [CIBLE_ENTREPRISE.md](CIBLE_ENTREPRISE.md) — cadrage général, parcours A/B/C/D (dont D1/D2/D3) et règle R1.
- [portail-entreprise.md](portail-entreprise.md) — plan de contrôle, principes P1–P8, vérification centrale.
- [MOTEUR_WORKFLOW.md](MOTEUR_WORKFLOW.md) — graphe, gouvernance G0–G12, concurrence L5 bis.

---

## 1. Vision et décisions d'architecture


Quatre choix structurants ont été arrêtés :

| Axe | Décision retenue |
|---|---|
| **Multi-dépôts** | **Modèle Produit / Système + Runs coordonnés (Parent / Enfants)** : chaque dépôt conserve son propre `asac.yaml` autonome ; un `Product` regroupe plusieurs dépôts et un run parent (`InitiativeRun`) orchestre le contrat d'API, les runs enfants et l'ordre de fusion. |
| **Source de vérité `Product`** | **Hybride (Portail par défaut + GitOps optionnel)** : la topologie du Produit vit dans PostgreSQL (auditée, zéro 3ᵉ repo requis) avec export/import YAML, et option « Sync from Git » vers un dépôt catalogue (`asac-product.yaml`, modifications par PR) pour les organisations GitOps. |
| **Jour 0 (Web)** | **Double mode (D1/D2 + D3)** : depuis le portail, le Tech Lead peut **créer un dépôt neuf** sur la forge (GitHub/GitLab) à partir d'un Golden Path du registre signé, **ou importer un dépôt existant** via une PR d'onboarding (jamais de push direct sur la branche protégée). |
| **Issues de secours CLI** | **Symétrie complète Web ↔ CLI sous règle R1** : tout run web peut être inspecté, repris en local (`asac checkout`, `take-over` / `fallback: assist`), soumis (`asac submit --remote`), vérifié (`asac verify`) et approuvé (`asac approve --remote`) depuis un terminal, toujours par connexion HTTPS sortante. |
| **Routage multi-modèle (L4)** | **Décision native ASAC + port `ModelGateway` + sidecar optionnel `asac-llm-proxy`** : ASAC porte les règles de routage SDLC (`routing:`, OPA `routing.rego`, `critic.distinct`), s'ouvre par port vers toute gateway externe (DSI, LiteLLM, Envoy AI Gateway, Bifrost, Bedrock/Vertex), et propose un micro-proxy optionnel de gouvernance (jeton éphémère par étape, zéro clé dans `asac-agent`, DLP, coupe-circuit budget exact, coût *Vérifié* P8). |
| **Registre OCI (skills / Golden Paths)** | **Externe via le port existant `Registry` (`OciRegistry`)** : pas de serveur de registre maison ; client OCI Distribution Spec v1.1 (OCI Artifacts) branché sur le registre existant de l'entreprise (Harbor, Artifactory, GHCR, GitLab Registry, ECR, GAR, ou Zot en démo), en conservant la vérification SHA-256 + signature Ed25519 côté ASAC. |
| **Portail UX & Atelier SDD (PO ↔ Dev)** | **Prototype unifié [portal-shadcn-full.html](../../design/prototype/portal-shadcn-full.html)** : décision intégrée au Run (plus de split-pane), Inbox unifiée (gates + questions SDD escaladées PO ↔ Dev), **Atelier SDD (`Spec Studio` + `grill-me` en `readonly`)** générant `INTENT.md`/`SPEC.md`/`PLAN.md` gelés par `sha256` avant lancement de run, Projets en Grid + Détail Config, Mémoire gouvernée (L9), FinOps Coûts & Budgets et Administration 7 onglets. |
| **Approche** | Conception formalisée d'abord, puis livraison incrémentale en phases indépendantes (P0 → P5), rétrocompatibles avec `asac.yaml` v0.4 et les parcours A/B/C existants. |

---

## 2. Invariants non négociables

Ce design prolonge les invariants existants sans aucune dérogation :

1. **R1 (Connexion sortante uniquement)** : le portail et les workers ne se connectent jamais à un poste développeur. Toute issue de secours CLI part du poste en HTTPS sortant vers le portail et la forge.
2. **Séparation des plans (Zero-Docker dans le plan de contrôle)** : `portal` et `daemon` restent `read_only`, sans `/var/run/docker.sock`, sans clé LLM et sans écriture directe sur un dépôt Git. Seuls les **workers isolés** clonent, créent les worktrees, lancent les conteneurs éphémères `asac-agent` et parlent à la forge.
3. **P4 (Ce qui juge ne vient pas de ce qui est jugé)** : un conteneur `asac-agent` ne voit que son worktree (`/work`) et d'éventuels contrats amont montés en **lecture seule** (`/contracts:ro`). Il ne voit jamais `asac.yaml`, les hooks, les tokens de la forge ni les autres dépôts.
4. **P8 (Déclaré vs Vérifié)** : tout commit produit sur un poste lors d'une reprise CLI (`take-over`) est tracé comme *Déclaré* jusqu'à ce que le worker hébergé ou `asac verify` en CI rejoue les hooks et politiques pour rétablir le statut *Vérifié*.
5. **G1 / G6 / G12 (Gouvernance de fusion)** : aucune PR n'est fusionnée sans approbation humaine OIDC liée à un condensé d'action (`actionDigest`, étendu au `contract_digest` en multi-dépôts). Les jetons de service sont refusés sur toute décision humaine, y compris depuis le CLI.

---

## 3. Architecture cible : Plan de contrôle + Pool de workers multi-projets

Aujourd'hui, `asac worker -f /project/asac.yaml` est couplé à un seul manifeste local et `SqliteProjectRegistry` vit dans un fichier local du portail. Pour supporter le 100 % web multi-projets et multi-dépôts, le registre de projets migre dans **PostgreSQL** et le pool de workers devient **stateless et multi-projets**.

```text
  Navigateur (PO / Tech Lead / Admin)      Poste Dev (Escape Hatch CLI)       Forge / Tracker
                 │                                │ (HTTPS sortant, R1)              │
                 ▼                                ▼                                  ▼
   ┌──────────────────────────────────────────────────────────┐        ┌──────────────────────────┐
   │  portal (read_only, stateless, HA, PAS de docker.sock)   │        │ daemon (read_only,       │
   │  - Wizard Jour 0 (D1/D2/D3)  - Produits & Initiatives    │        │ webhooks GitHub/GitLab/  │
   │  - Decision Room unifiée     - API CLI (--remote / OIDC) │        │ Jira -> --enqueue)       │
   └────────────────────────────┬─────────────────────────────┘        └────────────┬─────────────┘
                                │                                                   │
                                ▼                                                   ▼
                  ┌───────────────────────────────────────────────────────────────────┐
                  │                        PostgreSQL                                 │
                  │  projects · products · product_edges · initiatives ·              │
                  │  onboarding_jobs · asac_jobs · schemas asac_<project_id>          │
                  └─────────────────────────────────┬─────────────────────────────────┘
                                                    │ SKIP LOCKED (poll)
                                                    ▼
                  ┌───────────────────────────────────────────────────────────────────┐
                  │              Pool de Workers isolés (multi-projets)               │
                  │  - Lit le projet & repo depuis PostgresProjectRegistry            │
                  │  - Clone/fetch depuis la Forge (prepare_checkout)                 │
                  │  - Résout les secrets par projet (Vault / KMS, jamais en agent)   │
                  │  - Exécute : onboarding, runs projet, vagues d'Initiative, merge  │
                  └─────────────────────────────────┬─────────────────────────────────┘
                                                    │ docker run / k8s Job (éphémère, non-root)
                                                    ▼
                  ┌───────────────────────────────────────────────────────────────────┐
                  │         asac-agent (1 conteneur jetable par étape)                │
                  │   /work (rw, worktree du dépôt)  +  /contracts (ro, optionnel)    │
                  └───────────────────────────────────────────────────────────────────┘
```

### Résolution dynamique côté Worker
- Un job en file (`RunRequest`) porte `operation` (`run` | `onboard_create` | `onboard_import` | `initiative_plan` | `initiative_advance`), `project_id` (ou `product_id`), `initiative_id` optionnel et les références de contrats à monter en lecture seule.
- Le worker récupère la fiche `Project` dans PostgreSQL (`repo`, `default_branch`, `manifest_path`, références de secrets forge/tracker), synchronise le cache Git local via `prepare_checkout(forge, ...)`, charge `asac.yaml` depuis la branche protégée (P4) et exécute l'étape dans un worktree isolé.
- **Conséquence** : plus besoin de monter manuellement chaque dépôt dans `compose.yaml` ni de relancer le conteneur quand un nouveau projet est créé dans l'UI.

---

## 4. Parcours Jour 0 : Wizard « Nouveau projet » 100 % Web (D1 / D2 / D3)

Un Tech Lead ou un Admin initie un projet depuis le portail (**Projects → New project**) sans ouvrir de terminal, selon deux modes :

### 4.1 Mode A — Créer un nouveau dépôt sur la forge (D1 / D2)
1. **Identité & Forge** : choisir le connecteur forge configuré (GitHub / GitLab), l'organisation/groupe cible, le nom du dépôt, la visibilité (`private` / `internal`) et l'équipe/produit éventuel.
2. **Choix du Golden Path (depuis le registre signé `asac registry`)** :
   - **D1 — Gabarit métier / stack** : ex. `python-fastapi`, `spring-angular`, `java-microservice`, `node-react`, ou un gabarit interne signé par l'organisation (`asac registry publish`).
   - **D2 — Projet vide + pipeline `bootstrap`** : initialise un dépôt avec un `asac.yaml` contenant un pipeline `bootstrap` dédié au Jour 0 :
     - Étape 1 `architecture` *(agent `architect`, gate humaine `tech_lead`)* : à partir de la description saisie dans le wizard, l'agent propose le choix de stack, l'arborescence et un ADR (`docs/adr/0001-architecture.md`). Le Tech Lead valide ou rejette avec feedback dans la Decision Room.
     - Étape 2 `scaffold` *(agent `developer`, boucle `build-green`, gate humaine `tech_lead`)* : génère le squelette complet, la CI, le `Dockerfile`, `.asac/instructions/conventions.md` et les hooks de tests.
     - Livraison (`__merge`) : ouvre la PR d'initialisation et la fusionne après approbation du Tech Lead.
3. **Exécution côté Worker (`onboard_create`)** :
   - Crée le dépôt via `Forge.create_repository(...)` (si la forge ou le token l'autorise ; sinon renvoie un message explicite proposant le Mode B).
   - Commit initial des fichiers du gabarit sur `main` (ou via PR initiale si protection de branche par défaut).
   - Enregistre le projet dans `PostgresProjectRegistry` et, si demandé, déclenche automatiquement le premier run `bootstrap`.

### 4.2 Mode B — Importer / Onboarder un dépôt existant (D3)
1. **Sélection du dépôt** : coller l'URL Git (ou sélectionner dans la liste renvoyée par `Forge.list_repositories(...)`) et la branche par défaut.
2. **Analyse côté Worker (`onboard_import`)** :
   - Clone le dépôt en lecture seule dans un espace temporaire.
   - Si `asac.yaml` existe déjà et passe `validate(...)` → le projet est immédiatement **Actif** dans le portail.
   - Si `asac.yaml` est absent :
     - Exécute `detect_stack` (Python, Java/Maven, Node/TS, Go, etc.) et propose le gabarit adapté + les hooks correspondants (`pytest`, `mvn test`, `npm test`, etc.).
     - Le Tech Lead peut prévisualiser et ajuster le manifeste directement dans le portail avant validation.
     - Le worker crée une branche `asac/onboarding`, commite `asac.yaml` + `.asac/`, ouvre une **PR d'onboarding** sur la forge (**jamais** de push direct sur `main`) et passe le projet en statut `onboarding_pr_open` avec lien direct vers la PR.
     - Dès la fusion de la PR (détectée par webhook ou bouton **Verify onboarding**), le projet passe à `Active`.

### 4.3 Extension minimale du port `Forge`
Pour supporter D1/D2/D3 sans casser les adaptateurs existants (`git`, `github`, `gitlab`, `gitea`, `bitbucket`, `azure_devops`) :
- `list_repositories(namespace: str | None = None) -> list[RepoSummary]` *(optionnel, `NotImplementedError` par défaut)*
- `create_repository(name: str, *, namespace: str | None, private: bool, description: str) -> RepoSummary` *(optionnel)*

---

## 5. Orchestration Multi-dépôts : Produit / Système + Initiatives

### 5.1 Modèle de domaine et source de vérité
Le modèle ne fusionne pas les dépôts dans un méga-manifeste rigide : **chaque dépôt reste un projet ASAC autonome** (réutilisable seul, avec son `asac.yaml`, ses propres owners et ses propres hooks). La configuration est répartie proprement :

- **Dans chaque dépôt (`asac.yaml`)** : uniquement ce qui appartient à ce dépôt (pipeline, skills, hooks, policies, et optionnellement la déclaration des **contrats qu'il publie**, ex. `openapi/billing.yaml`).
- **Dans le Portail (`PostgreSQL`, audité en ajout seul) — mode par défaut** : la topologie du **`Product`** (projets membres, dépendances contractuelles, `merge_after`, rôles approbateurs d'Initiative). Aucun 3ᵉ dépôt « maître » n'est requis pour démarrer ; la configuration reste exportable/importable au format `asac-product.yaml`.
- **Mode GitOps optionnel (« Sync from Git »)** : une organisation peut lier un `Product` à un fichier `asac-product.yaml` dans un dépôt catalogue/plateforme. Le portail passe alors le graphe du produit en lecture seule et toute édition depuis l'UI ouvre une **PR** sur ce dépôt catalogue (même principe que `PipelineEditor` pour `asac.yaml`).

- **`Product` (Système)** : ex. `ecommerce`
  - Liste des projets membres (`billing-api`, `orders-api`, `checkout-web`).
  - **Arêtes de dépendance contractuelle** (`ProductEdge`) :
    ```yaml
    # Exemple conceptuel stocké dans Postgres (et exportable/versionnable en YAML)
    product: ecommerce
    repos:
      billing-api:
        project_id: billing-api
        publishes:
          - name: billing-openapi
            path: openapi/billing.yaml
      orders-api:
        project_id: orders-api
        consumes:
          - from: billing-api
            contract: billing-openapi
            sync: after_contract   # after_contract | after_merge
      checkout-web:
        project_id: checkout-web
        consumes:
          - from: billing-api
            contract: billing-openapi
            sync: after_contract
            merge_after: [billing-api]  # verrou d'ordre de fusion
    ```
- **`InitiativeRun` (Run parent multi-dépôts)** :
  - Déclenché depuis un **ticket unique** (Epic Jira / Issue GitHub) ou depuis le portail (**Product → Start an initiative**).
  - Possède un `initiative_id` (ex. `init_ecommerce_0012`), un `REQUEST.md` maître, un état de synthèse (`planning` → `contract_gate` → `running` → `merging` → `completed` | `partial_blocked`), et référence N `ChildRun` (chacun étant un run ASAC normal dans son projet).

### 5.2 Cycle de vie d'une Initiative (exemple Front + Back)

```text
  Ticket unique : "Ajouter le calcul de TVA à 20 % sur le panier et la facture"
                                       │
                                       ▼
  ┌─────────────────────────────────────────────────────────────────────────┐
  │ Phase 0 — Cadrage & Contrat (InitiativeRun parent)                      │
  │   Agent Architect lit les contrats existants (:ro)                      │
  │   Produit : INITIATIVE_SPEC.md + contracts/billing-openapi.yaml         │
  │             + plan d'impact [billing-api -> checkout-web]               │
  │   Gate humaine (PO + Tech Lead) liée au contract_digest (G1)            │
  └────────────────────────────────────┬────────────────────────────────────┘
                                       │ Approved
                   ┌───────────────────┴───────────────────┐
                   ▼ (Vague 1)                             ▼ (Vague 2 : after_contract)
  ┌──────────────────────────────────┐    ┌──────────────────────────────────┐
  │ Run enfant : billing-api         │    │ Run enfant : checkout-web        │
  │  /work = worktree billing-api    │    │  /work = worktree checkout-web   │
  │  /contracts = contrat gelé (:ro) │    │  /contracts = contrat gelé (:ro) │
  │  Pipeline standard du dépôt      │    │  Pipeline standard du dépôt      │
  │  -> Ouvre PR billing-api#18      │    │  -> Ouvre PR checkout-web#31     │
  └────────────────┬─────────────────┘    └────────────────┬─────────────────┘
                   │                                       │
                   ▼                                       ▼
  ┌─────────────────────────────────────────────────────────────────────────┐
  │ Phase 2 — Fusion coordonnée (Decision Room Initiative)                  │
  │   1. Gate __merge billing-api#18 -> Approuvée -> Mergée                 │
  │   2. Gate __merge checkout-web#31 (déverrouillée par merge_after) ->    │
  │      Rebase/CI vérifiée -> Approuvée -> Mergée                          │
  │   3. Commentaire final consolidé sur le ticket parent                   │
  └─────────────────────────────────────────────────────────────────────────┘
```

### 5.3 Règles de coordination et gestion des dérives
- **Montage en lecture seule des contrats** : les workers montent les fichiers de contrat approuvés en Phase 0 dans `/contracts:ro` (et dans `.asac-context/` en mode local) pour chaque run enfant. Les agents ne peuvent jamais modifier silencieusement le contrat d'un autre dépôt.
- **Détection de dérive de contrat (`contract.drifted`)** : si le dépôt producteur (`billing-api`) modifie réellement `openapi/billing.yaml` par rapport au `contract_digest` approuvé en Phase 0 :
  1. Le moteur calcule le nouveau `contract_digest`, audite `contract.drifted`,
  2. Les gates des runs consommateurs (`checkout-web`) passent automatiquement en `gate.stale` (G1),
  3. Le portail propose soit d'approuver le nouveau contrat et de relancer l'étape impactée sur `checkout-web`, soit de renvoyer `billing-api` en correction.
- **PR croisées & ordre de fusion (`merge_after`)** :
  - Chaque PR ouverte par un enfant contient un bloc de traçabilité généré par ASAC listant l'Initiative et l'état de toutes les PR sœurs.
  - La gate `__merge` d'un dépôt qui déclare `merge_after: [billing-api]` refuse toute fusion tant que le run enfant `billing-api` n'a pas l'évidence `cr_merged`.
- **Reprise partielle en cas d'échec** : si `checkout-web` échoue mais `billing-api` est prêt, `billing-api` peut être fusionné (si rétrocompatible) ou mis en attente ; le Tech Lead ne relance ou ne reprend en CLI que le run enfant en échec.
- **Concurrence L5 bis étendue** : les empreintes Git et verrous sont scopés par `(project_id, path)` afin qu'une Initiative ne bloque pas inutilement des dépôts qu'elle ne touche pas.

---

## 6. Symétrie complète Web ↔ CLI (« Escape Hatches » sous R1)

Le web est le chemin principal, mais **un développeur ou Tech Lead ne doit jamais être coincé dans le portail**. Chaque étape web dispose d'une issue de secours propre dans le terminal, respectant strictement R1 (le poste initie toujours la connexion HTTPS).

### 6.1 Authentification CLI distante (G12 respecté)
- Commande **`asac login --portal https://asac.corp.internal`** utilisant **OIDC Device Authorization Flow (RFC 8628)** : le CLI obtient un jeton utilisateur personnel nominatif à durée courte (jamais un jeton de service), stocké dans le trousseau OS / `~/.asac/credentials.json` (`0600`).
- Toutes les commandes `--remote` (`status`, `logs`, `gates`, `approve`, `checkout`, `submit`) réutilisent exactement la même API REST `/api/v1/...` et les mêmes contrôles RBAC / 4-yeux que l'interface web.

### 6.2 Matrice des issues de secours

| Scénario de blocage ou besoin dev | Action depuis le portail / terminal | Mécanisme & garantie de gouvernance |
|---|---|---|
| **1. Un agent échoue ou tourne en boucle** | Bouton **Take over in CLI** sur le run (ou `asac checkout <run_id> --portal ...`) | Le portail passe l'étape en `handoff_local` et affiche une commande unique copier-coller. Le CLI clone/fetch la branche `asac/<run_id>`, télécharge `REQUEST.md`, le dernier brief/feedback et les contrats `:ro`. |
| **2. Le dev corrige dans son IDE / Claude Code local** | Travail normal dans le worktree local, puis `git push` + `asac submit <run_id> --remote` | Le commit poussé est audité `source=local_takeover` (**Déclaré**, P8). Le portail place automatiquement un job de **re-vérification** sur le worker hébergé qui rejoue les hooks (`post_step`), `denyWritePaths` et politiques OPA sur ce SHA exact avant d'ouvrir la gate (**Vérifié**). |
| **3. Bascule automatique sur panne runner** | `execution.fallback: assist` dans `asac.yaml` | Si aucun worker/runner n'est disponible, l'étape passe en `handoff` au lieu de tout perdre ; visible immédiatement dans le portail avec la commande `asac checkout <run_id>`. |
| **4. Diagnostic fin d'une étape Docker** | `asac logs <run_id> --remote --step <id>` / `asac status <run_id> --remote` | Récupère les logs d'agent, les refus sandbox, le détail FinOps et l'audit chaîné via HTTPS, sans jamais donner d'accès SSH aux workers. |
| **5. Approbation d'urgence / terminal** | `asac gates --remote` puis `asac approve <gate_id> --remote --note "..."` | Identité OIDC nominative vérifiée côté serveur (G6/G12, 4-yeux et `actionDigest` appliqués à l'identique). |
| **6. Preuve indépendante / audit externe** | `asac verify --bundle ...` & `asac attest verify` | Déjà implémenté (V1–V5) : rejoue toute la chaîne de preuves sans faire confiance au portail ni au poste. |
| **7. Secours ciblé sur 1 dépôt d'une Initiative** | `asac checkout <child_run_id> --remote` | Le développeur ne récupère que le dépôt en difficulté avec le contrat parent en lecture seule ; dès son `submit --remote` validé, l'Initiative parente reprend automatiquement son orchestration. |

---

## 7. Routage multi-modèle, port `ModelGateway` et sidecar `asac-llm-proxy` (L4)

Cette section précise l'architecture d'exécution du lot **L4** ([MOTEUR_WORKFLOW.md § 2 et § 8](MOTEUR_WORKFLOW.md)) en séparant strictement le **plan de décision SDLC** (natif dans ASAC) du **plan de transport HTTP** (ouvert par port vers des gateways externes, éventuellement précédé d'un micro-proxy de gouvernance ASAC).

### 7.1 Séparation des responsabilités

```text
  Worker ASAC (moteur natif)
   ├─ 1. Résout routing: (asac.vars.yaml) selon capability / step / sensitivity / tag
   ├─ 2. Vérifie OPA (routing.rego + providers.rego) & critic.distinct (G6) -> fail-closed
   ├─ 3. Audite routing.selected et émet un jeton éphémère signé (run_id, step_id, ttl=15m)
   │
   ▼  docker run (SEUL ASAC_STEP_TOKEN injecté, AUCUNE clé LLM réelle)
  asac-agent:0.1.0 (claude-code / codex / cursor / boucle native)
   │  ANTHROPIC_BASE_URL / OPENAI_BASE_URL -> http://asac-llm-proxy:4000
   ▼
  ┌────────────────────────────────────────────────────────────────────────────┐
  │ Sidecar optionnel : asac-llm-proxy (gouvernance uniquement, ~500–800 LOC)  │
  │  • Vérifie ASAC_STEP_TOKEN et injecte la vraie clé côté serveur (zéro fuite)│
  │  • Masquage DLP / détection de secrets avant sortie réseau                 │
  │  • Coupe-circuit budgétaire temps réel (429 dès perStepUsd / perRunUsd)    │
  │  • Comptage exact tokens & coût réel -> audit ASAC Vérifié (P8)            │
  └──────────────────────────────────┬─────────────────────────────────────────┘
                                     │ Port ModelGateway / ModelProvider
                                     ▼
  ┌────────────────────────────────────────────────────────────────────────────┐
  │ Adaptateur de transport (au choix de l'entreprise, jamais imposé)          │
  │  • Direct : Anthropic, OpenAI, Gemini, Bedrock, Vertex, Azure, Ollama/vLLM │
  │  • Gateway DSI existante : IBM Services Essentials, Kong AI, Apigee, etc.  │
  │  • Gateway Open Source : LiteLLM Proxy (Docker/PME), Envoy AI Gateway (K8s),│
  │    Bifrost (Go, Apache-2.0)                                                │
  └────────────────────────────────────────────────────────────────────────────┘
```

### 7.2 Ce qui reste 100 % natif dans le moteur ASAC
- **Feuille de routage déclarative (couche 2, `asac.vars.yaml`)** : associe `(capability, step, agent, sensitivity, tag)` → `(provider, model, effort, region)` + chaîne de `fallback` et plafonds `costCap` (`perStepUsd`, `perRunUsd`, `perProjectUsdMonth`, G5).
- **Politique OPA (`routing.rego` / `providers.rego`)** : croise classification des données (`confidential`, `internal`, `public`) et résidence géographique. Tout fallback hors liste autorisée est refusé (**fail-closed**, le run passe en `needs_attention`).
- **Garantie `critic.distinct` (G6)** : vérifie à l'exécution que le critique (`review`) n'utilise pas le même fournisseur/modèle que l'auteur (`development`) ; sinon arrêt `critic.not_distinct`.
- **Audit chaîné** : `routing.selected`, `routing.fallback` (avec raison : `429`, `5xx`, timeout, quota — jamais sur erreur applicative `400`/`413`).

### 7.3 Choix assumé : ne pas réinventer une gateway LLM générique
- ASAC n'a pas vocation à concurrencer LiteLLM, Envoy AI Gateway ou les gateways cloud/DSI sur la traduction de 50+ SDK fournisseurs.
- Le **port `ModelGateway`** (et `ModelProvider` pour la boucle native) permet de se brancher immédiatement sur :
  - **Mode simple (sans proxy)** : le worker injecte directement `ANTHROPIC_MODEL` / `ANTHROPIC_BASE_URL` (ou équivalent par harnais) résolus par le moteur ; convient aux déploiements légers et aux passerelles DSI déjà dotées de DLP/quotas.
  - **Mode gouvernance renforcée (`asac-llm-proxy`)** : petit service/conteneur autonome dédié (Python/FastAPI initialement, ou Go à terme), déployable comme 5ᵉ service optionnel dans `compose.docker-e2e.yaml` ou en sidecar Kubernetes. Il se place **devant** les providers directs ou **devant** la gateway externe (LiteLLM / Envoy / DSI) pour garantir :
    1. **Zéro clé API dans `asac-agent`** (jeton éphémère par étape),
    2. **DLP / redaction de secrets** cohérente avec les règles ASAC,
    3. **Coupe-circuit budgétaire en cours d'étape** (pas seulement constaté après coup),
    4. **Métriques FinOps de source *Vérifiée* (P8)** au lieu de la seule estimation déclarée par l'outil.

### 7.4 Choix technologiques recommandés par contexte
- **Docker / dev / PME** : routage natif ASAC + **LiteLLM Proxy** (support natif de l'endpoint Anthropic `/v1/messages` pour `claude-code`, + OpenAI, Gemini, Bedrock, Vertex, Ollama).
- **Kubernetes / grande entreprise** : routage natif ASAC + **Envoy AI Gateway** (CNCF, Apache-2.0) ou **Bifrost** (Go, Apache-2.0), ou connexion directe à la **gateway DSI** existante.
- **Catalogue & diagnostic CLI** : `asac models list` et `asac models test` (sonde de disponibilité, latence, région et conformité `providers.rego` avant lancement).

---

## 8. Registre OCI externe de skills, hooks et Golden Paths

Même principe hexagonal que pour la gateway LLM : **le port `Registry` existe déjà** (`src/asac/ports/registry.py`) avec l'adaptateur `FilesystemRegistry` (digest SHA-256 déterministe + signature Ed25519). ASAC ne réinvente pas un serveur de registre : il ajoute un client **`OciRegistry`** qui consomme le registre OCI déjà opéré par l'organisation (Harbor, JFrog Artifactory, GitHub GHCR, GitLab Container Registry, AWS ECR, GCP Artifact Registry, ou Zot pour les environnements de démo).

```text
  asac registry publish / install   ou   Portal Wizard Jour 0 (Golden Paths)
                    │
                    ▼  Port Registry (src/asac/ports/registry.py)
        ┌───────────┴──────────────────────────────┐
        ▼                                          ▼
  FilesystemRegistry (existant)           OciRegistry (client OCI Distribution v1.1)
  (dossier local / tests / air-gapped)    (OCI Artifacts + cache local vérifié)
                                                   │
                                                   ▼  Registre OCI EXTERNE existant
                                           Harbor · Artifactory · GHCR · GitLab ·
                                           ECR · GAR · Zot (démo compose)
```

- **Format OCI Artifacts** : chaque artefact est poussé comme un manifeste OCI avec `artifactType` typé (`application/vnd.asac.skill.v1`, `.hook.v1`, `.provider.v1`, `.template.v1`), une couche `.tar.gz` déterministe et la signature Ed25519 portée en métadonnée/couche.
- **Vérification côté ASAC (P4, fail-closed)** : avant de monter un skill, un hook ou un Golden Path téléchargé depuis le registre OCI, ASAC recalcule le digest SHA-256 du contenu et vérifie la signature Ed25519 contre la clé publique de l'organisation. Un registre compromis ne peut pas injecter de règle ou de skill non signé.
- **Catalogue / recherche (`search` & Wizard Jour 0)** : comme la spec OCI n'offre pas de recherche plein texte portable, `OciRegistry` maintient un artefact d'index léger (`oci://<registry>/asac/index:latest`, même schéma que `RegistryIndex`) mis à jour à la publication et mis en cache par le portail pour alimenter `GET /api/v1/registry/templates`.

---

## 9. Expérience Portail Unifiée & Atelier SDD (PO ↔ Dev)

La maquette interactive de référence est versionnée dans [design/prototype/portal-shadcn-full.html](../../design/prototype/portal-shadcn-full.html) (design `run-detail-shadcn.html`). Elle unifie les écrans existants et deux blocs UX majeurs :

### 9.1 Atelier SDD (`Specs & Chat` → `Spec Studio`, en amont du Run)
1. **Catalogue `Specs & Atelier SDD`** : vue projet listant les sessions d'affinage (`Toutes`, `En affinage`, `Prêtes`, `En run`), les skills SDD signés actifs (`grill-me`, `write-a-prd`, `vertical-slice`, `tdd-contract`), le `specLevel` projet (niveau 3 : spec exécutable + `tests/**` verrouillé) et le coût par spec.
2. **`Spec Studio` (`autonomy: readonly`)** :
   - **Chaîne SDD en fil d'Ariane** : `Request → INTENT.md → SPEC.md → PLAN.md → Run`.
   - **Chat d'affinage `grill-me` à gauche** : l'agent explore `repo@main` + mémoire approuvée en lecture seule, affiche les faits vérifiés, et ouvre des **cartes de décision typées par rôle** (`Product Owner` vs `Dev / Tech Lead`) avec recommandation argumentée, acceptation signée OIDC ou escalade vers le Dev.
   - **Contrat SDD temps réel à droite** : aperçu live de `SPEC.md` (`spec_doc draft` → `spec_doc verified`), `INTENT & PLAN` (`plan_diff_match`) et liste des `Risques (N)`.
3. **Relais PO ↔ Dev dans l'Inbox unifiée** : toute question technique escaladée par le PO apparaît dans l'**Inbox** du Tech Lead à côté des gates de runs ; un clic rouvre directement le `Spec Studio` sur cette question.
4. **Lancement confirmé depuis une spec gelée (`sha256`)** : lorsque `flagged_concerns = 0`, l'agent propose inline de créer le run (choix pipeline `feature` SDD ou `bugfix-tdd`, mode `delegate` Docker ou `assist` CLI, ou ouverture d'une PR de spec / sync ticket), toujours confirmé par un humain.
5. **Pont Portail ↔ CLI (`asac spec`)** : `asac spec pull <spec_id> --skill grill-me` et `asac apply -p feature --spec <spec_id> --mode assist` permettent au développeur de reprendre la même spec et les mêmes skills signés en local.

### 9.2 Refonte des écrans de pilotage du Portail
- **Inbox pleine largeur → Décision intégrée dans `RunDetail`** : suppression du split-pane étroit de la *Decision Room* ; clic sur un item de l'Inbox ouvre le Run pleine page avec la carte **Décision requise** en haut, `← Retour à l'Inbox`, `Décision suivante →`, libellé humain `Merge PR #N` (au lieu de `__merge`), onglet `Output` en Markdown et onglet `Evidence` enrichi (`intent_doc`, `spec_doc`, `plan_doc & plan_diff_match`, `review_tally`, attestation DSSE).
- **Projets en Grid (+ bascule Tableau)** : cartes avec statut de connexion forge (`Connecté` / `Droits insuffisants` + *Reconnecter*), activité, coût mensuel et Produit parent.
- **Détail & Config Projet unifié** : 4 onglets (*URLs & Connexions* + probe live, *Variables* avec secrets masqués `${vault.*}`, *Pipeline*, *Gouvernance & Accès*).
- **Mémoire gouvernée (L9)** : onglets *Propositions* / *Approuvées* / *Écartées*, provenance (`run_id`, étape, commit), portée (`Projet` / `Organisation`), date de revue et promotion OIDC par Tech Lead / Admin.
- **Coûts & Budgets (FinOps)** : KPI dont **Coût non mesuré (jamais compté comme 0 $)**, graphe journalier, ventilation projet/workflow, badge *Déclaré vs Vérifié (P8)*, vue Manager sans accès aux diffs.
- **Administration avancée (7 onglets)** : *Membres & rôles*, *Intégrations*, *Agents & LLM*, *Secrets*, *Budgets & Plancher (G11)*, *Concurrence (L5 bis)*, *Webhooks* — bascule automatique en lecture seule hors rôle `Admin`.

---

## 10. Modèle de données, API et évolutions de la spec

### 10.1 Persistance PostgreSQL (nouvelles tables du plan de contrôle)
Quand `ASAC_STATE_URL` est défini, le plan de contrôle stocke dans le schéma de contrôle (`public` ou `asac_control`) :
- `projects` *(migration de `SqliteProjectRegistry` → `PostgresProjectRegistry`)* : `id`, `name`, `repo_url`, `default_branch`, `manifest_path`, `team`, `access_json`, `status` (`active` | `onboarding_pr_open` | `archived`), `onboarding_pr_url`, `forge_ref`, `tracker_ref`.
- `products` : `id`, `name`, `description`, `owner_roles_json`, `source_mode` (`portal` | `gitops`), `gitops_repo_url`, `gitops_path`, `gitops_sha`, `created_at`.
- `product_repos` : `product_id`, `project_id`, `publishes_json`, `consumes_json`, `merge_after_json`.
- `initiatives` : `initiative_id`, `product_id`, `title`, `request_sha256`, `contract_digest`, `status`, `trigger_json`, `created_by`, `created_at`.
- `initiative_children` : `initiative_id`, `project_id`, `run_id`, `wave`, `status`, `pr_url`, `merged_sha`, `contract_digest_used`.
- `onboarding_jobs` : `job_id`, `mode` (`create` | `import`), `project_id`, `status`, `pr_url`, `error`, `created_by`, `created_at`.
- `spec_sessions` : `spec_id`, `project_id`, `source_ref`, `title`, `spec_level`, `active_skills_json`, `status` (`grilling` | `needs_dev` | `ready` | `in_run`), `spec_sha256`, `intent_md`, `spec_md`, `plan_json`, `run_id`, `cost_usd`, `created_by`, `updated_at`.
- `spec_questions` : `question_id`, `spec_id`, `code`, `title`, `body`, `owner_role`, `recommendation`, `status` (`open` | `escalated` | `resolved`), `decision`, `decided_by`, `decided_at`.
- `memory_proposals` : `memory_id`, `project_id`, `scope` (`project` | `org`), `category`, `title`, `body`, `source_run_id`, `source_step`, `source_sha`, `status` (`pending` | `approved` | `dismissed`), `decided_by`, `review_due_at`, `created_at`.
- `llm_gateways` : `id`, `kind` (`direct` | `openai_compat` | `anthropic_compat` | `litellm` | `envoy` | `bedrock` | `vertex`), `base_url`, `region`, `allowed_sensitivities_json`, `secret_ref`, `enabled`.
- `artifact_registries` : `id`, `kind` (`filesystem` | `oci`), `url`, `pubkey_pem`, `require_signature`, `secret_ref`, `enabled`.

### 10.2 Endpoints API REST ajoutés (`/api/v1`)
- **Atelier SDD & Mémoire & FinOps** :
  - `GET/POST /projects/{pid}/specs`, `GET /projects/{pid}/specs/{spec_id}`, `POST /projects/{pid}/specs/{spec_id}/messages`, `POST /projects/{pid}/specs/{spec_id}/questions/{qid}/decide|escalate`, `POST /projects/{pid}/specs/{spec_id}/launch-run`.
  - `GET /projects/{pid}/memory` & `GET /memory` (org), `POST /memory/{id}/approve|dismiss`.
  - `GET /costs?window=30d` — agrégats FinOps (dépense mensuelle, coût moyen/PR, runs non mesurés, ventilation jour/projet/workflow, niveau *Vérifié vs Déclaré*).
- **Onboarding Jour 0** :
  - `GET /forge/repositories` — liste les dépôts accessibles d'un connecteur forge.
  - `GET /registry/templates` — liste les Golden Paths signés disponibles dans le registre (`FilesystemRegistry` ou `OciRegistry`).
  - `GET/POST/PUT /admin/registries` — déclaration des registres OCI/filesystem et clés publiques Ed25519 de confiance.
  - `POST /projects/onboard` — lance un job `create` (D1/D2) ou `import` (D3) vers le pool de workers.
  - `GET /projects/onboard/{job_id}` — statut temps réel et lien vers la PR d'onboarding.
- **Produits & Initiatives** :
  - `GET/POST /products`, `GET/PUT /products/{id}`, `PUT /products/{id}/graph`, `GET /products/{id}/export.yaml`, `POST /products/{id}/sync-gitops`.
  - `POST /products/{id}/initiatives` — crée et lance une Initiative multi-dépôts.
  - `GET /products/{id}/initiatives/{init_id}` — vue consolidée (contrat, vagues, runs enfants, PRs, ordre de merge).
  - `POST /products/{id}/initiatives/{init_id}/reconcile` — relance/réaligne un enfant après `contract.drifted`.
- **Routage & Gateways LLM** :
  - `GET/POST/PUT /admin/gateways` — déclaration et test des gateways/providers autorisés par région et sensibilité.
  - `GET/PUT /projects/{pid}/routing` — configuration visuelle de la feuille `routing:` (couche 2) et aperçu de résolution par étape.
- **Symétrie CLI (`--remote`)** :
  - `POST /cli/auth/device` & `POST /cli/auth/token` — OIDC Device Flow (ou relais IdP).
  - `POST /projects/{pid}/runs/{run_id}/takeover` — bascule contrôlée en `handoff_local` et renvoie le bundle de contexte (`branch`, `base_sha`, `request`, `brief`, `contracts`).
  - `POST /projects/{pid}/runs/{run_id}/submit` — enregistre le SHA poussé par le poste et met en file la re-vérification worker (P8).

### 10.3 Rétrocompatibilité `asac.yaml`
- **Aucune rupture v0.4** : tous les `asac.yaml` existants fonctionnent tels quels dans un `Product`.
- Aucun champ multi-repo obligatoire dans le `asac.yaml` d'un dépôt individuel : la topologie inter-dépôts vit au niveau `Product`, ce qui garde chaque dépôt découplé et exécutable indépendamment.
- Le routage multi-modèle vit en couche 2 (`asac.vars.yaml` / plan de contrôle), sans modifier le manifeste structurel de couche 1.

---

## 11. Feuille de route phasée (P0 → P5)

Chaque phase produit un incrément utilisable et testable de bout en bout, sans régression sur les parcours existants :

| Phase | Contenu clé | Critère d'acceptation (DoD) |
|---|---|---|
| **Phase 0 — Refonte UX Portail (socle `portal-shadcn-full.html`)** | Inbox pleine largeur → **Décision intégrée dans `RunDetail`** (suppression split-pane), libellé `Merge PR #N`, **Projets en Grid** + **Détail & Config Projet** (4 onglets), **Coûts & Budgets FinOps** (incl. *Coût non mesuré*), **Administration 7 onglets** (lecture seule hors Admin), onglet **Evidence SDD** enrichi. | Toutes les vues de pilotage fonctionnent sur l'API réelle sans rupture sur la stack Docker actuelle, avec parcours complet Inbox → Run → Approve/Reject → Merge PR. |
| **Phase 1 — Fondation Multi-projets & Workers dynamiques** | `PostgresProjectRegistry` (partagé portail + workers) ; worker multi-projets sans `-f` unique (résolution `project_id` → `prepare_checkout` depuis la forge) ; mise à jour `compose.docker-e2e.yaml` pour N projets ; durcissement `KubernetesRunner` (Étape 5 : sync `/work`, `/tmp`, RBAC, `NetworkPolicy`). | Deux projets distincts enregistrés dans l'UI tournent en parallèle sur le même pool de workers Docker sans redémarrer aucun conteneur. |
| **Phase 2 — Wizard Jour 0 (D1/D2/D3) & `OciRegistry`** | Extension `Forge` (`create_repository`, `list_repositories`) ; adaptateur client `OciRegistry` (OCI Artifacts + index + Ed25519) sur le port `Registry` ; jobs `onboard_create` et `onboard_import` ; gabarit `bootstrap` (ADR `ARCHITECTURE.md` → gate `tech_lead` → scaffolding) ; Wizard React dans le portail. | Depuis le navigateur uniquement : (1) créer un nouveau repo depuis un Golden Path publié sur un registre OCI signé (ex. Zot/GHCR) et lancer son run initial, (2) importer un repo existant sans `asac.yaml` → PR d'onboarding ouverte → projet actif après merge. |
| **Phase 2 bis — Atelier SDD (PO ↔ Dev) & Mémoire gouvernée (L9)** | Backend `spec_sessions` / `spec_questions` + worker `autonomy: readonly` (`grill-me`, `write-a-prd`, `tdd-contract`), relais Inbox PO ↔ Dev, gel `SPEC.md`/`PLAN.md` par `sha256` → création de run confirmée, `asac spec pull` ; backend `memory_proposals` + promotion OIDC vers `.asac/knowledge/` + écran **Mémoire**. | Un PO lance une session `grill-me`, escalade une question tech dans l'Inbox du Tech Lead, le Tech Lead tranche, la spec passe `verified`, le run démarre avec `requirements` pré-validé ; une note mémoire proposée par `review` est promue via l'écran Mémoire. |
| **Phase 3 — Produits & Initiatives Multi-dépôts (L5)** | Tables `products` / `initiatives` ; orchestrateur parent/enfants par vagues ; montage `/contracts:ro` dans `DockerRunner` ; détection `contract.drifted` → `gate.stale` ; PR croisées + verrou `merge_after` ; vue **Initiative** dans le portail. | Un ticket unique sur un Produit `back + front` (2 dépôts Git réels) exécute Phase 0 contrat → 2 runs enfants → 2 PR liées → bloque le merge du `front` tant que `back` n'est pas mergé → merge séquentiel réussi. |
| **Phase 4 — Symétrie complète Web ↔ CLI (Escape Hatches)** | OIDC Device Flow (`asac login`), options `--remote` (`status`, `logs`, `gates`, `approve`), bouton **Take over in CLI** + `asac checkout <run_id>` + `asac submit --remote` avec re-vérification worker obligatoire (P8). | Un run démarré dans le portail Docker est repris en local via `asac checkout`, corrigé, poussé et soumis via `asac submit --remote`, re-vérifié automatiquement par le worker (P8), puis mergé depuis le portail ou le CLI. |
| **Phase 5 — Routage multi-modèle, `ModelGateway` & `asac-llm-proxy` (L4)** | Résolveur `routing:` + `routing.rego` / `providers.rego` + `critic.distinct` (G6) ; port `ModelGateway` (Direct, DSI, LiteLLM, Envoy) ; `asac models list\|test` ; sidecar optionnel `asac-llm-proxy` (jeton éphémère par étape, DLP, coupe-circuit budget exact, coût *Vérifié* P8). | Un pipeline exécute `development` sur un provider A et `review` (`critic.distinct: provider`) sur un provider B via le port `ModelGateway` sans aucune clé API dans les conteneurs `asac-agent`, avec coupure budgétaire temps réel et coût *Vérifié* dans l'audit. |

---

## 12. Points ouverts à trancher avant chaque phase

- **Avant Phase 2** : gestion des secrets forge/registre par projet/organisation dans le portail (référence vers Vault/KMS externe vs chiffrement applicatif KMS en base pour les déploiements Docker autonomes).
- **Avant Phase 4** : prise en charge d'un mode dev local pour `asac login --portal` quand le portail tourne en `ASAC_ENV=dev` (sans IdP OIDC externe) afin que le parcours de test local reste fluide.
- **Avant Phase 5** : langage cible du sidecar `asac-llm-proxy` (Python/FastAPI dans le même dépôt pour livrer vite vs binaire Go séparé pour empreinte mémoire minimale en sidecar Kubernetes).

*(Arbitrés le 2026-12-10 : stockage canonique `Product` hybride — PostgreSQL par défaut + GitOps optionnel « Sync from Git », § 5.1 ; routage multi-modèle natif ASAC + port `ModelGateway` externe + sidecar optionnel `asac-llm-proxy`, § 7 ; registre OCI externe via client `OciRegistry` sur le port `Registry`, § 8 ; refonte UX unifiée + Atelier SDD PO ↔ Dev et Mémoire gouvernée L9 alignés sur `design/prototype/portal-shadcn-full.html`, § 9.)*
