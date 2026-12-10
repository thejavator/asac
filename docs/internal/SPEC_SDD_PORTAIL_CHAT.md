# Spécifications : Atelier SDD, Skills composables et Chat d'affinage dans le portail

**Statut : Proposition à valider (pré-gel).** Date : 2026-12-10.

Documents liés :
- Cadrage plateforme : [CIBLE_ENTREPRISE.md](CIBLE_ENTREPRISE.md) (parcours A/B/C/D, règle R1, runners)
- Moteur et preuves typées : [MOTEUR_WORKFLOW.md](MOTEUR_WORKFLOW.md) (§ 12.5 P1/P2), [evidence.py](../../src/asac/governance/evidence.py)
- Architecture portail : [PLAN_PORTAIL_V2.md](PLAN_PORTAIL_V2.md)
- Prototype interactif de référence : [portal-shadcn-full.html](../../design/prototype/portal-shadcn-full.html)

---

## 1. Objectif et périmètre

ASAC gouverne aujourd'hui le cycle de livraison à partir d'une demande déjà prête (`REQUEST.md` ou ticket brut). Cette spécification couvre le **maillon amont** : permettre au **Product Owner** et au **Développeur** d'affiner ensemble une demande, une user story ou un ticket selon les principes du **SDD (Spec-Driven Development)**, en tirant parti des skills ASAC (notamment les méthodes interactives par arbre de décision type `grill-me`, `write-a-prd`, `vertical-slice`, `tdd-contract`), puis de **proposer et lancer un run gouverné** depuis le portail ou le CLI — tout en donnant au **Manager** une visibilité agrégée sur la qualité et les coûts.

| Dans le périmètre | Hors périmètre |
|---|---|
| Atelier SDD (`Specs & Chat`) intégré au portail SPA | Remplacement d'un outil de gestion de backlog complet (Jira/Linear reste source des tickets) |
| Composition de skills SDD partagés entre le portail et le CLI | Chat libre générique hors projet ou sans contexte dépôt |
| Chat guidé par agent en conteneur `worker` `autonomy: readonly` | Modification directe de code ou push sur la branche protégée depuis le chat |
| Protocole interactif `grill-me` (rounds, recommandations, escalade PO ↔ Dev dans l'Inbox) | Exécution d'agents sur le poste du développeur pilotée par le portail (interdit par R1) |
| Vérification temps réel des artefacts SDD (`INTENT.md`, `SPEC.md`, `PLAN.md`) | Déploiement après fusion de la MR (hors périmètre plateforme actuel) |
| Proposition structurée et création confirmée d'un run avec spec gelée (`sha256`) | Lancement automatique d'un run par l'agent sans confirmation humaine |
| Pont CLI sortant (`asac spec list/pull/push` et `asac apply --spec`) | |
| Synchronisation Tracker (write-back) et ouverture de PR de spec (`Forge`) | |
| Pilotage FinOps & métriques SDD pour le persona Manager | |

---

## 2. Personas et parcours

Les trois personas clés interagissent autour d'un même objet métier : la **session d'affinage SDD (`SpecSession`)**.

| Persona | Surface principale | Ce qu'il fait dans le périmètre | Limites d'accès |
|---|---|---|---|
| **Product Owner (PO)** | Portail uniquement | Démarre un affinage depuis un ticket ou une idée, répond aux questions métier (`grill-me`), escalade les points techniques au Dev, valide les critères d'acceptation, synchronise le ticket, propose ou lance un run (si son rôle projet l'autorise) | Ne modifie pas le code ; ne tranche pas seul une gate technique soumise au 4-yeux |
| **Développeur / Tech Lead** | Portail **+ CLI / IDE** | Reçoit dans son `Inbox` les questions techniques escaladées par le PO, y répond dans le chat du portail **ou** tire la spec en local (`asac spec pull`) dans son IDE (Claude Code, Cursor, Antigravity), affine `PLAN.md` et le contrat de tests (`specLevel 3`), confirme et lance le run (`delegate` ou `assist`) | En CLI local, toute communication est sortante vers le portail (R1) ; les preuves locales restent `declared` |
| **Manager** | Portail uniquement | Consulte l'état d'avancement SDD, la couverture `specLevel`, le taux d'approbation au 1er tour et la ventilation FinOps (coût affinage vs coût livraison) | **Lecture seule agrégée** : n'écrit pas dans les chats, n'accède ni aux diffs ni au code source |

### Parcours nominal (PO → Dev → Run)

