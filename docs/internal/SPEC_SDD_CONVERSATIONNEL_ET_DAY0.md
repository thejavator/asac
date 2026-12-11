# Spécification : Atelier SDD conversationnel, Escalades dans l'Inbox, Challenge & Cycle Day-0 → Day-N

**Statut : Gelé (décisions validées via `/grill-me`).** Date : 2026-12-11.

Documents liés :
- Spec SDD initiale : [SPEC_SDD_PORTAIL_CHAT.md](SPEC_SDD_PORTAIL_CHAT.md)
- Parcours web & multi-dépôts : [PARCOURS_WEB_MULTIREPO.md](PARCOURS_WEB_MULTIREPO.md)
- Moteur SDD actuel : [sdd_griller.py](../../src/asac/engine/sdd_griller.py), [sdd_memory_sqlite.py](../../src/asac/adapters/sdd_memory_sqlite.py)
- UI actuelle : [SpecStudio.tsx](../../web/src/pages/SpecStudio.tsx), [DecisionRoom.tsx](../../web/src/pages/DecisionRoom.tsx), [OnboardWizard.tsx](../../web/src/components/OnboardWizard.tsx)
- Template Day-0 actuel : [bootstrap/asac.yaml](../../src/asac/templates/bootstrap/asac.yaml)

---

## 1. Décisions actées (Journal d'arbitrage `/grill-me`)

