# Spécification : Atelier SDD conversationnel, Escalades dans l'Inbox, Challenge & Cycle Day-0 → Day-N

**Statut : Proposition prête pour validation / implémentation.** Date : 2026-12-11.

Documents liés :
- Spec SDD initiale : [SPEC_SDD_PORTAIL_CHAT.md](SPEC_SDD_PORTAIL_CHAT.md)
- Parcours web & multi-dépôts : [PARCOURS_WEB_MULTIREPO.md](PARCOURS_WEB_MULTIREPO.md)
- Moteur SDD actuel : [sdd_griller.py](../../src/asac/engine/sdd_griller.py), [sdd_memory_sqlite.py](../../src/asac/adapters/sdd_memory_sqlite.py)
- UI actuelle : [SpecStudio.tsx](../../web/src/pages/SpecStudio.tsx), [DecisionRoom.tsx](../../web/src/pages/DecisionRoom.tsx), [OnboardWizard.tsx](../../web/src/components/OnboardWizard.tsx)
- Template Day-0 actuel : [bootstrap/asac.yaml](../../src/asac/templates/bootstrap/asac.yaml)

---

## 1. Contexte et constats terrain

L'expérimentation réelle dans Docker (`OnboardWizard` Day-0 → `Specs & Chat` → `Run`) a fait ressortir **4 frictions concrètes** :