```text
1. PO (Portail)     Ouvre "Specs & Chat" -> importe ticket Jira/GitHub ou saisit une demande -> choisit skill pack (ex. grill-me).
2. Worker readonly  Clone/lit repo@default_branch + Mémoire OKF en lecture seule -> vérifie les faits dans le code -> émet Round 1 (Q1 métier, Q2 technique) + brouillon SPEC.md.
3. PO (Portail)     Accepte la recommandation sur Q1 (signé OIDC) -> clique "Renvoyer au Dev (Inbox)" sur Q2.
4. Dev (Portail/CLI)Voit Q2 dans son Inbox -> répond dans le Spec Studio OU exécute `asac spec pull <id>` puis `push` -> complète PLAN.md.
5. Worker readonly  Frontière de l'arbre de décision vide -> `flagged_concerns = 0` -> calcule sha256(SPEC.md) -> affiche la carte "Proposer un run".
6. Humain habilité  Choisit pipeline (`feature-sdd` ou `bugfix-tdd`) et mode (`delegate` ou `assist`) -> clique "Confirmer & créer le run".
7. Plateforme       Crée le run via POST /projects/{pid}/runs avec `spec_session_id` + `spec_digest` gelés, archive le transcript, injecte INTENT.md/SPEC.md/PLAN.md dans le worktree.
```

---

## 3. Invariants de gouvernance et de sécurité

Ces invariants ne sont pas négociables ; ils prolongent [CIBLE_ENTREPRISE.md](CIBLE_ENTREPRISE.md) et [MOTEUR_WORKFLOW.md](MOTEUR_WORKFLOW.md).

1. **Règle R1 (zéro connexion vers le poste)** : le portail ne joint jamais une machine de développeur. Le pont CLI (`asac spec pull/push`) est exclusivement initié par le poste en HTTPS sortant.
2. **Isolation du portail (zéro `docker.sock` côté BFF)** : le service `portal` reste stateless/read-only. Tout tour de chat agent est exécuté sur le service `worker` via `JobQueue` dans un conteneur éphémère.
3. **Bac à sable strict `autonomy: readonly`** : le conteneur d'affinage SDD monte le dépôt et les règles en lecture seule (`ro`), n'a accès qu'aux outils MCP lecture seule, ne reçoit aucun secret d'écriture forge/production et ne peut ni commiter ni pousser.
4. **Unicité des skills (Portail = CLI)** : le chat du portail monte exactement les mêmes fichiers de skills (`.asac/skills/` ou registre signé Ed25519) via `harness.mount(skill)` que le CLI local. Aucun prompt métier n'est codé en dur dans le backend du portail.
5. **Immutabilité de la spec à l'entrée du run** : dès qu'un run est créé depuis une session SDD, le triplet `(INTENT.md, SPEC.md, PLAN.md)` et le transcript sont gelés avec empreinte `sha256` dans `ArtifactStore` et liés au run. Toute modification ultérieure de la session ne modifie jamais rétroactivement un run lancé.
6. **Proposition sans exécution autonome** : l'agent peut *proposer* la création d'un run dans le chat ; seule une action humaine authentifiée OIDC (`POST /projects/{pid}/runs`, contrôle RBAC + budget, refus de compte de service G12) le déclenche.
7. **Plafonds FinOps (G5)** : chaque session SDD dispose d'un budget propre (coût USD, tokens, nombre max de tours) vérifié avant et après chaque tour et agrégé dans le plafond mensuel du projet/organisation.
8. **Source vérifiée vs déclarée (P8)** : les payloads SDD (`intent_doc`, `spec_doc`, `plan_doc`) calculés par le worker/plateforme portent `assurance: "verified"` ; un brouillon poussé depuis un poste local via `asac spec push` est re-parsé par la plateforme sur son contenu textuel et tracé avec provenance `cli_push`.
9. **Audit chaîné (V4) & isolation multi-tenant** : chaque création de session, décision sur une question, escalade, synchronisation tracker et création de run est inscrite dans `audit` avec `actor_type`, identité OIDC et `project_id` (extensible `tenant_id`).

---

## 4. Spécifications fonctionnelles et critères d'acceptation

Numérotation `S1` à `S10` (distincte des fonctionnalités fondation `F1`–`F69` gelées dans [asac-specs-v1.md](asac-specs-v1.md)).

### S1. Composition de skills et Skill Pack SDD

Un agent ou une session d'affinage peut monter plusieurs skills complémentaires (ex. méthode d'entretien + contrat de sortie SDD + conventions organisationnelles) depuis le dépôt ou le registre signé (`FilesystemRegistry`, puis OCI).