| # | Branche | Décision validée |
|---|---|---|
| **D1** | Rythme du `grill-me` | **1 question à la fois** (mode socratique strict dans le chat) : chaque réponse oriente dynamiquement la question suivante. |
| **D2** | Escalade en mode 1-par-1 | **Asynchrone** : lorsqu'une question technique (ex. `Q2`) est escaladée au Tech Lead, elle part dans son Inbox et l'analyste IA enchaîne immédiatement sur la prochaine question métier pour le PO. La session ne passe à `ready` que lorsque **toutes** les escalades et questions sont tranchées. |
| **D3** | Résolution & challenge dans le chat | **Automatique si réponse claire, débat si challenge** : une décision claire écrite dans le chat résout `Qn` (signée au nom de l'humain auteur du message, avec bouton `Reopen`) et déclenche `Qn+1` ; un challenge ou une contre-question ouvre un débat sans clore `Qn`. |
| **D4** | Escalades dans l'Inbox | **Liste unifiée avec filtres rapides** (`All` / `Run Gates` / `SDD Escalations`) + badge distinct (`SDD · Q2`) + **RBAC strict** (seul le rôle cible `owner_role`, `owner` ou `admin` peut trancher une question escaladée). |
| **D5** | Challenge post-`ready` | **Chat toujours ouvert** + bouton **Challenge spec (Red-team)** + bouton **Reopen** sur chaque question + **édition directe optionnelle de `SPEC.md`** (avec recalcul immédiat du digest `spec_sha256` et trace d'audit). |
| **D6** | Cycle Day-0 → Day-N | Le template `bootstrap` embarque dès le Day-0 **les 3 pipelines** (`bootstrap`, `feature` multi-skills SDD, `bugfix-tdd`) + pré-sélection intelligente dans `SpecStudio` (`bootstrap` tant qu'aucun run `bootstrap` n'est `completed`, puis `feature` par défaut) + choix du mode d'exécution (`Docker delegate` vs `Local assist`) dans `OnboardWizard`. |

---

## 2. Objectifs et périmètre

| Lot | Objectif | Hors périmètre |
|---|---|---|
| **Lot 1 — Chat SDD conversationnel 1-par-1** | Unifier l'expérience dans un fil chronologique unique où la question courante (1 par tour) s'affiche inline dans la bulle de l'analyste IA, avec résolution naturelle par le chat et escalade asynchrone | Refonte du viewer Markdown à droite (`SPEC.md` / `INTENT.md` / `PLAN.md` restent en split pane) |
| **Lot 2 — Escalades SDD dans l'Inbox par profil** | Unifier `Run Gates` et `SDD Escalations` dans `GET /api/v1/decisions` et `DecisionRoom.tsx` avec filtres rapides, badge compteur sidebar et RBAC strict | Notifications email/Slack dédiées aux escalades SDD (plug ultérieur sur `Notifier`) |
| **Lot 3 — Challenge, Réouverture, Red-team & Édition directe** | Permettre **Accept / Reply & Challenge / Escalate** sur chaque question, **Reopen**, **Challenge spec (Red-team)** et édition manuelle de `SPEC.md` avec recalcul/invalidation de `spec_sha256` | Historique complet multi-versions des drafts de spec avant lancement du run |
| **Lot 4 — Cycle Day-0 → Day-N & Mode Docker** | Enrichir `bootstrap` avec `bootstrap` + `feature` + `bugfix-tdd`, ajouter la pré-sélection intelligente post-`bootstrap` et le choix `delegate` (Docker) / `assist` (local) dans `OnboardWizard` | Auto-modification silencieuse d'`asac.yaml` par un agent (interdit par l'invariant d'intégrité) |

---

## 3. Spécification détaillée par lot

### Lot 1 — Expérience `grill-me` conversationnelle (1 question à la fois, escalade asynchrone)

#### 3.1 Comportement UX ([SpecStudio.tsx](../../web/src/pages/SpecStudio.tsx))
- **Fil chronologique unique (colonne gauche)** : suppression des cartes empilées au-dessus du fil de discussion.
- **Barre de synthèse sticky en haut du fil** : affiche `N open · M escalated · K resolved` avec chips cliquables (`Q1`, `Q2`, …) permettant de scroller directement vers la question dans le fil et de rouvrir une question résolue.
- **Ancrage inline par message (`message_seq`)** : chaque question émise par l'analyste IA est rendue **à l'intérieur de sa bulle** comme un bloc compact :
  - En-tête : badge `Q1`, badge `owner_role` (`product_owner` ou `tech_lead`), statut (`open` / `escalated` / `resolved`).
  - Corps : question précise + encart recommandé (*Recommendation*).
  - Actions inline :
    - **Accept** : accepte la recommandation → marque `Q1` `resolved` et **déclenche automatiquement le tour IA suivant (`Q2`)** si la session n'est pas encore complète ;
    - **Reply / Challenge** : déplie un champ inline (ou pré-remplit le chat `@Q1 :`) avec deux boutons : *Record custom decision* ou *Challenge in chat* ;
    - **Escalate** : envoie `Qn` au rôle cible (`→ Tech Lead` ou `→ Product Owner`), l'ajoute à son Inbox, et **déclenche immédiatement le tour IA suivant sur la prochaine branche non dépendante** (D2).
- **Rétrocompatibilité** : les questions sans `message_seq` (sessions antérieures) sont rattachées au premier message `agent`.

#### 3.2 Prompt & protocole JSON de `SpecGriller` ([sdd_griller.py](../../src/asac/engine/sdd_griller.py))
- **Mode socratique strict (D1)** : le prompt impose explicitement à l'analyste IA de retourner **au plus 1 nouvelle question** dans `questions` par tour (`len(questions) <= 1`), en priorisant la branche la plus structurante encore ouverte pour l'interlocuteur actif.
- **Résolution naturelle dans le chat (D3)** :
  - Le format JSON attendu par `SpecGriller` s'enrichit de :
    ```json
    {
      "reply": "...",
      "resolved_questions": [
        { "code": "Q1", "decision": "Plafond à 50 %, cumul interdit." }
      ],
      "questions": [
        {
          "code": "Q2",
          "title": "...",
          "body": "...",
          "owner_role": "tech_lead",
          "recommendation": "..."
        }
      ],
      "intent_md": "...",
      "spec_md": "...",
      "plan_md": "..."
    }
    ```
  - **Règle d'or** :
    - Si le message humain contient une réponse claire à `Qn`, l'IA l'inclut dans `resolved_questions` (signé côté backend avec `decided_by = <identité OIDC humaine du message>`, jamais l'agent) et pose la question suivante `Qn+1` (ou `questions: []` si l'arbre est épuisé).
    - Si le message humain **challenge** la recommandation ou pose une contre-question, `resolved_questions` reste vide : l'IA débat, ajuste son analyse et laisse `Qn` ouverte.
- **Escalade asynchrone (D2)** : lors d'un `POST .../questions/{qid}/escalate`, le backend marque `qid` `escalated` puis déclenche un tour `SpecGriller` en lui indiquant que `Qn` est en attente du rôle cible afin qu'il pose la prochaine question métier indépendante (ou réponde que toutes les autres branches sont déjà couvertes en attendant le Tech Lead).

#### 3.3 Schéma SQLite ([sdd_memory_sqlite.py](../../src/asac/adapters/sdd_memory_sqlite.py))
- Migration idempotente sur `spec_questions` : ajout de `message_seq INTEGER` et `escalated_by TEXT`.
- `apply_grill_turn(...)` :
  - récupère `lastrowid` du message `agent` inséré et le stocke dans `spec_questions.message_seq` ;
  - applique `resolved_questions` en attribuant `decided_by` à l'utilisateur humain ;
  - met à jour `status` (`needs_dev` s'il reste une escalade, `grilling` s'il reste une question `open`, `ready` + calcul `spec_sha256` uniquement si **toutes** les questions sont `resolved` et qu'au moins 1 décision/validation existe).

---

### Lot 2 — Escalades SDD dans l'Inbox unifiée par rôle (D4)

#### 3.1 API Inbox ([api.py](../../src/asac/portal/api.py))
- Étendre `GET /api/v1/decisions` (ou enrichir sa réponse / ajouter `GET /api/v1/inbox` consommé par `DecisionRoom`) :
  - Pour préserver la rétrocompatibilité stricte des clients existants de `GET /api/v1/decisions`, ajouter un champ `kind: Literal["gate", "spec_escalation"] = "gate"` sur les items retournés par `GET /api/v1/decisions` (avec champs optionnels `spec_id`, `spec_title`, `question_id`, `question_code`, `question_title`, `escalated_by`) :
    - Les gates de runs conservent 100 % de leurs champs existants (`kind="gate"`).
    - Les questions SDD `escalated` des projets visibles par l'utilisateur sont ajoutées avec `kind="spec_escalation"`, `role=q.owner_role`, `can_decide=(q.owner_role in effective_roles or "admin" in effective_roles or "owner" in effective_roles)`.
  - Avec `mine=true`, le filtre ne garde que les items `can_decide == True` (gates **et** escalades SDD).
  - Le compteur de la sidebar (`Inbox`) reflète le total `can_decide` (gates + escalades SDD).

#### 3.2 Contrôle RBAC serveur strict (D4)
- Dans `POST /projects/{pid}/specs/{spec_id}/questions/{qid}/resolve` :
  - Si `question.status == "escalated"`, vérifier `(roles | user_roles(data)) & {question.owner_role, "admin", "owner"}`.
  - En cas d'échec, retourner `403 Forbidden` (`"question Q2 is escalated to tech_lead"`).
  - Même vérification si `resolved_questions` du chat tente de clore une question `escalated` : ignorée tant que l'auteur du message ne détient pas le rôle cible.

#### 3.3 UI Inbox ([DecisionRoom.tsx](../../web/src/pages/DecisionRoom.tsx))
- Ajouter un sélecteur de filtre rapide dans la barre haute : **`All`** | **`Run Gates`** | **`SDD Escalations`**.
- Afficher les escalades SDD dans la même liste pleine largeur avec un badge distinct (`SDD · Q2` + rôle cible `tech_lead` / `product_owner` + titre de la spec).
- Clic sur une escalade → navigation vers `/p/{pid}/specs/{spec_id}?question={question_id}&from=inbox`.
- Dans [SpecStudio.tsx](../../web/src/pages/SpecStudio.tsx) : si `?question=<qid>` est présent, scroller et surligner la question ciblée ; si `?from=inbox`, afficher un bouton **Back to Inbox** en haut à droite.

---

### Lot 3 — Challenge, Réouverture, Red-team & Édition directe de `SPEC.md` (D5)

#### 3.1 Nouveaux endpoints ([api.py](../../src/asac/portal/api.py))
1. **`POST /projects/{pid}/specs/{spec_id}/questions/{qid}/reopen`** (`reopenSpecQuestion`) :
   - Refuse si `session.status == "in_run"` (`409 Conflict`).
   - Repasse `qid` en `open`, efface `decision`/`decided_by`/`decided_at`, repasse la session en `grilling` (ou `needs_dev` si une autre escalade existe), et met `spec_sha256 = NULL`.
   - Enregistre un événement d'audit `spec.question_reopened`.
2. **`POST /projects/{pid}/specs/{spec_id}/grill`** enrichi avec body optionnel `{ "mode": "grill" | "challenge" }` :
   - `mode="challenge"` (Red-team) : injecte une instruction d'avocat du diable dans `SpecGriller` demandant de chercher les failles métier, cas limites, risques de sécurité et incohérences avec le code du repo.
   - Si l'analyste IA émet une nouvelle question, la session repasse automatiquement de `ready` → `grilling` et `spec_sha256` est invalidé (`NULL`).
3. **`PUT /projects/{pid}/specs/{spec_id}/documents`** (`updateSpecDocuments`) :
   - Body : `{ "intent_md"?: str, "spec_md"?: str, "plan_md"?: str }`.
   - Refuse si `session.status == "in_run"` (`409 Conflict`).
   - Met à jour les documents demandés, recalcule immédiatement `spec_sha256` si `status == "ready"`, ajoute une entrée de trace dans `spec_messages` (`role="edit"`, `author=who`) et audite `spec.document_edited`.

#### 3.2 UI Challenge & Édition ([SpecStudio.tsx](../../web/src/pages/SpecStudio.tsx))
- Sur chaque question `open` / `escalated` : boutons **Accept**, **Reply / Challenge**, **Escalate** (rôle cible).
- Sur chaque question `resolved` : bouton discret **Reopen** (masqué si `status === "in_run"`).
- Dans l'en-tête / panneau contrat droit :
  - Bouton **Challenge spec (Red-team)** disponible même en statut `ready`.
  - Toggle **Preview / Edit** sur les onglets `SPEC.md` / `INTENT.md` / `PLAN.md` (bouton **Save** appelant `PUT .../documents`, désactivé si `in_run`).
- Le champ de saisie du chat reste **toujours actif** (y compris en statut `ready`, sauf `in_run`/`archived`).

---

### Lot 4 — Cycle Day-0 → Day-N : Template `bootstrap` complet & Mode Docker (D6)

#### 4.1 Template `bootstrap` étendu ([src/asac/templates/bootstrap/](../../src/asac/templates/bootstrap/))
Le manifeste généré par `bootstrap` déclare **3 pipelines** :
1. **`bootstrap`** (Day-0 initial) : `architecture` (`adr-present`, gate `tech_lead`) → `scaffolding` (`tests-green`) → `review` (`readonly`, gate `tech_lead`).
2. **`feature`** (Day-1+ SDD) : `requirements` (`analyst` avec `skills: [grill-me, write-a-prd, vertical-slice]`, `spec-present`, `denyWritePaths: ["app/**", "src/**", "tests/**"]`, gate `product_owner`) → `development` (`tdd-contract`, `loop: { max_iterations: 3, until: [tests-green] }`) → `review` (`readonly`, gate `tech_lead`).
3. **`bugfix-tdd`** (Day-1+ correctifs) : `reproduce` (`denyWritePaths: ["app/**", "src/**"]`) → `fix` (`denyWritePaths: ["tests/**"]`, `tests-green`) → `review` (`readonly`, gate `tech_lead`).

Skills & hooks inclus dans `src/asac/templates/bootstrap/` :
- Skills : `architecture.md`, `scaffold.md`, `grill-me.md`, `write-a-prd.md`, `vertical-slice.md`, `tdd-contract.md`, `review.md`.
- Hooks : `no-secrets.sh`, `adr-present.sh`, `spec-present.sh`, `tests-green.sh` (qui passe proprement si aucun test n'est encore créé lors du Day-0 ou exécute la suite détectée une fois scaffoldée).

#### 4.2 Mode d'exécution à l'onboarding (`OnboardIn` + [OnboardWizard.tsx](../../web/src/components/OnboardWizard.tsx))
- Ajouter `execution_mode: Literal["auto", "delegate", "assist"] = "auto"` sur `OnboardIn` :
  - `auto` résout en `delegate` lorsque le portail tourne avec `enqueue_runs=True` (Docker / K8s), et en `assist` en mode `--local`.
  - En mode `delegate`, les étapes du manifeste généré reçoivent automatiquement `mode: delegate` et `execution: { runner: docker, fallback: assist }`, et un `asac.vars.yaml` initial (`tool: claude-code`) est créé dans le projet (ignoré par `.gitignore`).
- Exposer dans `GET /api/v1/projects/{pid}/config` un booléen `bootstrap_completed: bool` (vrai dès qu'un run du pipeline `bootstrap` a le statut `completed`).
- Dans [SpecStudio.tsx](../../web/src/pages/SpecStudio.tsx) :
  - Si `pipelines` contient `bootstrap` et `!bootstrap_completed` → pré-sélectionner `bootstrap` (badge `Day-0 setup`).
  - Dès que `bootstrap_completed` est vrai (ou si `bootstrap` n'existe pas) → pré-sélectionner `feature` (ou `sdd-feature`).

---

## 4. Critères d'acceptation

1. **D1 (1-par-1)** : À la création d'une session SDD, le prompt `SpecGriller` demande au plus 1 question ; elle s'affiche inline dans la bulle de l'analyste IA (`message_seq`), sans carte dupliquée au-dessus du fil.
2. **D2 (Escalade asynchrone)** : Cliquer **Escalate → Tech Lead** sur `Q2` marque `Q2` `escalated`, l'affiche dans l'Inbox du Tech Lead, et déclenche immédiatement un tour IA pour poser la prochaine question métier au PO. La spec ne peut pas passer `ready` tant que `Q2` est `escalated`.
3. **D3 (Résolution naturelle & débat)** : Une réponse claire dans le chat résout `Qn` (`decided_by = <humain>`) et génère `Qn+1` ; un challenge dans le chat déclenche une réponse de débat sans clore `Qn`.
4. **D4 (Inbox unifiée & RBAC strict)** : `GET /api/v1/decisions` remonte `kind="gate"` et `kind="spec_escalation"` ; `mine=true` filtre par rôle ; un PO tentant de résoudre une escalade `tech_lead` reçoit `403` ; `DecisionRoom` offre les filtres `All` / `Run Gates` / `SDD Escalations`.
5. **D5 (Challenge post-`ready`)** : `Reopen` et `Challenge spec (Red-team)` fonctionnent sur une session `ready` et invalident `spec_sha256` dès qu'une question s'ouvre ; `PUT .../documents` édite `SPEC.md` et recalcule `spec_sha256` (avec `409` si `in_run`).
6. **D6 (Day-0 → Day-N)** : Le template `bootstrap` passe `asac validate` avec 0 erreur, contient `bootstrap` + `feature` + `bugfix-tdd`, supporte `execution_mode="delegate"` en Docker, et `SpecStudio` bascule automatiquement le pipeline par défaut de `bootstrap` à `feature` une fois `bootstrap` complété.

---

## 5. Plan d'implémentation recommandé

1. **Lot 1 + Lot 3 (Backend SDD & `SpecGriller`)** : migration `message_seq`/`escalated_by`, mode 1-par-1 + `resolved_questions`, endpoints `reopen`, `grill(mode="challenge")`, `PUT .../documents`, escalade asynchrone.
2. **Lot 2 (Inbox unifiée & RBAC strict)** : extension de `GET /api/v1/decisions` + RBAC sur escalades + filtres & navigation dans `DecisionRoom.tsx`.
3. **Lot 1 + Lot 3 (UI `SpecStudio.tsx`)** : fil conversationnel unique, blocs questions inline, barre sticky, **Accept / Reply & Challenge / Escalate / Reopen**, bouton **Challenge spec (Red-team)**, édition directe `SPEC.md`.
4. **Lot 4 (Template `bootstrap` Day-0 → Day-N & `OnboardWizard`)** : 3 pipelines dans `bootstrap`, `execution_mode` (`delegate`/`assist`), `bootstrap_completed` dans `/config` + pré-sélection intelligente.
5. **Tests & vérifications complètes** : `tests/test_sdd_conversational_and_day0.py`, tests UI Vitest dans `PortalJourneys.test.tsx`, `ruff`, `mypy --strict`, `tsc`, `vite build`, et `pytest -n auto` avant push.