1. **Rupture du fil conversationnel (`grill-me`)** : afficher les questions `Q1`, `Q2`, … sous forme de cartes empilées *au-dessus* du chat coupe la lecture chronologique et duplique visuellement l'échange avec l'analyste IA.
2. **Escalades SDD absentes de l'Inbox** : le bouton *Escalate to Dev (Inbox)* change le statut de la question en `escalated`, mais l'endpoint `GET /api/v1/decisions` (l'écran **Inbox**) ne remonte encore que les gates de runs — le Tech Lead ou le PO ciblé ne reçoit donc jamais la demande dans son Inbox.
3. **Impossibilité de challenger une recommandation ou une spec prête** : une question ne propose qu'un bouton *Accept recommendation*, et une fois toutes les questions résolues (`ready`), l'UI ne pousse que vers *Confirm & launch run* sans action explicite de challenge / contre-proposition / red-team.
4. **Impasse post-`bootstrap` (Day-0 → Day-N)** : le template Day-0 `bootstrap` ne déclare aujourd'hui que le pipeline `bootstrap` (`architecture` → `scaffolding` → `review`) en mode `assist`. Une fois le projet bootstrappé, aucun pipeline `feature` ou `bugfix-tdd` n'est disponible pour enchaîner sur les user stories suivantes, et les étapes ne sont pas prêtes pour le mode délégué Docker (`mode: delegate`, `runner: docker`).

---

## 2. Objectifs et périmètre

| Lot | Objectif | Hors périmètre |
|---|---|---|
| **Lot 1 — Chat SDD conversationnel & inline** | Unifier l'expérience dans un fil unique chronologique où les questions `grill-me` sont ancrées dans le message de l'agent qui les a émises, avec résolution naturelle par le chat | Refonte du viewer Markdown à droite (`SPEC.md`/`INTENT.md`/`PLAN.md` restent en split pane) |
| **Lot 2 — Escalades SDD dans l'Inbox par rôle** | Faire remonter les questions SDD `escalated` dans l'Inbox globale et projet (`GET /api/v1/decisions`), filtrées par rôle (`owner_role`), avec navigation directe vers la question | Notifications email/Slack temps réel dédiées (réutilisent le port `Notifier` existant plus tard) |
| **Lot 3 — Challenge, Contre-proposition & Red-team** | Permettre de répondre autrement que la recommandation, de rouvrir une question, de challenger via le chat même en statut `ready` (invalidation du digest), et de lancer un tour *Red-team* | Versioning Git de l'historique des drafts de spec avant lancement du run |
| **Lot 4 — Template Day-0 → Day-N (`bootstrap` + `feature` + `bugfix-tdd`)** | Livrer dès le Day-0 un `asac.yaml` complet contenant `bootstrap`, `feature` (multi-skills SDD) et `bugfix-tdd`, avec choix du mode d'exécution (`assist` local vs `delegate` Docker) | Auto-modification silencieuse d'`asac.yaml` par un agent (interdit par l'invariant d'intégrité des règles) |

---

## 3. Spécification détaillée par lot

### Lot 1 — Expérience `grill-me` 100 % conversationnelle

#### 3.1 Principes UX
- **Fil chronologique unique (colonne gauche)** : suppression du bloc de cartes séparées au-dessus du fil.
- **Ancrage par message (`message_seq`)** : chaque question créée par un tour d'analyste IA est rattachée au message `agent` correspondant (`spec_questions.message_seq`). Elle s'affiche **dans la bulle de ce message** sous forme d'un bloc décision compact (code `Q1`, rôle propriétaire, résumé, recommandation mise en avant).
- **Barre de synthèse compacte (sticky en haut du chat)** :
  - Affiche en une ligne : `2 open · 1 escalated · 3 resolved` + chips cliquables `Q1`, `Q2` permettant de scroller directement vers la question dans le fil.
- **Résolution naturelle dans le chat** :
  - Quand l'utilisateur écrit dans le chat (ex. *« Pour Q1, on refuse le cumul de codes promo et on plafonne à 50 % »*), le prompt de `SpecGriller` autorise l'analyste IA à retourner un champ `resolved_questions: [{ "code": "Q1", "decision": "..." }]` en plus de `reply`, `questions`, et des documents mis à jour.
  - Le backend applique ces résolutions en traçant explicitement `decided_by = <utilisateur humain du message>` (jamais signé par l'agent seul : la décision reste attribuée à l'humain authentifié qui l'a formulée dans le chat).

#### 3.2 Évolutions schéma & API
- Table `spec_questions` ([sdd_memory_sqlite.py](../../src/asac/adapters/sdd_memory_sqlite.py)) :
  - Ajouter colonne nullable `message_seq INTEGER` (migration idempotente `ALTER TABLE ... ADD COLUMN` si absente).
  - Rétrocompatibilité : les questions existantes avec `message_seq IS NULL` s'affichent dans le premier message `agent` de la session.
- Réponse JSON de `SpecGriller` ([sdd_griller.py](../../src/asac/engine/sdd_griller.py)) :
  - Ajouter le champ optionnel :
    ```json
    "resolved_questions": [
      { "code": "Q1", "decision": "Plafond à 50 %, cumul interdit." }
    ]
    ```
  - Chaque entrée résout la question correspondante si elle est `open` ou `escalated`, avec `decided_by = <humain>` et journalise un message de décision dans la timeline.

---

### Lot 2 — Escalades SDD intégrées dans l'Inbox par profil

#### 3.1 Contrat fonctionnel
- Lorsqu'un utilisateur clique **Escalate** sur une question (`Q2`), il choisit (ou confirme) le rôle cible : `tech_lead` (par défaut pour un PO) ou `product_owner` (par défaut pour un Dev/Tech Lead).
- La question passe en statut `escalated`, `owner_role = <rôle cible>`, et la session passe en `needs_dev` (ou `needs_po` / `needs_input` selon le rôle cible).
- **Visibilité dans l'Inbox (`GET /api/v1/decisions`)** :
  - L'Inbox retourne une liste unifiée (ou deux sections claires : *Pending Gates* & *SDD Escalations*) contenant :
    1. Les gates de runs en attente (`kind: "gate"`),
    2. Les questions SDD escaladées (`kind: "spec_escalation"`), pour tous les projets visibles par l'utilisateur.
  - Chaque item `spec_escalation` expose :
    ```json
    {
      "kind": "spec_escalation",
      "id": "spec_ab12_q2_9f1a",
      "project_id": "demo-day0",
      "spec_id": "spec_ab12",
      "spec_title": "Ajouter les codes promo",
      "question_code": "Q2",
      "question_title": "Contrat d'arrondi HT vs TTC",
      "owner_role": "tech_lead",
      "escalated_by": "Product Owner (po)",
      "can_decide": true,
      "created_at": "2026-12-11T12:00:00Z"
    }
    ```
  - **Filtrage par profil (`mine=true`)** : ne conserve que les items où `owner_role` fait partie des rôles effectifs de l'utilisateur sur ce projet (ou `admin`).
  - **Badge sidebar Inbox** : le compteur inclut `pending_gates + my_escalated_spec_questions`.
- **Parcours au clic dans l'Inbox ([DecisionRoom.tsx](../../web/src/pages/DecisionRoom.tsx))** :
  - Clic sur un item `gate` → ouvre `/p/{pid}/runs/{run_id}?gate={gate_id}&from=inbox` (comportement existant).
  - Clic sur un item `spec_escalation` → ouvre `/p/{pid}/specs/{spec_id}?question={question_id}&from=inbox` :
    - L'écran `SpecStudio` scrolle sur la question escaladée (mise en évidence visuelle) et affiche un bouton **Back to Inbox** en haut à droite.
    - Dès que le profil ciblé tranche la question, l'escalade disparaît immédiatement de son Inbox.

#### 3.2 Sécurité & gouvernance
- Contrôle RBAC côté serveur sur `POST .../questions/{qid}/resolve` : si la question est `escalated`, vérifier que l'acteur détient bien `owner_role` (ou `admin`/`owner`) sur le projet ; sinon retourner `403 Forbidden`.
- Toute escalade et résolution d'escalade est auditée dans `portal-admin.db` (`spec.question_escalated`, `spec.question_resolved`).

---

### Lot 3 — Challenger une question, une recommandation ou une spec `ready`

#### 3.1 Actions sur chaque question inline
Remplacer le bouton unique *Accept recommendation* par **3 actions explicites** :
1. **Accept** : valide la recommandation par défaut (1 clic).
2. **Reply / Challenge** : déplie un petit formulaire inline sous la question avec deux choix :
   - **Record custom decision** (`POST .../questions/{qid}/resolve` avec le texte saisi par l'utilisateur — permet de trancher *contre* la recommandation IA),
   - **Challenge with AI** (envoie `@Q1 [challenge]: <texte>` dans le chat → l'analyste IA réévalue le cas, ajuste `SPEC.md` / `PLAN.md` et met à jour ou reformule la question).
3. **Escalate** : menu rapide `→ Tech Lead` / `→ Product Owner`.

#### 3.2 Réouverture & Red-team après `ready`
- **Bouton `Reopen`** sur une question `resolved` (`POST /projects/{pid}/specs/{spec_id}/questions/{qid}/reopen`) :
  - Repasse la question en `open`, efface `decision`/`decided_by`, bascule la session de `ready` → `grilling`, et **invalide `spec_sha256` (`null`)** (interdit si la session est déjà `in_run` → `409 Conflict`).
- **Bouton `Challenge spec (Red-team)`** (`POST /projects/{pid}/specs/{spec_id}/grill` avec body `{ "mode": "challenge" }`) :
  - Disponible même quand la session est `ready`.
  - Passe au `SpecGriller` une consigne *avocat du diable* : chercher les angles morts (cas limites, erreurs, sécurité, rétrocompatibilité, hypothèses non vérifiées dans le code).
  - Si l'IA détecte des failles et émet de nouvelles questions (`Q3`, …), la session repasse automatiquement de `ready` → `grilling` et `spec_sha256` redevient `null` jusqu'à résolution complète.
  - Si l'IA ne trouve aucun angle mort bloquant, la session reste `ready` et l'analyste le confirme dans le chat.
- **Chat toujours actif en statut `ready`** : poster un message dans le chat en statut `ready` déclenche un tour IA normal ; si de nouvelles questions sont ouvertes ou si `SPEC.md` est modifié, le digest `spec_sha256` est soit invalidé (`grilling`) soit recalculé (`ready`).

---

### Lot 4 — Cycle Day-0 → Day-N : Template `bootstrap` complet & exécution Docker

#### 4.1 Ce que doit contenir le template `bootstrap` ([src/asac/templates/bootstrap/asac.yaml](../../src/asac/templates/bootstrap/asac.yaml))
Un projet créé depuis le Golden Path `bootstrap` ne doit pas être bloqué après son premier run. Son `asac.yaml` doit déclarer **3 pipelines dès le Day-0** :

1. **`bootstrap`** *(Day-0 — exécuté une fois pour initialiser le dépôt)* :
   - `architecture` (`architect`, skill `architecture`) → produit `ARCHITECTURE.md` (stack, structure, sécurité, CI) + hook `adr-present` → gate humain `tech_lead` ;
   - `scaffolding` (`developer`, skill `scaffold`, dépend de `architecture`) → génère le squelette applicatif, les tests smoke initiaux et adapte `.asac/hooks/tests-green.sh` à la stack retenue ;
   - `review` (`reviewer`, `autonomy: readonly`, dépend de `scaffolding`) → vérifie la conformité avec `ARCHITECTURE.md` → gate humain `tech_lead`.
2. **`feature`** *(Day-1+ — cycle SDD nominal pour toutes les fonctionnalités suivantes)* :
   - `requirements` (`analyst`, **multi-skills** `skills: [grill-me, write-a-prd, vertical-slice]`) → `SPEC.md` + gate `product_owner` ;
   - `development` (`developer`, skill `tdd-contract`, `loop: { max_iterations: 3, until: [tests-green] }`) ;
   - `review` (`reviewer`, `autonomy: readonly`) → gate `tech_lead`.
3. **`bugfix-tdd`** *(Day-1+ — correctifs confinés par test de régression)* :
   - `reproduce` (`developer`, `scope.denyWritePaths: ["app/**", "src/**"]`) → écrit d'abord le test qui échoue ;
   - `fix` (`developer`, `scope.denyWritePaths: ["tests/**"]`) → corrige l'implémentation jusqu'à `tests-green` ;
   - `review` (`reviewer`, `autonomy: readonly`) → gate `tech_lead`.

#### 4.2 Transition guidée Day-0 → Day-N dans l'UI
- Dans **Specs & Chat → Confirm & launch run** :
  - Si le projet possède un pipeline `bootstrap` et qu'**aucun run `bootstrap` n'est `completed`**, pré-sélectionner `bootstrap` avec un libellé explicite (`bootstrap (Day-0 initial setup)`).
  - Dès qu'un run `bootstrap` est `completed`, pré-sélectionner automatiquement **`feature`** (et marquer `bootstrap (completed)` en option secondaire).
- **Compatibilité Docker (`--enqueue`) dès l'onboarding** :
  - Ajouter dans `OnboardIn` / [OnboardWizard.tsx](../../web/src/components/OnboardWizard.tsx) un sélecteur **Execution mode** :
    - `Docker isolated (delegate)` — pré-sélectionné automatiquement lorsque le portail tourne avec `enqueue_runs=True` (génère `mode: delegate`, `execution: { runner: docker, fallback: assist }` sur les étapes du manifeste généré),
    - `Local assisted (assist)` — pré-sélectionné en mode `asac portal --local`.
  - Évite qu'un projet onboardé dans Docker reste bloqué en `assist` faute de développeur en CLI !

---

## 4. Critères d'acceptation

### Lot 1 — Chat conversationnel
- [ ] `SpecStudio` n'affiche plus les cartes de questions en doublon au-dessus du fil ; chaque question apparaît inline dans le message `agent` qui l'a émise (`message_seq`).
- [ ] Une barre de synthèse compacte indique le nombre de questions `open` / `escalated` / `resolved` et permet de naviguer vers chacune.
- [ ] Répondre à `Q1` en texte libre dans le chat peut résoudre `Q1` via `resolved_questions` tout en signant la décision avec l'identité OIDC de l'humain ayant posté le message.

### Lot 2 — Escalades SDD dans l'Inbox
- [ ] `GET /api/v1/decisions` inclut les `spec_questions` en statut `escalated` visibles par l'utilisateur (`kind: "spec_escalation"`).
- [ ] Avec `mine=true`, un `tech_lead` voit les escalades `owner_role == "tech_lead"` et un `product_owner` voit celles `owner_role == "product_owner"`.
- [ ] Cliquer sur une escalade dans l'Inbox ouvre `/p/{pid}/specs/{spec_id}?question={qid}&from=inbox` avec bouton **Back to Inbox**.
- [ ] Un utilisateur sans le `owner_role` requis reçoit `403` s'il tente de résoudre une question escaladée.

### Lot 3 — Challenge & Red-team
- [ ] Chaque question propose **Accept**, **Reply / Challenge** (décision personnalisée ou challenge envoyé à l'IA), et **Escalate**.
- [ ] `POST .../questions/{qid}/reopen` repasse une question résolue en `open`, remet la session en `grilling` et annule `spec_sha256` (`409` si `in_run`).
- [ ] `POST .../specs/{spec_id}/grill` avec `{"mode": "challenge"}` exécute un tour *Red-team* ; toute nouvelle question générée repasse une session `ready` en `grilling`.

### Lot 4 — Cycle Day-0 → Day-N
- [ ] Le template `bootstrap` génère un `asac.yaml` valide (`asac validate` → 0 erreur) contenant les 3 pipelines `bootstrap`, `feature` et `bugfix-tdd`.
- [ ] Un projet onboardé en mode `delegate` (Docker) exécute `bootstrap` via `worker` + `DockerRunner` sans aucune intervention CLI.
- [ ] Après complétion d'un run `bootstrap`, `SpecStudio` propose `feature` par défaut pour les sessions SDD suivantes.

---

## 5. Plan de tests requis

1. **Backend / API (`tests/test_sdd_conversational_and_day0.py`)** :
   - Rattachement `message_seq` des questions + résolution naturelle via `resolved_questions` attribuée à l'humain ;
   - Escalade PO → `tech_lead` apparaissant dans `GET /api/v1/decisions?mine=true` pour TL (absente pour PO), `403` si PO tente de résoudre, disparition de l'Inbox après résolution par TL ;
   - `reopen` + `grill(mode="challenge")` faisant repasser une spec `ready` → `grilling` et invalidant `spec_sha256` ;
   - Validation du template `bootstrap` étendu (3 pipelines `bootstrap`, `feature`, `bugfix-tdd`, modes `assist` et `delegate`).
2. **UI React (`web/src/pages/PortalJourneys.test.tsx`)** :
   - Rendu inline des questions dans les bulles du chat + action **Reply / Challenge** + bouton **Challenge spec (Red-team)** ;
   - Rendu des items `SDD Escalation` dans `DecisionRoom` et navigation vers `/p/{pid}/specs/{spec_id}?question=...`.
3. **Régression complète** : `ruff`, `mypy --strict src`, `vitest`, `tsc --noEmit`, `vite build`, `pytest -n auto`.