- **Manifeste (`asac.yaml`)** : l'attribut `agent.skills: [skill_a, skill_b]` est accepté en complément de `agent.skill` (les deux étant mutuellement exclusifs ; `asac validate` émet une erreur dédiée si les deux sont présents ou si un skill référencé n'existe pas).
- **Adaptateurs harness** : `mount()` projette tous les skills listés dans le format natif du harness (`.claude/skills/<name>/SKILL.md`, `.cursor/rules/<name>.mdc`, etc.) dans l'ordre déclaré.
- **Skill Pack SDD officiel** (fourni dans le catalogue / gabarit `sdd-feature`, signé Ed25519) :
  - `sdd/grill-me` : entretien par arbre de décision en rounds (`Q1`, `Q2`… avec recommandation par défaut), recherche autonome des faits dans le codebase et la Mémoire OKF avant de questionner l'humain.
  - `sdd/write-a-prd` : cadrage objectifs, périmètre, utilisateurs et non-objectifs (`INTENT.md`).
  - `sdd/vertical-slice` : découpage en tranches verticales livrables et liste structurée des fichiers impactés (`PLAN.md`).
  - `sdd/tdd-contract` : formulation des critères d'acceptation testables et du contrat de tests verrouillés (`specLevel: 3`).

**Critères d'acceptation S1 :**
1. `asac validate` accepte `agent.skills: [...]`, refuse la présence simultanée de `skill` et `skills`, et refuse tout skill absent.
2. Les tests de conformité harness vérifient que `mount()` écrit chaque skill déclaré dans le worktree sans écraser les autres.
3. Les 4 skills du Skill Pack SDD sont installables via `asac registry install` avec vérification SHA-256 + signature Ed25519.
4. Un gabarit `asac init --template sdd-feature` génère un projet valide (`asac validate` code 0) utilisant ce pack et `specLevel: 3`.

---

### S2. Cycle de vie des sessions d'affinage SDD (`SpecSession`)

Une `SpecSession` est une ressource de premier niveau rattachée à un projet (`project_id`).

- **Points d'entrée** :
  1. Import d'un ticket existant via le port `Tracker` (Jira, GitHub Issues, GitLab Issues) : titre, description, labels et URL sont copiés à la création avec digest initial.
  2. Demande libre saisie dans le portail (ou via CLI).
  3. Reprise d'une spec existante dans git (`docs/specs/...`) pour itération.
- **États** :
  - `grilling` : affinage actif, au moins une question ouverte dans la frontière.
  - `needs_dev` : au moins une question est escaladée vers le rôle `tech_lead` / `developer`.
  - `ready` : frontière vide (`flagged_concerns = 0`), au moins 1 critère d'acceptation vérifié, `sha256` figé.
  - `in_run` : au moins un run a été créé depuis cette session (lien bidirectionnel `spec_session_id ↔ run_id`).
  - `archived` : abandonnée ou remplacée (auditée).
- **Budget de session** : plafonds configurables par projet (défaut : `2.00 USD`, `200 000 tokens`, `20 tours`). Tout dépassement bloque les nouveaux tours avec message clair et escalade possible par un `owner` / `admin`.

**Critères d'acceptation S2 :**
1. Création d'une session depuis un ticket mocké/réel (`Tracker`) et depuis une demande libre ; l'auteur OIDC et la source sont enregistrés dans `audit`.
2. Les transitions d'état suivent strictement le graphe ci-dessus ; impossible de passer en `ready` tant qu'une question bloquante reste ouverte ou escaladée.
3. Un dépassement du budget de session bloque l'envoi d'un nouveau tour (HTTP 402/422 RFC 9457) et écrit `spec.budget_exceeded` dans `audit`.

---

### S3. Exécution du chat agent en sandbox `readonly` (Worker + SSE)

Le chat du portail repose sur l'infrastructure asynchrone existante (`JobQueue` + `worker` + harness headless) afin d'éviter toute duplication de moteur agentique.

- **Déroulement d'un tour (`POST /projects/{pid}/specs/{id}/messages`)** :
  1. Le BFF enregistre le message utilisateur (auteur OIDC, rôle, horodatage) et empile un job `kind="spec_turn"` dans `JobQueue`.
  2. Le `worker` réclame le job (`SKIP LOCKED`), prépare (ou réutilise pendant un TTL idle configurable, ex. 10 min) un conteneur `asac-agent` éphémère en **`autonomy: readonly`** monté sur le commit courant de la branche protégée + la Mémoire OKF approuvée + les skills actifs de la session.
  3. Le harness exécute le tour (ex. `claude -p --resume <harness_session_id> --output-format stream-json` avec outils lecture seule et `--strict-mcp-config` si MCP lecture seule déclarés).
  4. Les événements de streaming (faits vérifiés dans le repo, texte, bloc structuré `grill-me`, mise à jour des artefacts brouillons `INTENT.md`/`SPEC.md`/`PLAN.md`, coût/tokens) sont publiés sur un flux **SSE** (`GET /projects/{pid}/specs/{id}/events`) consommé par la SPA.
  5. À la fin du tour, le worker enregistre la réponse, le coût réel (`spend.recorded`), les artefacts mis à jour dans `ArtifactStore`, et recalcule les preuves SDD côté plateforme.

**Critères d'acceptation S3 :**
1. Le service `portal` ne possède ni `docker.sock` ni accès git en écriture ; toute exécution passe par `JobQueue` et `worker`.
2. Un test adversarial prouve que le conteneur d'un tour `spec_turn` échoue s'il tente d'écrire dans le dépôt monté ou d'accéder à des secrets non déclarés.
3. Les événements SSE livrent en temps réel le statut du tour, les faits vérifiés (`checked_facts`), le message et la mise à jour du contrat SDD sans rechargement de page.
4. Le coût et les tokens de chaque tour sont mesurés depuis le harness, ajoutés au cumul de la session et au budget projet.

---

### S4. Protocole structuré `grill-me` et relais PO ↔ Dev

Pour éviter un simple mur de texte dans le chat, le Skill Pack `sdd/grill-me` émet (en plus du texte libre) un bloc structuré JSON/YAML validé par schéma Pydantic côté worker décrivant la **frontière de l'arbre de décision**.

- **Structure d'une question (`SpecQuestion`)** :
  - `code` (`Q1`, `Q2`…), `title`, `body`, `recommendation`
  - `owner_role` : `product_owner` (décision métier) ou `tech_lead` (décision technique/architecture)
  - `blocking` : booléen (défaut `true`)
  - `status` : `open` | `escalated` | `resolved` | `dismissed`
  - `decision`, `decided_by` (sub OIDC), `decided_at`
- **Interactions UI (cf. [portal-shadcn-full.html](../../design/prototype/portal-shadcn-full.html))** :
  - **Accepter la recommandation** (1 clic) : appelle `POST /projects/{pid}/specs/{id}/questions/{qid}/resolve`, enregistre la décision signée OIDC, l'ajoute au fil du chat et déclenche la mise à jour de `SPEC.md`.
  - **Répondre librement** : l'utilisateur saisit une autre décision dans le chat ; l'agent la prend en compte et clôt ou affine la branche.
  - **Escalader au Dev (`Renvoyer au Dev (Inbox)`)** : appelle `POST /projects/{pid}/specs/{id}/questions/{qid}/escalate`, passe `status = "escalated"`, fait basculer la session en `needs_dev`, fait apparaître l'item dans l'`Inbox` du projet/organisation et envoie une notification (Slack/Teams/SMTP/webhook si configuré).

**Critères d'acceptation S4 :**
1. Une réponse d'agent contenant un bloc structuré valide crée ou met à jour les `SpecQuestion` en base ; un bloc malformé dégrade proprement en message texte sans faire planter le tour (et journalise un avertissement).
2. Accepter une recommandation enregistre l'identité OIDC dans `spec_questions` et `audit` (`spec.question_resolved`).
3. Escalader une question vers `tech_lead` la rend immédiatement visible dans `GET /decisions` / `Inbox` filtré pour le rôle `tech_lead` et déclenche l'événement de notification `spec.question_escalated`.
4. Un utilisateur de rôle `manager` ou `reader` reçoit HTTP 403 sur `resolve`, `escalate` et `messages`.

---

### S5. Contrat SDD temps réel (`INTENT.md`, `SPEC.md`, `PLAN.md`)

À chaque tour de chat ou résolution de question, la plateforme exécute les vérificateurs déterministes existants de [evidence.py](../../src/asac/governance/evidence.py) sur les brouillons de la session :
- `verify_intent_doc()` → `IntentDocPayload` (`title`, `goals`, `sha256`)
- `verify_spec_doc()` → `SpecDocPayload` (`title`, `acceptance_criteria`, `flagged_concerns`, `sha256`)
- `verify_plan_doc()` → `PlanDocPayload` (`title`, `planned_files`, `sha256`)

Dans le Spec Studio (panneau droit), la SPA affiche :
- la chaîne SDD (`Request → INTENT.md → SPEC.md → PLAN.md → Run`),
- le rendu Markdown sécurisé (CSP stricte, sans HTML brut) de `SPEC.md`,
- les objectifs `INTENT.md` et la liste des fichiers prévus `PLAN.md` (qui servira ensuite au calcul de `plan_diff_match` pendant le run),
- la liste des `flagged_concerns` (ouverts vs tranchés avec signataire).

**Critères d'acceptation S5 :**
1. Aucun champ SDD affiché comme `verified` n'est saisi manuellement par le LLM : `acceptance_criteria`, `flagged_concerns`, `planned_files` et `sha256` sont tous calculés par `evidence.py`.
2. L'empreinte `spec_digest` affichée dans le portail est le SHA-256 exact du contenu `SPEC.md` stocké dans `ArtifactStore`.
3. La session ne passe `ready` que si `verify_spec_doc()` réussit, `len(acceptance_criteria) >= 1` et aucune question bloquante n'est ouverte.

---

### S6. Proposition et création gouvernée d'un run depuis le chat

Lorsque la session atteint l'état `ready`, le chat affiche une **carte de proposition structurée « Créer un run ASAC »** :
- Affiche `spec_digest` (`sha256`), `specLevel` cible, nombre de critères d'acceptation et `flagged_concerns: 0`.
- Permet à l'utilisateur habilité de choisir :
  - le **pipeline** parmi ceux déclarés dans `asac.yaml` du projet,
  - le **mode d'exécution** (`delegate` sur worker hébergé, ou `assist` pour reprise en CLI par un développeur),
  - une option de **réutilisation de la spec vérifiée** (`preverified_spec: true` par défaut lorsque le pipeline le permet).
- **Effet de la confirmation (`POST /projects/{pid}/specs/{id}/launch-run`)** :
  1. Vérifie les permissions RBAC (`developer`, `tech_lead`, `owner`, `admin`, ou `product_owner` si autorisé par le profil projet) et les plafonds de concurrence/budget (`L5 bis`, `G5`).
  2. Gèle un snapshot immuable des artefacts (`INTENT.md`, `SPEC.md`, `PLAN.md`, `transcript.json`) avec leurs digests dans `ArtifactStore`.
  3. Crée le run avec `spec_session_id` et `spec_digest`, écrit `REQUEST.md` et `docs/specs/<run_id>/{INTENT,SPEC,PLAN}.md` dans le worktree.
  4. **Traitement de l'étape `requirements`** : si le pipeline déclare `accepts_preverified_spec: true` sur son étape de spec **et** que la spec est approuvée par le rôle requis par la gate de cette étape (ex. `product_owner`), le moteur enregistre `spec_doc` (`assurance: "verified"`, `sha256` lié) et démarre directement à l'étape suivante (`development`). Sinon (ou si le plancher d'organisation impose une gate explicite), le run s'arrête sur la gate de `requirements` avec la spec déjà prête pour signature.

**Critères d'acceptation S6 :**
1. Un agent ne peut jamais déclencher `launch-run` lui-même (absence d'outil/permission dans le worker `readonly`).
2. Le run créé porte `spec_session_id` et `spec_digest` dans `runs` et `audit` (`run.created_from_spec`).
3. Modifier ultérieurement la session ou créer une révision ne change pas le `spec_digest` du run déjà créé.
4. Le contournement de l'étape `requirements` est refusé si le rôle exigé par la gate n'a pas signé la spec ou si le plancher d'organisation (G11) l'interdit.

---

### S7. Synchronisation Tracker et ouverture de PR de spec

Depuis le Spec Studio (avant ou indépendamment de la création d'un run) :
- **Synchroniser le ticket (`POST /projects/{pid}/specs/{id}/sync-tracker`)** : utilise le port `Tracker` existant pour publier un commentaire structuré (ou mettre à jour la description selon la config projet) contenant les objectifs, critères d'acceptation, `sha256` et lien vers la session portail.
- **Ouvrir une PR/MR de spec (`POST /projects/{pid}/specs/{id}/open-pr`)** : utilise le port `Forge` existant (même mécanisme sécurisé que `pipeline_drafts`) pour créer une branche `asac/spec-<id>`, commiter `docs/specs/<id>/{INTENT,SPEC,PLAN}.md` avec l'auteur OIDC réel et ouvrir une PR/MR vers la branche protégée (jamais de push direct).

**Critères d'acceptation S7 :**
1. `sync-tracker` et `open-pr` utilisent exclusivement les ports `Tracker` et `Forge` et passent leurs suites de conformité.
2. Chaque action est enregistrée dans `audit` (`spec.tracker_synced`, `spec.pr_opened`) avec l'URL externe produite.
3. Aucun secret ou jeton n'apparaît dans le ticket, la PR ou l'audit.

---

### S8. Pont Portail ↔ CLI pour le développeur (`asac spec`)

Le développeur peut travailler indifféremment sur le portail ou dans son terminal/IDE grâce à un groupe de sous-commandes CLI (100 % sortantes, conformes R1) :

| Commande | Action |
|---|---|
| `asac spec list [--project <id>] [--mine]` | Liste les sessions SDD du projet (dont celles en attente d'avis Dev). |
| `asac spec pull <spec_id>` | Télécharge `INTENT.md`, `SPEC.md`, `PLAN.md`, les questions ouvertes (`QUESTIONS.json`) et monte les skills actifs de la session dans `.asac-state/specs/<spec_id>/`. |
| `asac spec answer <spec_id> <Q1> --decision "..."` | Enregistre la décision du développeur sur une question ouverte/escaladée via l'API portail. |
| `asac spec push <spec_id>` | Pousse les modifications locales de `SPEC.md`/`PLAN.md` vers la session portail (avec contrôle de conflit par `base_sha256` — refuse l'écrasement silencieux). |
| `asac apply -p <pipeline> --spec <spec_id> [--mode assist]` | Démarre un run local (ou sur la plateforme via `--enqueue`) pré-rempli avec la spec figée `spec_id`. |

**Critères d'acceptation S8 :**
1. `asac spec pull` puis `push` synchronise une modification de `PLAN.md` et la fait apparaître dans le Spec Studio du portail.
2. En cas de modification concurrente côté portail entre `pull` et `push`, `asac spec push` retourne une erreur de conflit (`409 Conflict`) sans écraser la version serveur.
3. `asac apply --spec <spec_id>` injecte les fichiers SDD dans le worktree et enregistre `spec_digest` dans l'audit du run.

---

### S9. Visibilité SDD dans `Run Detail` et `Inbox`

- **Inbox unifiée (`GET /decisions` ou `/inbox`)** : retourne à la fois les gates de runs en attente et les questions SDD escaladées (`kind: "gate" | "spec_question"`), filtrables par rôle (`Pour mon rôle`).
- **Run Detail** :
  - Affiche la provenance SDD (`spec_session_id`, `specLevel`, `sha256`, lien vers le Spec Studio).
  - L'onglet **`Evidence`** rend les payloads vérifiés de [evidence.py](../../src/asac/governance/evidence.py) : `intent_doc`, `spec_doc` (critères + `flagged_concerns`), `plan_doc`, `plan_diff_match` (fichiers prévus vs modifiés hors plan vs manquants), `review_tally` (par passe `bugs` / `security` / `compliance`), et le statut `scope.denyWritePaths`.

**Critères d'acceptation S9 :**
1. Une gate et une question SDD escaladée apparaissent toutes deux dans l'Inbox et incrémentent le badge projet/organisation.
2. Dans `Run Detail > Evidence`, un fichier modifié hors `PLAN.md` est signalé visuellement (`unplanned_files`) et les politiques Rego lisent le même payload `plan_diff_match`.

---

### S10. Pilotage Manager (FinOps SDD et qualité)

Sans jamais exposer les transcripts bruts, les diffs ou le code source au rôle `manager` :
- **Costs & budgets** : ventile le coût vérifié entre **Livraison (pipelines)** et **Affinage SDD (`Specs & Chat · readonly`)**, avec coût moyen par spec et respect des plafonds G5.
- **Indicateurs qualité SDD (Overview & Costs)** :
  - Part des runs lancés depuis une spec vérifiée (`% SDD`),
  - Taux d'approbation des gates au 1er tour (runs issus du Spec Studio vs requêtes brutes),
  - Répartition par `specLevel` (1 / 2 / 3) et temps moyen de résolution d'une escalade PO ↔ Dev.

**Critères d'acceptation S10 :**
1. Les endpoints agrégés (`/overview`, `/costs/summary`) incluent les métriques SDD calculées depuis Postgres/SQLite (aucune valeur hardcodée).
2. Un test de sécurité vérifie que le rôle `manager` ne peut pas lire les messages bruts de chat ni les diffs de code (`403 Forbidden`), tout en pouvant consulter les titres/statuts/coûts agrégés des sessions SDD.

---

## 5. Architecture technique

### 5.1 Modèle de données (Postgres + SQLite)

Schéma unique aligné sur [PLAN_PORTAIL_V2.md](PLAN_PORTAIL_V2.md) (colonne `project_id` + RLS Postgres, prêt pour `tenant_id`) :

| Table | Colonnes clés |
|---|---|
| `spec_sessions` | `id`, `project_id`, `title`, `source_kind` (`ticket`\|`web`\|`git`), `source_ref`, `status`, `spec_level`, `active_skills_json`, `base_commit`, `spec_digest`, `harness_session_id`, `budget_usd`, `spent_usd`, `spent_tokens`, `turn_count`, `created_by`, `created_at`, `updated_at` |
| `spec_messages` | `id`, `session_id`, `seq`, `actor_type` (`human`\|`agent`\|`system`), `actor_id`, `actor_role`, `content_md`, `checked_facts_json`, `cost_usd`, `tokens`, `created_at` |
| `spec_questions` | `id`, `session_id`, `code`, `title`, `body`, `recommendation`, `owner_role`, `blocking`, `status`, `decision`, `decided_by`, `decided_at`, `created_at` |
| `spec_artifacts` | `id`, `session_id`, `kind` (`intent`\|`spec`\|`plan`\|`transcript`), `path`, `sha256`, `payload_json` (sortie `evidence.py`), `assurance`, `storage_ref`, `updated_at` |
| `runs` (extension) | + `spec_session_id` (nullable FK), + `spec_digest` (nullable), + `spec_level` (nullable) |

### 5.2 API `/api/v1` et matrice RBAC

Erreurs RFC 9457 (`application/problem+json`), CSRF obligatoire sur toutes les mutations session cookie.

| Méthode & route | Rôles autorisés | Rôle |
|---|---|---|
| `GET /projects/{pid}/specs` | `reader`, `manager`, `product_owner`, `developer`, `tech_lead`, `owner`, `admin` | Liste des sessions (vue filtrée pour `manager`) |
| `POST /projects/{pid}/specs` | `product_owner`, `developer`, `tech_lead`, `owner`, `admin` | Créer une session SDD (ticket ou demande libre) |
| `GET /projects/{pid}/specs/{id}` | `reader`, `product_owner`, `developer`, `tech_lead`, `owner`, `admin` (`manager` : métadonnées seules) | Détail session, questions, artefacts SDD |
| `PATCH /projects/{pid}/specs/{id}/skills` | `product_owner`, `developer`, `tech_lead`, `owner`, `admin` | Modifier les skills montés sur la session |
| `POST /projects/{pid}/specs/{id}/messages` | `product_owner`, `developer`, `tech_lead`, `owner`, `admin` | Poster un message et empiler un job `spec_turn` |
| `GET /projects/{pid}/specs/{id}/events` | `reader`, `product_owner`, `developer`, `tech_lead`, `owner`, `admin` | Flux SSE temps réel du tour agent |
| `POST /projects/{pid}/specs/{id}/questions/{qid}/resolve` | `product_owner`, `developer`, `tech_lead`, `owner`, `admin` (vérification rôle cible si escaladée) | Accepter / trancher une question |
| `POST /projects/{pid}/specs/{id}/questions/{qid}/escalate` | `product_owner`, `developer`, `tech_lead`, `owner`, `admin` | Escalader une question vers le Dev (`Inbox`) |
| `PUT /projects/{pid}/specs/{id}/artifacts` | `developer`, `tech_lead`, `owner`, `admin` | Push CLI (`base_sha256` obligatoire → `409` si conflit) |
| `POST /projects/{pid}/specs/{id}/sync-tracker` | `product_owner`, `developer`, `tech_lead`, `owner`, `admin` | Écrire les critères sur le ticket `Tracker` |
| `POST /projects/{pid}/specs/{id}/open-pr` | `product_owner`, `developer`, `tech_lead`, `owner`, `admin` | Ouvrir une PR/MR `asac/spec-<id>` via `Forge` |
| `POST /projects/{pid}/specs/{id}/launch-run` | `developer`, `tech_lead`, `owner`, `admin` (+ `product_owner` si autorisé par projet) | Geler la spec et créer un run ASAC |

### 5.3 Exécution `worker` pour `spec_turn`

- Nouvelle valeur de `jobs.kind` : `"spec_turn"` (prioritaire devant les jobs batch longs pour garantir une latence interactive correcte).
- Le worker gère un pool léger de conteneurs `readonly` à durée de vie courte (`ASAC_SPEC_IDLE_TTL=600s`, max configurable par projet) afin d'éviter le coût de démarrage Docker à chaque message, tout en garantissant l'effacement complet à l'expiration.
- Les événements du harness (`stream-json`) sont relayés via un canal pub/sub Postgres (`LISTEN/NOTIFY`) ou polling court en SQLite dev vers le endpoint SSE du BFF.

### 5.4 Évolution rétrocompatible de `asac.yaml` (v0.4 → v0.5)

```yaml
agents:
  analyst:
    skills: [sdd/grill-me, sdd/tdd-contract]   # nouveau : liste ordonnée (ou `skill:` unique conservé)
    provider: llm
    harness: var.tool

pipelines:
  feature:
    specLevel: 3
    steps:
      requirements:
        capability: specification_engineering
        agent: analyst
        accepts_preverified_spec: true         # nouveau : accepte une spec figée du Spec Studio
        producesEvidence: [intent_doc, spec_doc, plan_doc]
        gate: { type: human, role: product_owner, timeout: 24h }
```

---

## 6. Plan de livraison incrémental et stratégie de vérification

Conformément à la règle « Vérité d'abord » ([features/README.md](../project/features/README.md)), chaque lot est livré avec tests unitaires, tests de conformité/RBAC et au moins un test d'intégration sur le système réel.

| Lot | Contenu | Preuve requise pour « Vérifiée » |
|---|---|---|
| **SDD-1 : Fondation & SDD visible** | `S1` (composition `agent.skills` + Skill Pack SDD signé + gabarit `sdd-feature`) + `S9` (onglet `Evidence` typé dans `RunDetail`) | Tests `validate` + `mount` + registre signé + test Playwright sur `RunDetail > Evidence` avec `plan_diff_match` réel |
| **SDD-2 : Backend SpecSession, `grill-me` & Worker `readonly`** | `S2` + `S3` + `S4` + `S5` (tables, API `/specs`, job `spec_turn`, conteneur `readonly`, SSE, protocole `grill-me`, Inbox unifiée) | Matrice RBAC complète (incl. refus `manager` 403) + test adversarial `readonly` + test réel Claude Code dans Docker produisant un round `grill-me` et un `spec_doc` vérifié |
| **SDD-3 : SPA Spec Studio & lancement de run** | `S6` + `S7` + `S10` (écrans `Specs & Chat` et `Spec Studio` fidèles à [portal-shadcn-full.html](../../design/prototype/portal-shadcn-full.html), carte « Proposer un run », `sync-tracker`, `open-pr`, FinOps Manager) | Test E2E Playwright : PO répond `Q1` → escalade `Q2` → Dev répond depuis `Inbox` → création du run avec `spec_digest` gelé → vérification `Costs & budgets` en rôle Manager |
| **SDD-4 : Pont CLI développeur** | `S8` (`asac spec list/pull/answer/push`, `asac apply --spec`, gestion conflit `409`) | Test fonctionnel CLI ↔ serveur portail local (HTTP réel) incluant un cas de conflit concurrent |

---

## 7. Questions ouvertes à trancher avant gel

1. **Droit du Product Owner à lancer un run `delegate`** : un PO peut-il confirmer directement *« Confirmer & créer le run »* en mode `delegate`, ou doit-il par défaut envoyer une demande de lancement au `developer`/`tech_lead` (configurable par projet) ? *Recommandation : autorisé par défaut pour le PO dès que toutes les questions `tech_lead` sont tranchées, désactivable dans le profil projet.*
2. **Saut de l'étape `requirements` (`accepts_preverified_spec`)** : si le PO a déjà signé toutes les décisions dans le Spec Studio, saute-t-on la gate humaine de `requirements` dans le run, ou garde-t-on une signature explicite d'approbation de la spec complète avant `launch-run` ? *Recommandation : un bouton explicite « Approuver la spec & créer le run » qui produit le digest signé OIDC et évite la double validation.*
3. **Rétention des transcripts de chat** : les échanges bruts du Spec Studio sont-ils conservés dans `ArtifactStore` au même cycle de rétention que les runs, ou purgés après X jours tout en gardant `SPEC.md` et les décisions `SpecQuestion` ? *Recommandation : conserver le transcript lié à chaque run créé (auditabilité) et purger les brouillons abandonnés après 90 jours.*
