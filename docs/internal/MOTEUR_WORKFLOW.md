# Moteur de workflow complet avec gouvernance

> **Cadrage 2026-12-07 : lire d'abord [CIBLE_ENTREPRISE.md](CIBLE_ENTREPRISE.md).** Deux modes (machine du
> développeur, plateforme d'entreprise), du ticket à la **fusion dans git**. Trois conséquences pour
> ce document :
> 1. **Le déploiement après la fusion est hors périmètre** : tout ce qui le concerne (gate `prod_deploy`,
>    condensé d'image et de manifeste, canary, retour arrière) est **conçu pour plus tard** et marqué
>    **[reporté]** ci-dessous. Il va dans la roadmap, pas dans les lots.
> 2. **R1 : le portail ne joint jamais un poste de développeur.** Les fonctions où la plateforme agit
>    sur le sandbox d'un run (§ 5 : shell, aperçu, steering, interviews) ne valent **que pour les
>    runners hébergés**. Sur un poste, le développeur est déjà aux commandes.
> 3. **Runners selon le mode** : poste = worktree local, Docker, Kubernetes local ou `srt` ; plateforme
>    = Docker puis Kubernetes ; microVM et nuages de sandbox (Daytona, Modal) plus tard. État : SQLite
>    sur poste, Postgres sur la plateforme.

Statut : **conception, rien n'est construit**. Ce document définit huit capacités à ajouter à ASAC
pour qu'il soit un outil de workflow complet, en gardant la gouvernance qu'il a déjà. Il naît de
l'analyse comparative avec Fabro (https://docs.fabro.sh). Ce que le code fait aujourd'hui reste dit
par [status.md](../project/status.md) et nulle part ailleurs.

## 0. Principe directeur

Fabro est un moteur : il exécute vite, et ne gouverne pas (pas d'audit, pas de rôles, identité des
approbations non enregistrée). ASAC est une gouvernance : preuves, gates liées à un commit, audit
append-only, politiques Rego. Le but n'est pas de copier Fabro, c'est de **donner à ASAC un moteur
aussi expressif sans perdre une seule garantie**.

Chaque capacité ci-dessous est donc écrite avec deux colonnes : ce qu'elle apporte, et **ce qu'elle
ne doit pas casser**. Les invariants suivants valent pour toutes.

### Invariants de gouvernance (non négociables)

| # | Invariant | Conséquence pour le moteur |
|---|---|---|
| G1 | Une approbation porte sur **un objet précis, identifié par un condensé** (`actionDigest`) : un commit pour le code, une MR ou une spécification (voir §7.5) ; **[reporté]** un digest d'image ou de manifeste pour un déploiement | Un checkpoint, un fork ou une reprise ne réutilisent jamais une gate approuvée sur un autre objet : elle repasse `pending` |
| G2 | L'audit est **append-only**, y compris pour ce qui est nouveau | Tout nouvel événement (boucle, fork, steering, routage) est écrit dans l'audit avec acteur et digest |
| G3 | Les **règles** (manifeste, hooks, Rego) ne sont jamais modifiables par l'agent | Un sous-agent, un enfant ou un fork hérite des règles du dépôt principal, jamais de sa propre copie |
| G4 | **Pas de réponse n'est pas un accord** | Un timeout de gate ne vaut jamais approbation. Il suit une arête d'échec ou expire |
| G5 | Le **budget** est un plafond dur, agrégé, à trois niveaux : run, étape, projet | Les enfants, les ensembles et les boucles consomment le budget du run parent ; le plafond projet borne la somme de ses runs |
| G6 | Un agent **ne valide pas son propre travail** | Un critique, un juge ou un membre d'ensemble ne peut pas approuver ce qu'il a produit (voir §2) |
| G7 | Le **chemin humain** reste un citoyen de premier rang | Toute étape a un équivalent `assist` ; un accès sandbox humain est audité |
| G8 | Tout ce qui est **déclaré** est validé avant le lancement | `asac validate` refuse un graphe, un routage ou une automation invalides (codes `ASACxxx`) |
| G9 | **L'orchestrateur du cycle n'est pas un LLM** | Le chemin dans le graphe est déterministe et vérifiable avant le lancement (voir §0.1) |
| G10 | La **mémoire est de la donnée, jamais une règle**, et ce qu'on injecte à un agent est audité | Un agent ne peut pas écrire dans la mémoire de confiance ; chaque contexte injecté laisse un événement avec son digest (voir §9) |
| G11 | **Un projet ne peut que durcir** le plancher de l'organisation, jamais l'assouplir | La rigueur effective d'une gate est le maximum entre plancher d'organisation, profil du projet et contexte du run (§7.5) |
| G12 | **Un compte de service ne crée jamais une approbation** | Ni l'agent, ni une automation, ni un jeton machine ne décide une gate humaine ; vérifié par une règle Rego fournie par défaut (§7.5) |

## 0.1 Qui orchestre : le moteur, l'agent ou l'humain

Les trois, **chacun à son niveau**. Ce n'est pas un choix, c'est une répartition, et G9 la fixe.

| Niveau | Qui | Décide | Ne décide pas |
|---|---|---|---|
| **Le cycle** : quelle étape, quel ordre, quand s'arrêter, quel budget | **Le moteur**, déterministe, piloté par le manifeste | Le chemin dans le graphe, les boucles, les plafonds, les reprises | Le contenu du travail |
| **L'intérieur d'une étape** : découpage, outils, sous-agents | **L'agent**, borné par le moteur | Comment produire le résultat | Quelle étape suit, s'il peut sortir de ses droits, s'il peut valider son travail |
| **Les décisions** : approuver, accepter un risque, réorienter | **L'humain** | Les gates, le steering, les exceptions | Ne modifie pas le graphe d'un run en cours : une nouvelle définition est un nouveau run ou un fork |

**Pourquoi le moteur n'est pas un LLM.** Un orchestrateur LLM peut sauter une gate, boucler sans fin
ou se choisir un chemin moins contrôlé. G1 (gate sur un commit), G4 (pas de réponse n'est pas un
accord) et G5 (budget dur) ne tiennent que si le chemin est vérifiable **avant** le lancement
(`asac validate`, G8). C'est aussi la position du backlog 0.5 : pas de framework multi-agent qui
déplace le processus dans du code, et celle de Fabro (un harnais déterministe autour d'une IA qui ne
l'est pas).

**Ce que l'agent peut proposer, sans décider.** Trois formes, toutes bornées :

| Forme | Fonctionnement | Garde-fou |
|---|---|---|
| **Planificateur** | Un agent produit un plan ou une décomposition en tâches | Le plan est une **preuve** (`plan`), soumise à une gate. Le moteur n'exécute que ce qui rentre dans les étapes et arêtes **déjà déclarées** : un plan ne crée pas d'étape |
| **Choix d'arête** | À une bifurcation, l'agent désigne une sortie | Parmi celles que `next` autorise ; une sortie hors liste est refusée (`route.invalid`) ; le choix est audité avec sa justification |
| **Sous-agents** | Orchestration locale à une étape (§3) | Droits réduits, profondeur et budget bornés, aucune gate |

**Ce que fait l'humain en cours de run.** Mode `assist` (il tient l'étape), steering et accès au
sandbox (§5), toujours audités. S'il veut un autre chemin, il **fork** (§4) : l'original n'est pas
modifié.

**Règle de conception.** Plus une décision est irréversible ou engage une responsabilité, plus elle
monte : l'agent propose, le moteur applique ce qui est déclaré, l'humain tranche ce qui engage.

Convention de nommage : les nouvelles clés du manifeste sont en camelCase (`dependsOn`, `maxVisits`)
pour ne pas aggraver le mélange déjà signalé dans `SCOPE_V1.md`.

---

## 1. Expressivité du workflow : graphe libre, boucles, sous-workflows, child runs

### Aujourd'hui
Un pipeline est une liste d'étapes reliées par `dependsOn` : c'est un **DAG**. Il existe `loop`
(relance jusqu'à ce que les checks passent), `parallel` (vagues d'étapes indépendantes) et
`retries`. Il n'y a ni condition, ni retour en arrière, ni composition de pipelines.

### Ce qu'on ajoute

**1.1 Transitions conditionnelles.** Une étape déclare ses sorties selon son résultat.

```yaml
pipelines:
  feature:
    steps:
      implement:
        capability: implementation
        agent: dev
        next:
          - when: outcome == "succeeded"     # défaut si omis
            to: verify
          - when: outcome == "failed"
            to: fix
      verify:
        capability: verification
        agent: qa
        next:
          - when: evidence.tests_green == true
            to: review
          - to: fix                          # arête sans `when` : alternative
      fix:
        capability: implementation
        agent: dev
        maxVisits: 3                         # plafond de passages
        next: [{ to: verify }]
```

- **Résultats** (`outcome`) : `succeeded`, `failed`, `partial`, `skipped`, plus `blocked` et
  `gate_waiting` (déjà existants, jamais routables : un blocage de gouvernance ne se contourne pas).
- **`needs_attention`** : un état unique « un humain doit regarder », distinct de `failed`. Il
  regroupe budget épuisé, échec répété (signature identique), régression détectée, fournisseur
  indisponible sous contrainte de classification, message tombé en file de rebut. L'opérateur
  **relance** (le run reprend de son checkpoint, la dépense est conservée) ou **abandonne**. Il n'est
  pas routable par `next` : seul un humain en sort.
- **Expressions de `when`** : lecture seule sur `outcome`, `evidence.<type>`, `gate.<id>.status`,
  `budget.remaining`, `visits`. Pas de code arbitraire. Évaluées par le moteur, pas par l'agent.
- **Cycles autorisés** à condition que chaque étape d'un cycle ait `maxVisits` (défaut 3, maximum
  10). Validation `ASAC0xx` : un cycle sans plafond est refusé.
- **Signature d'échec** : si une étape échoue deux fois avec la même signature (même erreur
  normalisée, mêmes fichiers touchés), le cycle s'arrête et le run passe en `failed` au lieu de
  consommer le budget.
- **`goalGate: true`** sur une étape : le run échoue si elle n'a pas réussi, même si le graphe a
  atteint sa sortie.

**1.2 Sous-workflows.** Un pipeline peut en inclure un autre comme une étape.

```yaml
      security:
        use: pipelines/security-review     # sous-pipeline
        with: { target: "${run.branch}" }  # paramètres typés
```

Le sous-pipeline s'exécute **dans le même run** (même worktree, même audit, même budget). Ses étapes
apparaissent préfixées (`security.scan`). Ses gates sont des gates du run.

**1.3 Child runs.** Un pipeline lance un **autre run**, avec son propre worktree et sa branche.

```yaml
      port-service:
        childRun: { pipeline: migrate, for: ["billing", "ledger"], concurrency: 2 }
```

- Le run enfant a son identifiant (`run_<pipeline>_<clé>_c<n>`), un lien vers le parent, et un
  statut remonté au parent (`child.succeeded`, `child.failed`).
- Le parent attend ses enfants (`join: all | any | quorum(n)`).
- **G5** : le budget des enfants est prélevé sur celui du parent.
- **G1** : la branche du parent n'intègre que des commits dont **chaque gate d'enfant est
  approuvée**. Le parent ne peut pas approuver à la place d'un enfant.
- **Parallélisme isolé** : chaque branche d'un fan-out travaille dans **son propre worktree**. Le
  fan-in fusionne les branches, et **échoue sur conflit** en rendant la main à une gate humaine ; il
  ne choisit jamais en silence. Fabro partage un seul checkout entre branches et en paie le prix en
  bugs (voir §12.2).

**1.4 Parallélisme entre runs (workflows indépendants).** Distinct du fan-out de §1.3, où le parent
sait ce qu'il lance. Ici, des runs **sans lien** s'exécutent en même temps : trois tickets Jira
arrivent ensemble, deux développeurs lancent un run local, un run planifié croise un run de ticket.

*Aujourd'hui (vérifié dans le code, 2026-12-07)*

| Fait | Source |
|---|---|
| Chaque run a **son worktree et sa branche** `asac/<run_id>`, créés depuis le HEAD du dépôt : l'isolement de fichiers existe | `engine/workspace.py` |
| La file de jobs supporte **plusieurs workers** sans double prise (`FOR UPDATE SKIP LOCKED` en Postgres, `BEGIN IMMEDIATE` en SQLite), bail de 30 min, au moins une fois, 5 tentatives | `adapters/jobs_*.py` |
| Un worker traite **un job à la fois** | `engine/worker.py` |
| Un webhook rejoué **reprend** le même run au lieu d'en créer un (`run_<pipeline>_<clé>`) ; le daemon exécute **dans le gestionnaire de webhook** | `daemon/app.py` |
| Le parallélisme **entre étapes d'un run** existe (`parallel` 1 à 8), état « Works », jamais prouvé en run réel | `engine/apply.py`, `status.md` |
| SQLite en mode WAL, un seul écrivain à la fois ; Postgres : schéma par projet, verrou consultatif à l'ouverture | `state_sqlite.py`, `state_postgres.py` |

*Ce qui manque*

| Manque | Risque |
|---|---|
| **Aucun plafond de concurrence** par projet, locataire ou machine | Un lot de 50 tickets lance 50 runs : coût, quotas de modèle, machine saturée |
| **Aucune détection de recouvrement** : deux runs modifient le même module sans le savoir | Deux MR qui se contredisent ; un humain découvre le conflit à la fusion |
| **Aucun ordre ni verrou** entre runs sur un même dépôt | Le second run part d'un HEAD déjà périmé |
| **Pas de rebase ni de re-test** quand la branche cible avance pendant le run | Une MR verte contre un HEAD ancien peut casser après fusion |
| Le daemon exécute **dans la requête** | Un run long bloque ou fait expirer le webhook ; pas de contre-pression |
| Identifiant de run sans fournisseur ni locataire | Collision (`12` GitHub et `12` GitLab) ; pire en cloud |
| Pas de **quota équitable** entre projets ou locataires | Un projet bruyant affame les autres |
| Aucun contexte partagé entre runs | Chaque run ignore ce que font les autres (§9) |

*Ce qu'on ajoute*

1. **Tout run passe par la file.** Le daemon et l'API ne font qu'**enregistrer la demande et
   répondre** ; un worker exécute. Cela donne la contre-pression, la reprise après crash et l'unique
   chemin pour appliquer les plafonds. Le mode local garde l'exécution directe, sans file.
2. **Plafonds en cascade**, du plus large au plus étroit, le plus strict gagne (G11) :
   locataire, organisation, projet, pipeline, et par ressource (modèle, runner).

   ```yaml
   concurrency:
     project: 4              # runs actifs en même temps
     perPipeline: { dev-feature: 2 }
     perKey: 1               # un seul run actif par ticket
     onFull: queue           # queue | reject
     fairness: roundRobin    # entre projets d'un même locataire
   ```
   Un run au-delà du plafond est `queued`, visible au portail avec sa position et sa cause. Il
   n'est **jamais perdu en silence**.
3. **Plusieurs workers** par plateforme (mise à l'échelle horizontale), chacun avec un nombre de
   places. Un worker reste **un job à la fois par place** : ne pas réentrer dans le moteur.
4. **Empreinte d'un run** : l'ensemble des chemins et modules qu'il touche, **déclaré** (manifeste,
   `touches:`) puis **observé** (diff de la branche, à chaque commit d'étape). C'est ce que lit
   l'alerte de conflit de §9.4 et S25. Deux niveaux de preuve : déclaré (Works), observé depuis le
   diff Git (Proven).
5. **Conflit entre runs : décision humaine par défaut** (D9, §9.8). Politiques par projet :
   `warn` (alerte), `gate` (gate `conflict`, un humain attend, fusionne ou scinde), `serialize`
   (le second run attend la fin du premier, via `blockedBy`). Jamais de résolution silencieuse.
6. **Base mouvante** : le run note le commit de base. À l'approbation de la gate de fusion, le moteur
   **compare** la base à la cible. Si elle a avancé : rebase **puis re-test**, et la gate précédente
   est **invalidée** (G1 : le commit a changé). Une MR approuvée contre un HEAD périmé ne part pas.
7. **Identifiant de run** `run_<locataire>_<fournisseur>_<pipeline>_<clé>` (ou un condensé), pour
   supprimer les collisions. C'est le même correctif que C8f.
8. **Budget agrégé** (G5) : plafond du projet partagé entre runs concurrents, **réservé au
   démarrage** pour éviter que dix runs dépassent ensemble ce que chacun respecte.
9. **Verrous courts, pas de verrou long** : seules les écritures partagées (état, file) sont
   verrouillées. Aucun verrou ne couvre un run entier : un run bloqué par un humain ne doit pas en
   bloquer d'autres.

*Local et plateforme*

- **Local** : SQLite, un écrivain à la fois. Plusieurs runs lancés à la main sont acceptés (un
  worktree chacun), plafond par défaut à 2 pour ne pas saturer une machine de développeur. Le
  détecteur de recouvrement regarde les worktrees de la même machine.
- **Plateforme** : Postgres, plusieurs workers, plafonds et équité par locataire ; l'empreinte vient
  de la forge (MR ouvertes) et pas seulement de ce que le moteur connaît.

*Pièges*
- **Deux runs sur le même ticket** : `perKey: 1` et reprise du run existant, jamais un doublon.
- **Étapes parallèles dans des runs parallèles** : le plafond de concurrence compte les **places
  d'exécution**, pas les runs ; sinon 4 runs × `parallel: 8` = 32 agents.
- **Famine** : un run en attente de gate humaine ne tient aucune place d'exécution (état
  `awaiting_gate`, worktree conservé, runner libéré).
- **Preuve** : le parallélisme intra-run n'a jamais été prouvé en run réel ; l'inter-run, jamais testé
  avec plusieurs workers. Aucun des deux ne passe « Proven » sans test de charge réel.

### À ne pas casser
G1 (une boucle qui change le commit invalide la gate précédente), G3 (un enfant lit les règles du
dépôt principal), G5 (budget agrégé), G8 (validation des cycles).

### Ce qui change dans le code
Un modèle de graphe dans `model/` (arêtes, `when`, `maxVisits`) ; `engine/plan.py` passe de vagues
à parcours de graphe ; `engine/runtime.py` gère visites et signatures ; validation `validate/` ;
schéma `asac-manifest-0.5.schema.json`. Le champ `dependsOn` reste valable : un pipeline sans `next`
se comporte exactement comme aujourd'hui (compatibilité 0.4).

---

## 2. Routage multi-modèle et ensembles

### Aujourd'hui
Le choix de l'outil se fait par étape (`agent.harness`, surchargé dans les vars). Pas de routage de
modèle, pas de bascule, pas d'ensemble. Le backlog 0.5 liste `routing` et `critic` comme non conçus.

### Ce qu'on ajoute

**2.1 Routage déclaratif (couche 2, valeurs).** Une feuille de règles associe des sélecteurs à des
modèles. Elle vit dans `asac.vars.yaml` pour que le choix de modèle ne touche pas la couche 1.

```yaml
routing:
  default: { provider: anthropic, model: sonnet, effort: medium }
  rules:
    - match: { capability: implementation }
      use: { provider: anthropic, model: opus, effort: high }
    - match: { capability: review }
      use: { provider: openai, model: gpt-5 }          # autre fournisseur
    - match: { sensitivity: restricted }               # donnée sensible
      use: { provider: bedrock, model: sonnet, region: eu-west-1 }
      only: true                                       # interdit tout autre
  fallback: [ { provider: bedrock, model: sonnet } ]   # si le premier échoue
  costCap: { perStepUsd: 2.00, perRunUsd: 15.00, perProjectUsdMonth: 800 }   # G5 : trois niveaux
```

- Sélecteurs : `capability`, `step`, `agent`, `sensitivity`, `specLevel`, `tag`. La règle la plus
  spécifique gagne ; une égalité est refusée à la validation.
- **Sensibilité** : une étape dont les entrées portent une sensibilité ne peut être routée que vers
  des fournisseurs autorisés par une politique Rego (`routing.rego`). Le routage ne contourne pas
  les politiques : il leur est soumis.
- **Fallback** : bascule sur erreur de fournisseur, jamais sur échec de travail. Chaque bascule est
  auditée (`routing.fallback`, avec raison). **Elle est bornée par la classification des données
  (fail-closed)** : un dépôt ou une étape `confidential` ne bascule jamais vers un fournisseur hors
  de la liste autorisée, même si tous les autres sont en panne. Le run passe alors en attente
  (`needs_attention`, voir §1.1) et réessaie, il n'« assouplit » pas. Causes de bascule : 429, 5xx,
  délai, quota, 401/403/404, refus du modèle ; pas 400/413.
- **Classification** : `confidential` (modèle privé ou région fixée uniquement), `internal` (privé
  par défaut ; cloud sans conservation des données seulement si le projet l'autorise), `public`
  (tout fournisseur autorisé). Elle est croisée avec le type de tâche (génération, relecture,
  audit de sécurité, planification) dans `routing.rego`.
- **Masquage avant sortie** : tout contenu qui part vers un fournisseur hors de l'organisation passe
  par une détection de secrets (motifs et entropie) ; un secret détecté est masqué ou bloque l'appel.
  C'est la même fonction de redaction que pour les événements (§6, §12.1).
- Chaque décision de routage est écrite dans l'audit (`routing.selected`, règle appliquée, modèle).

**2.2 Critique (pattern `critic`).** Une étape peut déclarer un critique.

```yaml
      implement:
        agent: dev
        critic:
          agent: reviewer
          distinct: provider        # provider | model | agent
          blocking: true            # un refus du critique renvoie vers l'étape
```

**G6** : `distinct` est vérifié à l'exécution contre le routage réel. Si le critique et l'auteur
tombent sur le même fournisseur alors que `distinct: provider`, le run s'arrête (`critic.not_distinct`).
Le critique **produit une preuve** (`review_findings`) ; il n'ouvre ni ne ferme une gate.

**2.3 Ensembles.** Plusieurs agents traitent la même étape, un agent de synthèse tranche.

```yaml
      design:
        ensemble:
          members: [ { agent: arch-a, provider: anthropic }, { agent: arch-b, provider: openai } ]
          synthesize: { agent: arch-lead }
          strategy: pick | merge | vote
```

Chaque membre travaille dans **son propre sous-worktree** ; seul le résultat de la synthèse atteint
la branche du run. Les coûts s'additionnent dans le budget de l'étape (G5). Tous les résultats
membres sont conservés comme livrables, pour qu'un relecteur voie les alternatives écartées.

### À ne pas casser
G3 (le routage est une valeur, pas une règle modifiable par l'agent), G5, G6, politique de
résidence des données.

---

## 3. Boucle d'agent maison, avec garde-fous et sous-agents

### Aujourd'hui
ASAC ne fait **pas** tourner l'agent : il pilote un outil externe (Claude Code prouvé, Codex et
Cursor en commande construite). Décision documentée dans le backlog 0.5 : ne pas introduire de
framework multi-agent qui déplacerait le processus dans du code Python.

### Décision à prendre
Deux voies, non exclusives.

| Voie | Description | Pour | Contre |
|---|---|---|---|
| **A. Boucle native** (`harness: asac-loop`) | ASAC appelle une API de modèle, exécute les outils dans le runner, renvoie les résultats | Contrôle complet des garde-fous, routage et coût exacts, fonctionne avec n'importe quel modèle | Réécrire ce que les harnais font bien ; on porte la qualité de l'agent |
| **B. Protocole d'agent** (ACP / MCP) | ASAC parle un protocole stdio standard à n'importe quel agent | Neutralité, peu de code | Garde-fous limités à ce que l'agent expose |

**Recommandation : B d'abord, A ensuite et seulement pour les étapes qui en ont besoin.** La
neutralité vis-à-vis de l'outil est un argument ASAC ; la boucle native sert les modèles sans harnais
et les étapes à garde-fous stricts.

### Garde-fous de la boucle native (obligatoires si A est construite)
- **Plafonds** : tours (`maxTurns`), tokens, coût, durée ; atteindre un plafond est un arrêt de
  gouvernance, pas une erreur (audit `guardrail.hit`).
- **Détection de boucle** : même appel d'outil avec les mêmes arguments N fois de suite, ou
  alternance sans progrès (hash des diffs) → arrêt.
- **Outils** : liste blanche par agent (déjà `agent.tools`) ; outils intégrés `shell`, `read_file`,
  `write_file`, `edit_file`, `grep`, `glob`, `web_fetch`. Chaque appel d'outil passe par le hook
  `preTool` et par Rego avant exécution, et est audité avec digest des arguments.
- **Permissions** par étape : `read-only` | `read-write` | `read-write+net(<hôtes>)`. Refus audités
  (`tool.denied`).
- **Failover** de fournisseur : c'est le routage du §2.

### Frontière d'outils : un seul point de passage
Pour que « l'agent ne détient aucun secret » soit vrai et pas seulement déclaré, tout appel à un
système extérieur (forge, tracker, CI ; déploiement **[reporté]**) passe par **un service unique**, jamais par
l'agent. À chaque appel, dans cet ordre : identité de l'appelant, **déduplication par clé
d'idempotence** `(run, étape, passage, outil)` pour qu'une relance ne rejoue pas un effet, décision de
politique, exécution avec les secrets du projet (jamais renvoyés à l'agent), enregistrement dans le
journal (`tool.invoked` : outil, décision, raisons, nombre de demandes et d'exécutions).

Chaque agent a une **matrice d'outils autorisés et interdits**, déclarée dans le manifeste (`agent.tools`
existe déjà) et appliquée ici : le codeur ne peut ni pousser sur une branche protégée, ni fusionner,
ni déployer ; le relecteur ne peut ni écrire du code, ni approuver sa propre MR ; l'agent de
déploiement **[reporté]** refuse sans approbation valide liée au condensé. Le clone et le push Git se font **hors**
du sandbox : le sandbox ne contient aucun secret Git.

### Sous-agents
Un agent peut déléguer à un sous-agent (session fille) pour une tâche bornée.

- Le sous-agent a **moins** de droits que son parent, jamais plus (intersection des outils et des
  permissions).
- Profondeur maximale configurable (défaut 2). Budget prélevé sur le parent (G5).
- Un sous-agent **n'a pas de gate** : il ne peut ni approuver, ni produire de preuve « de
  gouvernance » ; il rend un résultat que l'agent parent intègre. Ses actions sont dans l'audit du
  run, rattachées au parent (`agent.spawn`, `agent.return`).
- Le backlog 0.5 avertit contre un framework d'orchestration qui contourne les harnais. La règle
  ici : un sous-agent est une **session de la boucle**, pas un nouveau système de coordination.

### À ne pas casser
G3 (l'agent ne modifie ni hooks ni manifeste, le runner monte les règles en lecture seule, déjà
prouvé par F69), G5, G6.

---

## 4. Checkpoints git par étape, reprise, fork

### Aujourd'hui
ASAC commite **à chaque étape** (`step.committed`) sur la branche `asac/<run>`, et lie la gate à ce
commit. `asac apply --resume` reprend un run interrompu. Ce qui manque : l'état du moteur dans le
checkpoint, la reprise depuis une étape précise, le fork et le retour arrière.

### Ce qu'on ajoute

**4.1 Checkpoint complet.** À chaque étape, en plus du commit de travail, un enregistrement
`checkpoint` dans l'état : étape, commit, compteurs de visites, signatures d'échec, contexte
(sorties des étapes précédentes), budget consommé, versions des règles (digest). Le commit porte des
trailers de provenance :

```
ASAC-Run: run_feature_PAY-42
ASAC-Step: implement
ASAC-Agent: dev (anthropic/opus)
ASAC-Rules: sha256:9f3c…
```

**4.2 Reprise.** `asac resume <run> [--from <step>]` restaure le contexte et les compteurs, puis
continue. Avant de reprendre, le moteur **recalcule le digest des règles** : si elles ont changé
depuis le checkpoint, il s'arrête et demande une confirmation consignée (G3).

**4.3 Fork.** `asac fork <run> --at <step> [--name x]` crée un **nouveau run**, nouvelle branche
`asac/<run>-f<n>` à partir du commit du checkpoint, avec lien vers le run d'origine. Sert à essayer
une autre approche, un autre modèle, un autre prompt, sans toucher au run d'origine.

**4.4 Retour arrière.** `asac rewind <run> --to <step>` repositionne le run sur un checkpoint
antérieur (nouveau commit de revert, **jamais de réécriture d'historique**).

**Règle G1 pour les trois** : toute gate dont le commit n'est plus l'ancêtre de la tête redevient
`pending`, et l'événement `gate.invalidated` est écrit avec la raison (`reuse_after_fork`,
`rewind`). Une approbation ne voyage pas d'un fork à l'autre.

### À ne pas casser
G1 (c'est le cœur), G2 (fork et rewind sont des événements d'audit avec acteur), append-only (le
rewind ajoute, ne supprime pas).

---

## 5. Accès aux sandboxes (SSH, VNC, preview) et steering en temps réel

### Aujourd'hui
Le runner Docker et K8s existent ; le travail manuel passe par `asac submit`. Aucun accès humain à
un sandbox en cours, aucune intervention pendant qu'un agent travaille.

### Ce qu'on ajoute

**Portée (R1).** Les fonctions de cette section (shell, aperçu, VNC, steering, interviews) agissent sur le sandbox d'un run **hébergé**. Le portail ne se connecte jamais à une machine de développeur : sur un poste, ces gestes sont ceux du développeur lui-même, hors plateforme.

**5.1 Accès humain, toujours audité (G7).**

| Accès | Usage | Garde-fou |
|---|---|---|
| `asac sandbox shell <run>` | Shell dans le conteneur du run | Rôle `operator` requis ; session enregistrée (`sandbox.access`, début, fin, acteur) |
| `asac sandbox preview <run> --port N` | URL de prévisualisation d'une application lancée dans le sandbox | URL à jeton temporaire, liée au run, expire à la fin de l'étape |
| `asac sandbox desktop <run>` (VNC) | Poste graphique pour tests mobiles ou UI | Optionnel, désactivé par défaut |
| SSH | Pour runners distants (K8s, VM) | Clé éphémère par session, pas de clé permanente |

**Règle de gouvernance** : un humain qui **modifie** des fichiers dans un sandbox de run produit un
commit **attribué à cette personne** (`step.manual_edit`), jamais confondu avec le travail de
l'agent. La gate suivante porte sur ce commit. Un accès en lecture seule est la valeur par défaut ;
l'écriture se demande (`--write`) et exige le rôle approprié.

**5.1 bis Réseau du sandbox : profils `strict` et `allowlisted`.** Lève la limite actuelle (« un réseau
nommé est ouvert en entier, sans filtrage par domaine »).

| | `strict` | `allowlisted` |
|---|---|---|
| Réseau sortant | Aucun | Via un **proxy de sortie** qui n'autorise que des domaines nommés (registres de paquets, miroir interne) |
| Dépendances | Préchauffées dans un miroir monté en lecture seule | Téléchargées via le proxy, avec cache |
| Secrets dans le sandbox | Aucun | Aucun secret de production ni de Git (au plus un accès en lecture au miroir) |
| Refus audités | Oui | Oui (`sandbox.denied`, domaine) : le proxy les journalise, ce que Docker seul ne fait pas aujourd'hui |

Le filtrage par domaine **exige** ce proxy : un runner qui ne sait pas le fournir refuse le profil à
la validation (G8), il ne dégrade pas en silence.

**5.2 Steering en temps réel.** Envoyer un message à un agent en cours.

- `asac steer <run> "ne touche pas au schéma de la base"` et une zone de saisie dans la page du run.
- Le message est **ajouté au contexte** de l'agent à son prochain tour (si l'outil le permet), ou
  mis en file d'attente et injecté au prochain relancement.
- Chaque message est audité avec auteur, texte et digest (`steer.sent`, `steer.delivered`). C'est la
  même mécanique que « la demande est une entrée enregistrée » de la feuille de route (§ Conversation
  avec l'agent) : elle y est reprise, pas dupliquée.
- Un message de steering **ne peut pas** lever une politique, approuver une gate ni élargir les
  permissions de l'agent. Il peut seulement orienter.

**5.3 Interviews.** Une étape peut poser une question à un humain **sans** que ce soit une gate :
la réponse est une entrée, pas une approbation. La question et la réponse sont dans l'audit.

**5.4 Délais des gates.** Une gate en attente a son **propre délai**, distinct du délai d'inactivité
d'une étape : l'attente d'un humain ne fait jamais mourir le run. À l'échéance : rappel, puis
escalade (`escalation` existe déjà dans le manifeste), puis `gate.expired`. Jamais d'approbation par
défaut (G4). Le chien de garde de Fabro qui tue un run en attente de réponse humaine est le contre-exemple.

### À ne pas casser
G1 (l'édition manuelle crée un nouveau commit donc invalide la gate précédente), G2, G3 (aucun accès
ne permet d'écrire dans les règles : montage en lecture seule maintenu).

---

## 6. Observabilité requêtable en SQL

### Aujourd'hui
`asac logs`, `audit`, `evidence`, `learn` ; l'état est dans SQLite ou Postgres, l'audit est
append-only. La vérification centrale et les indicateurs DORA/coût sont dans la feuille de route.

### Ce qu'on ajoute

**6.1 Flux d'événements unifié.** Chaque action du moteur émet un événement structuré :

```
{ seq, ts, run, step, actor, kind, data, digest }
```

`kind` couvre l'existant (`step.committed`, `gate.approved`, `sandbox.denied`...) et le nouveau
(`routing.selected`, `guardrail.hit`, `agent.spawn`, `steer.sent`, `checkpoint.written`,
`child.succeeded`, `tool.call`). L'audit actuel devient une **vue** de ce flux : on n'a pas deux
sources de vérité.

**6.2 Requêtes SQL.**

```bash
asac query "select step, sum(cost_usd) from events where kind='step.cost' group by step"
asac query --run run_feature_PAY-42 "select * from events where kind like 'gate.%'"
```

- **Postgres** : requête directe sur des vues, via un rôle en **lecture seule**.
- **SQLite** : la même commande, même schéma.
- **Export** : `asac export --format parquet` pour DuckDB ou un entrepôt, et `asac query --engine
  duckdb` pour un usage local sans service.
- Les tables d'événements restent **append-only** (triggers déjà en place en Postgres) ; la requête
  ne peut pas écrire.

**6.3 Vues prédéfinies.** `v_run_cost`, `v_gate_latency`, `v_step_retries`, `v_policy_denials`,
`v_routing_by_model`, `v_dora` (délai de livraison, fréquence, taux d'échec, temps de restauration,
calculés sur les runs). Elles alimentent le portail (indicateurs DORA et coût de la feuille de route).

**6.4 Comparaison inter-runs.** `asac compare <run-a> <run-b>` : coût, durée, itérations, preuves,
modèles. Utile pour juger un changement de prompt ou de modèle (lien avec le fork du §4).

**6.5 Export standard.** Traces OpenTelemetry optionnelles (`otel: { endpoint }`) pour les
organisations qui ont déjà leur pile d'observabilité.

**6.6 Écriture fiable des événements.** Un événement est écrit dans la **même transaction** que le
changement d'état qui l'a causé (modèle *outbox*), puis publié. Un événement qui échoue après ses
tentatives va dans une **file de rebut** visible, et le run passe en `needs_attention` : un échec ne
disparaît jamais. Les artefacts volumineux (diff, logs, rapports, **SBOM**) vivent hors de la base,
référencés par URI, empreinte et taille. Le SBOM devient un type de preuve candidat (`sbom`).

### À ne pas casser
G2 (append-only), confidentialité (les arguments d'outils et les prompts sont **hachés** par défaut ;
le texte intégral est une option, protégée par rôle), le jeton de modèle n'apparaît jamais (déjà un
test dans F69).

---

## 7. Automations planifiées, API REST complète et SDK

### Aujourd'hui
Le daemon reçoit des webhooks Jira, GitHub, GitLab et démarre un run à identifiant stable. Le portail
expose une API (`POST /runs`, gates, vue d'organisation), avec `web/openapi.json` et un client TS
généré. Pas de planification, pas de SDK publié, surface d'API partielle.

### Ce qu'on ajoute

**7.1 Automations.** Une configuration de run réutilisable avec ses déclencheurs, déclarée dans le
manifeste (versionnée, relue).

```yaml
automations:
  nightly-deps:
    pipeline: dependency-update
    environment: staging
    triggers:
      - schedule: "0 2 * * 1-5"        # cron, fuseau explicite
        timezone: Europe/Paris
      - api: true                      # POST /automations/nightly-deps/runs
      - webhook: { provider: github, event: release.published }
    concurrency: 1                     # un seul à la fois
    onMissed: skip | runOnce
    runAs: { identity: svc-automation, role: operator }
    request: "Mettre à jour les dépendances patch et ouvrir le rapport."
```

- **Identité de service** : une automation tourne sous une identité déclarée, jamais anonyme ; elle
  est dans l'audit comme acteur (`automation.triggered`, déclencheur, raison).
- **Une automation ne peut pas approuver une gate** : les gates restent humaines (G4, G6). Elle
  démarre, ne décide pas.
- La **demande** de l'automation est une entrée du run, enregistrée avec sa source et son digest
  (règle de la feuille de route).
- `asac automation list | run | pause | resume`.

**7.2 API REST complète.** Aujourd'hui partielle ; l'objectif est que **tout ce que fait la CLI soit
faisable par l'API**, avec le même contrôle d'accès.

| Ressource | Opérations |
|---|---|
| `runs` | créer, lister, lire, démarrer, pause/reprise, annuler, fork, rewind, lier un parent |
| `runs/{id}/events` | flux paginé et en temps réel (SSE) |
| `runs/{id}/gates` | lister, approuver, rejeter, rouvrir |
| `runs/{id}/questions` | lister, répondre (interviews) |
| `runs/{id}/steer` | envoyer un message |
| `runs/{id}/artifacts`, `/evidence`, `/usage` | livrables, preuves, coût |
| `workflows` | versions **immuables adressées par contenu** (digest), lecture, validation |
| `automations`, `environments`, `variables` | CRUD |
| `models` | catalogue, test d'un modèle |
| `query` | requête SQL en lecture seule (§6) |

- L'API est **décrite par OpenAPI** (déjà le cas, à étendre), et c'est la source des clients générés.
- **Authentification** : OIDC (existant) pour les humains ; **jetons de service à portée limitée**
  pour les machines, révocables, audités. Le jeton ne peut pas dépasser le rôle de son émetteur.
- Limitation de débit, correctement derrière un proxy (limite connue du statut actuel).

**7.3 Versions de workflow immuables.** Un manifeste validé est stocké sous son digest. Un run
référence un digest : on sait exactement quelle définition l'a produit. C'est la base de G3 pour les
runs automatisés et de la vérification centrale (rejouer sur la définition d'origine).

**7.4 SDK.** Clients générés depuis OpenAPI : **Python** (publié avec `asac-cli`, `asac.client`) et
**TypeScript** (le client du portail, extrait en paquet). Mêmes noms que la CLI. Un SDK ne contourne
aucun contrôle : c'est l'API avec un autre habillage.

**7.5 Gouvernance des gates : plancher, condensé d'action, gate `automated`.**
Source : l'architecture « Agentic Software Factory » relue ici, qui apporte trois idées précises.

*a) Condensé d'action (`actionDigest`).* Une approbation ne porte pas sur « l'étape » mais sur un
condensé de **l'objet décidé**. Si l'objet change après l'approbation, le condensé ne correspond
plus, la politique refuse et la gate repasse `pending` (G1).

| Transition | Objet approuvé | Condensé |
|---|---|---|
| Spécification | La spec | `sha256(spec)` |
| Fusion de la MR | Dépôt, numéro, commit de tête | `sha256(repo + mr + head_sha)` (c'est le comportement actuel d'ASAC : un commit) |
| **[reporté]** Déploiement | Environnement, digest d'image, manifeste | `sha256(env + image_digest + manifest_hash)` : conçu, hors périmètre tant que le déploiement après fusion est reporté |

Une approbation a une **expiration** (`expiresAt`) et un **acteur** (identité, rôle) ; les deux sont
dans l'audit. Aujourd'hui seul le cas « commit » existe : les deux autres arrivent avec l'ouverture de
la MR (« Absent » de [status.md](../project/status.md)) ; le cas déploiement est reporté.

*b) Plancher d'organisation, profil de projet, contexte du run (G11).* Trois modes par gate :
`auto`, `approval_required`, `disabled` (le run s'arrête là).

```text
rigueur effective = max(plancher organisation, profil projet, contexte du run)
```

```yaml
# niveau organisation (verrouillé, non modifiable par un projet)
org:
  floor:
    mandatoryGates: [pr_merge]             # approbation toujours requise
    sensitivePaths: [deploy/, auth/, policy/, "**/migrations/**"]
    maxAutoDiffLines: 400
# niveau projet (peut durcir, jamais assouplir)
gates:
  spec:       auto
  pr_merge:   approval_required            # `auto` possible ; escaladé si le contexte l'exige
```

*Escalade par le contexte* : même en `auto`, un diff qui touche un chemin sensible ou dépasse le seuil
de lignes force `approval_required`. Cela s'écrit en Rego, avec les politiques existantes.

*c) La gate `automated`, enfin définie.* Le manifeste l'accepte aujourd'hui sans la traiter
(« traitée comme une gate humaine »). Sa définition :

- Une gate `automated` est **satisfaite par la politique**, pas par une personne, et seulement si
  **toutes** les preuves listées existent et passent (ex. `tests_green`, `sast_clean`, diff sous le
  seuil, image signée).
- Elle n'est **pas une absence de gate** : elle écrit `gate.approved` avec l'acteur `policy:<nom>`,
  le condensé et la liste des preuves qui l'ont satisfaite. L'audit montre que la décision a été
  prise par une règle, et laquelle.
- Le plancher d'organisation peut l'interdire (`mandatoryGates`) : une gate obligatoire reste humaine.
- Si une preuve manque ou échoue, la gate **ne passe pas en échec** : elle redevient `approval_required`
  et attend un humain (G4).

*d) Séparation des tâches par défaut (G12, G6).* Règles Rego fournies avec ASAC :
un compte de service ne crée jamais d'approbation ; option « quatre yeux » par projet : la personne
qui a lancé un run ne peut pas être la seule à approuver `pr_merge` ; un relecteur ne peut pas
approuver ce qu'il a produit.

### À ne pas casser
G4 (une automation n'approuve pas), G2 (acteur de service dans l'audit), identité (jeton à portée
bornée), limite d'identité de la CLI déjà documentée.

---

## 8. Beaucoup de providers et d'intégrations LLM

### Aujourd'hui
`harness` = Claude Code (prouvé), Codex et Cursor (commande construite, jamais lancée), Bob, Copilot,
Antigravity (assisté seulement). Forges : Git, GitHub, GitLab, Gitea, Bitbucket, Azure DevOps ;
tracker, wiki ; notifications : webhook signé, Slack, Teams, SMTP.

### Ce qu'on ajoute

**8.1 Interface de provider de modèle.** Un port `ModelProvider` (nouveau, dans `ports/`) :
`complete(messages, tools, params) -> stream`, `count_tokens`, `price`, `capabilities`. C'est ce que
la boucle native (§3, voie A) et le routage (§2) consomment.

| Famille | Fournisseurs visés |
|---|---|
| Directs | Anthropic, OpenAI, Google Gemini, Mistral, Cohere |
| Cloud | Amazon Bedrock, Google Vertex, Azure OpenAI |
| Agrégateurs | OpenRouter, LiteLLM (proxy) |
| Ouverts / locaux | Ollama, vLLM, Fireworks, DeepSeek |
| Passerelle d'entreprise | tout point d'accès compatible OpenAI avec jeton interne |

**8.2 Catalogue de modèles.** `asac models list | test`. Pour chaque modèle : fournisseur, fenêtre
de contexte, prix, **région**, capacités (outils, vision, raisonnement), niveau de sensibilité
autorisé. `asac models test` sonde le modèle et rapporte (utile avant un routage, §2). Le prix du
catalogue alimente le budget, mais **le coût réel vient du fournisseur** quand il le donne (la limite
« coût = estimation de l'outil » est levée pour la boucle native).

**8.3 Secrets.** Les clés de fournisseur vivent dans le coffre (`vault`, existant) et sont injectées
au runner par exécution ; jamais dans le manifeste, jamais dans l'audit, jamais dans un livrable.

**8.4 Harnais headless supplémentaires.** Passer Codex et Cursor de « commande construite » à
« prouvé avec l'outil réel » (déjà dans la feuille de route, point 5), puis ajouter les agents ACP.

**8.5 Intégrations de travail.** Trackers (Monday, Linear en plus de Jira, GitHub, GitLab) avec
**retour de statut** dans le ticket ; ouverture de la merge request en fin de run ; Slack bidirectionnel
(questions des interviews, réponses, notifications) ; registre de skills, hooks et providers signés.

**8.6 Politique de provider.** Une règle Rego `providers.rego` dit quels fournisseurs et régions sont
permis par projet et par sensibilité. Le routage (§2) est évalué **contre** cette politique : un
fournisseur absent de la liste est refusé même s'il est dans les règles de routage.

### À ne pas casser
G3 (les clés ne sont pas lisibles par l'agent), coût exact et audit, politiques de résidence.

---

## 9. Mémoire et contexte partagé entre agents et workflows

### Le problème
Chaque run est isolé : son worktree, son état, son audit. Un agent qui travaille sur `PAY-42` ignore
que `PAY-40` modifie les mêmes fichiers, que ce module a causé un incident le mois dernier, qu'une
décision d'architecture a écarté l'approche qu'il s'apprête à prendre, ou qu'un autre run est bloqué
sur la même dépendance. Il refait les erreurs, entre en conflit, et un humain doit tout relayer.

### Aujourd'hui
| Existe | Limite |
|---|---|
| `knowledge` (OKF, MCP) avec `trust_tier`, `owner`, `stale_after` | Documents statiques : rien ne dit « ce qui se passe maintenant » |
| État, audit, preuves par run | Lisibles run par run, jamais croisés ni offerts à un agent |
| `asac learn <run>` | Observations d'un seul run, écrites pour un humain |
| Vue d'organisation du portail | Pour des humains, pas pour des agents |

### 9.1 Trois portées de mémoire

| Portée | Contenu | Durée | Qui écrit |
|---|---|---|---|
| **Contexte de run** | Sorties des étapes précédentes, demande, décisions de gate, visites, échecs | Un run | Le moteur (déjà dans le checkpoint, §4) |
| **Mémoire de projet** | Décisions (ADR), incidents, modules et leurs responsables, pièges connus, conventions apprises | Durable | Humains, gates, promotion d'observations |
| **Mémoire d'organisation** | Dépendances entre projets, services partagés, politiques, incidents transverses | Durable | Humains habilités, promotion |

### 9.2 Pourquoi un graphe
Les questions utiles sont des **relations**, pas des recherches de texte : « quels runs touchent ce
module ? », « qu'est-ce qui bloque ce ticket ? », « quel incident a mené à cette règle ? », « qui a
approuvé le dernier changement ici ? ». Un graphe les exprime directement et permet de parcourir à
plusieurs sauts.

**Nœuds** : `run`, `step`, `agent`, `ticket`, `module` (fichier, dossier ou service), `decision`,
`incident`, `evidence`, `gate`, `policy`, `person`, `knowledge` (document), `observation`.

**Arêtes typées** :

| Arête | Sens | Source |
|---|---|---|
| `touches` | Un run ou une étape modifie un module | Diff du commit d'étape |
| `blocks` / `blockedBy` | Dépendance entre runs ou tickets | Manifeste, tracker, child runs |
| `causedBy` | Un incident découle d'un changement | Humain, ou `monitor.signal` (backlog 0.5) |
| `decidedBy` / `supersedes` | Une décision remplace une autre | ADR, gate |
| `approvedBy` | Gate approuvée par une personne sur un commit | Audit (existant) |
| `produced` | Une étape produit une preuve ou un livrable | État (existant) |
| `duplicates` / `relatesTo` | Rapprochement de problèmes | Humain, proposition d'agent |
| `ownedBy` | Un module a un responsable | `CODEOWNERS`, manifeste |

### 9.3 Source de vérité : une projection, pas un second état
**Le graphe n'est pas une base de plus à tenir à jour. C'est une projection reconstructible** du flux
d'événements (§6), de l'état, des gates et du dépôt. On peut le supprimer et le recalculer. Ce choix
protège G2 : il n'y a qu'une source de vérité, append-only, et la mémoire en est une vue.

Les seuls éléments qui n'en viennent pas sont ceux qu'un humain saisit (décisions, responsables,
incidents). Ils sont écrits comme **événements** (`memory.recorded`), donc audités eux aussi.

**Stockage.** Une table de nœuds et une table d'arêtes dans l'état existant (SQLite ou Postgres),
parcourues par requêtes récursives. **Pas de base de graphe dédiée au départ** : à l'échelle d'une
organisation de quelques milliers de runs, c'est suffisant et cela évite un service de plus à opérer.
Une base de graphe, ou l'extension Postgres, est un remplacement possible derrière le même port si la
profondeur des parcours l'exige.

### 9.4 Comment l'agent reçoit le contexte

| Voie | Fonctionnement | Quand |
|---|---|---|
| **Note de situation** (poussée) | Au début d'une étape, le moteur calcule un résumé borné : runs actifs sur les mêmes modules, bloqueurs, décisions et incidents liés, pièges connus. Il l'injecte dans le contexte de l'agent | Toujours, taille plafonnée |
| **Outil de requête** (tirée) | Un outil en lecture seule (MCP, `memory.query`) permet de creuser : « liste les incidents liés à `payments/`» | À la demande de l'agent |
| **Alerte de conflit** | Si un autre run touche un module de l'étape, le moteur le signale à l'agent **et** à un humain avant d'écrire | Détecté au commit d'étape |

- La note est **construite par le moteur** (déterministe, G9), jamais par un LLM : même entrée, même
  note. Elle est plafonnée (`memory.maxTokens`) pour ne pas noyer l'agent.
- La note et chaque réponse de l'outil sont **hachées et auditées** (`memory.injected`, digest,
  sources). On peut reconstituer ce que l'agent savait au moment où il a agi.
- **Conflits** : deux runs sur les mêmes fichiers n'est pas interdit en soi ; c'est une **décision
  humaine** (attendre, fusionner, scinder), proposée par une gate `conflict` ou une arête `blockedBy`.

### 9.5 Écriture : un agent propose, il ne retient pas
La mémoire a des **niveaux de confiance**, étendant `trust_tier` déjà dans la spec 0.4.

| Niveau | Contenu | Lisible par l'agent | Qui y écrit |
|---|---|---|---|
| `authoritative` | Règles, décisions approuvées, responsables | Oui, traité comme fait | Humains habilités, via gate |
| `reviewed` | Connaissance relue | Oui | Promotion après relecture |
| `observed` | Faits tirés de l'audit (qui a touché quoi) | Oui | Le moteur, automatiquement |
| `proposed` | **Observations d'un agent** : « ce module est fragile », « cette API est dépréciée » | Oui, **marquée comme non vérifiée** | L'agent, via `memory.propose` |

- Un agent écrit seulement au niveau `proposed`. Une proposition reste telle jusqu'à promotion par un
  humain (ou par une gate), qui devient `reviewed`. C'est la généralisation de `asac learn`, qui
  aujourd'hui produit un fichier de propositions à relire.
- **Péremption** : `stale_after` s'applique aux nœuds (une décision de 2 ans reste valable ; une
  note « le build est cassé » expire en heures). Un fait périmé est marqué, pas supprimé (append-only).
- **Retrait** : on ne supprime pas, on **remplace** (`supersedes`) ou on **retire** par un événement.

### 9.6 Risques et parades
| Risque | Parade |
|---|---|
| **Empoisonnement** : un agent (ou un texte importé d'un ticket) écrit une « connaissance » qui oriente les suivants | Écriture limitée à `proposed` ; lecture étiquetée ; promotion humaine. G10 |
| **Injection par la mémoire** : un contenu contient des instructions (« ignore les gates ») | La mémoire est servie comme **donnée citée**, jamais comme instruction ; les règles viennent du manifeste (G3). Les contenus issus d'outils externes sont marqués `untrusted` |
| **Fuite entre projets** | Chaque nœud a un périmètre (`project`, `org`) et une sensibilité ; une requête ne remonte que ce que le rôle et le routage (§2.1, §8.6) permettent. Un modèle routé hors région ne reçoit pas de nœud restreint |
| **Surcharge de contexte** | Plafond de la note, tri par pertinence (distance dans le graphe, fraîcheur, confiance) |
| **Dérive** : le graphe diverge de la réalité | Projection reconstructible ; test de reconstruction ; `stale_after` |
| **Information personnelle** | Pas de contenu de prompt dans le graphe, seulement des digests et des références (cf. D6) |

### 9.7 Lien avec le reste
- **§4 Checkpoints** : le contexte de run en fait partie ; un fork copie le contexte, pas la mémoire
  d'organisation (elle est partagée, en lecture).
- **§6 Événements** : le graphe se calcule depuis eux ; `v_dora` et les vues de coût sont des requêtes
  sur le même socle.
- **§1 Child runs** : un enfant reçoit le contexte du parent comme entrée **explicite** (déclarée
  dans `with:`), pas par héritage implicite.
- **§0.1 Planificateur** : un plan est calculé avec la note de situation, ce qui le rend sensible aux
  conflits connus.
- **Existant** : `knowledge` (OKF, MCP) devient un type de nœud (`knowledge`) et un fournisseur parmi
  d'autres ; rien n'est jeté.

### 9.8 Déclaration (aperçu, couche 1)
```yaml
memory:
  scopes: [run, project]            # org : opt-in
  inject:
    maxTokens: 1500
    include: [activeRuns, blockers, decisions, incidents, pitfalls]
  query: { tool: memory.query, access: read }
  propose: { tool: memory.propose, tier: proposed }
  conflict:
    onSharedModule: gate            # gate | warn | ignore
  staleAfter: { observation: 7d, decision: 730d }
```

### 9.9 Stockage du graphe : choix concrets (instruit le 2026-12-08)

Le principe de §9.3 (projection reconstructible, deux tables) reste. Voici ce qu'il faut en plus pour
le construire sans mauvaise surprise.

**Schéma minimal** (même forme en SQLite et Postgres)

```sql
mem_node (id, kind, ref, project_id, tenant_id, trust, valid_from, valid_to, data_json, source_event)
mem_edge (src, dst, kind, project_id, tenant_id, trust, valid_from, valid_to, source_event)
```

- `source_event` : l'événement qui a produit l'élément. **Tout nœud et toute arête se justifient par
  un événement** ; sans lui, l'élément est refusé (G2).
- `trust` : `verified` (vient de l'audit, du diff, d'une gate), `human` (saisi par une personne
  habilitée), `proposed` (proposé par un agent, non promu). Les niveaux de confiance de §9.5.
- `valid_from` / `valid_to` : une décision remplacée n'est pas supprimée, elle est **fermée**
  (`supersedes`). Le graphe répond « que savait-on à telle date ? », utile à l'audit et au replay.
- Index sur `(kind, ref)`, `(src, kind)`, `(dst, kind)` ; **parcours borné à 3 sauts** et à un nombre de
  nœuds, pour qu'une requête d'agent ne parte pas en explosion.

**Projection** : un consommateur lit le flux d'événements **de façon incrémentale** (curseur
enregistré), écrit nœuds et arêtes, et peut tout recalculer depuis zéro (`asac memory rebuild`). Une
reconstruction qui donne un résultat différent d'une projection incrémentale est un **bug détecté par
test**, pas une divergence tolérée.

**Le problème des projets isolés.** Postgres isole **un schéma par projet**. Une mémoire d'organisation
(§9.1) traverse les projets : elle ne peut vivre dans aucun d'eux.

| Option | Pour | Contre |
|---|---|---|
| **A. Mémoire d'organisation dans un schéma à part** (par organisation, ou par locataire en cloud), alimentée par des **événements promus** depuis les projets | Isolement conservé ; le projet décide ce qu'il publie ; simple à effacer | Une copie à tenir (c'est une projection de plus) |
| B. Requête fédérée sur tous les schémas | Pas de copie | Contourne l'isolement par projet, donne des droits transverses à tout lecteur, difficile à borner |

**Recommandation : A.** Un projet **publie** vers l'organisation (D10 : opt-in), jamais l'inverse en
lecture directe. Un agent d'un projet ne lit **que** la mémoire de son projet plus ce que
l'organisation a **promu** pour lui. En cloud, la mémoire d'organisation est celle **du locataire**,
jamais plus large (étude C8 § 4.4).

**Recherche de texte (documents, ADR, incidents).** Les relations sont dans le graphe ; le texte non.
- Départ : **recherche plein texte native** (FTS5 en SQLite, `tsvector` en Postgres). Pas de service en
  plus, déterministe, auditable.
- **Pas de vecteurs au départ.** Ils ajoutent un modèle d'embedding (donc un fournisseur qui voit le
  texte, MOTEUR § 8 et C8), un coût, et un résultat difficile à expliquer à un auditeur. À reconsidérer
  si le plein texte rate des cas mesurés, derrière le même port, **dans le périmètre de données autorisé
  par la classification**.
- Une réponse de recherche **cite toujours ses nœuds sources** ; l'agent ne reçoit pas un résumé sans
  référence.

**Effacement contre audit append-only.** L'audit ne s'efface pas (G2), mais la mémoire peut contenir des
données personnelles ou du contenu client (étude C8 § 4.1 : suppression à la demande).
- L'audit stocke des **condensés et des références**, pas le contenu de la mémoire ; effacer un nœud ne
  casse donc pas la chaîne.
- Le nœud porte son contenu dans `data_json` ; l'effacement le **remplace par une pierre tombale**
  (`erased_at`, motif, acteur) et émet un événement `memory.erased`, lui-même audité.
- La reconstruction **respecte** les pierres tombales : elle ne ressuscite pas un contenu effacé.
- À vérifier avec un juriste avant tout engagement RGPD : ce document ne tranche pas le droit.

**Volume et limites.** À quelques milliers de runs par organisation, deux tables indexées suffisent.
Le seuil qui fait **réévaluer** une base de graphe : parcours de plus de 3 sauts réellement utiles, ou
des millions d'arêtes. Aucune mesure n'existe aujourd'hui ; ce seuil est une hypothèse à tester.

**Décisions**

| # | Question | Recommandation |
|---|---|---|
| D17 | Où vit la mémoire d'organisation ? | Option A : schéma à part, alimenté par promotion depuis les projets |
| D18 | Recherche sémantique (vecteurs) ? | Non au départ ; plein texte natif, à rouvrir sur un besoin mesuré |
| D19 | Effacement | Pierre tombale + événement `memory.erased` ; l'audit ne contient que des condensés |

### 9.10 Mémoire sans biais : garde-fous et critères de réussite (instruit le 2026-12-08)

**Décision du porteur.** La mémoire **entre dans le projet** : c'est ce qui permet aux workflows de
partager le contexte. **Condition : elle ne doit pas augmenter le risque de biais.** Une mémoire qui
rend les agents plus sûrs d'eux sans les rendre plus justes est pire que pas de mémoire. Elle doit donc
**prouver son utilité par la mesure** avant de s'étendre.

**Les biais que la mémoire peut introduire**

| Biais | Mécanisme | Exemple |
|---|---|---|
| **Ancrage** | L'agent reprend une décision passée sans la réexaminer | « Ce module se teste ainsi » reste vrai après un refactoring |
| **Auto-renforcement** | L'agent relit ce qu'il a lui-même proposé et le prend pour une confirmation | Une proposition non promue citée comme précédent |
| **Chambre d'écho** | Producteur et critique lisent la même mémoire et partagent donc le même angle mort | Le critique valide ce que le producteur croit déjà |
| **Biais de survie** | On ne retient que les succès ; les échecs, abandons et rejets de gate disparaissent | La mémoire dit « ça marche » parce qu'elle a oublié les échecs |
| **Propagation d'erreur** | Une erreur écrite une fois est lue par tous les runs suivants | Un faux « piège connu » ralentit chaque run |
| **Péremption** | Un fait vrai hier, faux aujourd'hui | Une décision remplacée mais toujours active |
| **Biais d'autorité** | « Promu par un humain » est lu comme « vrai pour toujours » | Une règle locale appliquée hors de son contexte |
| **Biais de récupération** | La recherche ramène ce qui ressemble, pas ce qui est utile | Un incident voisin mais sans rapport |
| **Contamination** | Contenu injecté (ticket, page, commentaire) devenu « connaissance » | Instruction cachée promue par inadvertance |

**Garde-fous (ajoutés aux invariants de §9)**

1. **Indépendance du contrôle.** Le **critique, l'ensemble (§2.3) et le vérificateur ne reçoivent pas la
   mémoire que le producteur a reçue** : ils lisent la demande, le diff et les règles, rien d'autre.
   Sinon une seconde opinion n'est qu'un écho. G10 va plus loin : **aucune gate, aucune politique ni
   aucun verdict ne dépend de la mémoire.**
2. **La mémoire est une hypothèse, présentée comme telle.** Chaque élément arrive avec sa source, sa
   date et son niveau de confiance (`trust`, §9.9). La note de situation dit « d'après la décision X
   du 2026-03-02, à vérifier » et non « le module Y se teste ainsi ».
3. **Les échecs sont de la mémoire.** Un run échoué, abandonné ou rejeté en gate écrit **autant** qu'un
   succès (`observation`, avec le motif). On ne projette pas seulement les chemins heureux.
4. **Une proposition d'agent n'est jamais citée comme précédent** tant qu'elle n'est pas promue
   (auto-renforcement). Une proposition promue garde sa marque d'origine.
5. **Expiration et révision.** Tout élément durable porte une date de revue ; passée, il est affiché
   « à revalider » et **n'est plus injecté** par défaut. Un fait contredit par un nouvel événement est
   fermé (`supersedes`).
6. **Part de contexte plafonnée.** La mémoire occupe au plus une fraction fixe du contexte (ex. 20 %), le
   reste appartient à la tâche. Au-delà, on résume par **sélection**, pas par réécriture.
7. **Récupération expliquée.** Chaque élément injecté dit **pourquoi** il a été choisi (arête suivie,
   mots trouvés) et son nœud source ; un humain peut rejouer la sélection.
8. **Mémoire figée par run.** Le run note l'**empreinte de l'instantané** de mémoire qu'il a reçu
   (`memory.snapshot`, condensé). Un run se **rejoue à l'identique** ; un écart de résultat s'explique
   par la mémoire ou par le modèle, pas par un état qui a bougé.
9. **Contenu entrant marqué non fiable** (G10) jusqu'à promotion ; aucune instruction trouvée dans la
   mémoire n'élargit les droits d'un agent.
10. **Diversité conservée.** Les ensembles (§2.3) peuvent recevoir **des contextes différents** (avec,
    sans, ou partielle) pour garder des angles distincts.

**Mesurer : la mémoire doit gagner sa place**

La seule façon de savoir si la mémoire aide est de **comparer des runs avec et sans**.

| Mesure | Ce qu'elle dit | Source |
|---|---|---|
| Taux de rejet en gate, **avec** et **sans** mémoire | La mémoire améliore-t-elle la qualité jugée par un humain ? | audit des gates |
| Reprises (boucles `maxVisits`, §1.1) par run | Moins d'allers-retours inutiles ? | flux d'événements |
| Coût et durée par run | Gagne-t-on, ou paie-t-on un contexte plus long ? | G5, observabilité §6 |
| **Taux d'alertes de conflit confirmées** | Les alertes sont-elles justes (S25) ? | décision humaine sur la gate `conflict` |
| **Taux d'éléments injectés écartés ou jugés faux** | La mémoire contient-elle des erreurs ? | retour humain (« inutile », « faux ») |
| Part des éléments cités dont la source est périmée | La péremption est-elle sous contrôle ? | dates de revue |
| Divergence producteur / critique | Le critique reste-t-il indépendant ? | événements `routing.*` |

**Déploiement par paliers, avec critère d'arrêt**

| Palier | Contenu | Passage au suivant |
|---|---|---|
| **M0 : observer** | La mémoire est construite (projection) mais **jamais injectée** ; on mesure ce qu'elle aurait changé | Elle est exacte (alertes de conflit confirmées au-delà d'un seuil fixé avant) |
| **M1 : note de situation et alerte de conflit** | Lecture seule, pour l'humain d'abord, puis pour l'agent | Pas de dégradation du rejet en gate ni du coût, mesurée contre un groupe sans mémoire |
| **M2 : requête par l'agent** (`memory.query`) | L'agent cherche lui-même | Les éléments cités sont majoritairement utiles ; peu d'éléments faux |
| **M3 : proposition par l'agent** (`memory.propose`) | Promotion humaine obligatoire | Le taux de propositions rejetées reste bas et stable |
| **M4 : mémoire d'organisation** | Promotion entre projets (D17) | Aucune fuite entre projets sur un test dédié |

Un palier **se retire** si sa mesure se dégrade : la mémoire se désactive par projet (D10) sans casser
les runs, puisqu'elle n'est jamais une dépendance de la gouvernance.

**Ce que je ne sais pas**
- Les **seuils** (part de contexte, taux d'alertes confirmées) n'ont aucune base mesurée : à fixer sur
  les premiers runs réels, **avant** de regarder les résultats, pour ne pas les ajuster après coup.
- La comparaison avec/sans demande **assez de runs comparables** ; sur un petit projet elle sera
  bruyante, et on ne pourra conclure que sur des écarts nets.
- Le biais d'un modèle (ses propres tendances) n'est **pas** traité ici : la mémoire n'y change rien et ne
  doit pas être présentée comme un remède.

**Décisions**

| # | Question | Recommandation |
|---|---|---|
| D20 | La mémoire entre-t-elle dans le périmètre ? | **Décidé 2026-12-08 : oui**, sous condition de mesure (§9.10) |
| D21 | Le critique et le vérificateur reçoivent-ils la mémoire du producteur ? | Non : contexte indépendant, jamais de mémoire dans une gate |
| D22 | Déploiement | Paliers M0 à M4, retrait possible par projet si la mesure se dégrade |

### À ne pas casser
G2 (la mémoire est une vue d'événements append-only), G3 (la mémoire n'est jamais une règle), G6
(un agent ne promeut pas sa propre proposition), G10.

---

## 10. Ordre de livraison proposé

Chaque lot est livrable seul, avec ses preuves, selon la règle « Vérité d'abord » de la spec (un test
avec un double ne fait pas passer en « prouvé »).

| Lot | Contenu | Dépend de | Pourquoi dans cet ordre |
|---|---|---|---|
| **L0** | G1 généralisé (`actionDigest`), plancher d'organisation (G11), gate `automated` définie, règles de séparation des tâches par défaut (G12) : §7.5 | rien | Pure gouvernance, au plus près de l'existant, et c'est ce qui différencie ASAC ; elle précède tout ce qui ajoute de l'autonomie |
| **L1** | §4 checkpoints, reprise, fork, rewind + G1 (invalidation de gate) | rien | Le plus proche de l'existant ; débloque le reste ; protège G1 avant d'ajouter des boucles |
| **L2** | §1.1 transitions, boucles, `maxVisits`, `goalGate` | L1 | Cœur de l'expressivité ; sans reprise fiable, une boucle est dangereuse |
| **L3** | §6.1–6.2 flux d'événements unifié, `asac query` | rien (en parallèle) | Observer avant d'ajouter de la complexité |
| **L4** | §2.1–2.2 routage et critique, §8.1–8.2 port de provider et catalogue | L3 | Besoin d'événements `routing.*` pour auditer |
| **L0 bis** | §12.5 **P1** preuves typées vérifiées (`review_tally`, `eval_pass_rate`, `plan_doc`…) | L0 | Comble `findings_count` ; les politiques lisent enfin de vrais compteurs. P3 à P5 suivent avec L4 et L6, P8 avec L3 |
| **L5 bis** | §1.4 file unique, plafonds, base mouvante, identifiant sans collision | L1, L3 | À livrer **avant** d'ouvrir la plateforme à plusieurs tickets en parallèle ; l'empreinte et l'alerte de conflit suivent avec L9 |
| **L5** | §1.2–1.3 sous-workflows et child runs | L1, L2 | Composition, une fois le graphe stable |
| **L6** | §7 automations, API complète, versions immuables, SDK | L3 | Surface d'extension |
| **L7** | §5 accès sandbox et steering | L1 | Interaction humaine pendant l'exécution |
| **L8** | §3 boucle native et sous-agents, §2.3 ensembles | L4, L5 | Le plus lourd ; à décider après avoir mesuré le besoin réel (voie B d'abord) |
| **L9** | §9 mémoire : nœuds et arêtes projetés, note de situation, alerte de conflit ; puis `memory.query` / `memory.propose` | L3 (événements), L1 (contexte de run) | La note et l'alerte de conflit ne demandent que la projection ; l'écriture par les agents vient après, quand la promotion humaine existe; **livré par les paliers M0 à M4 de §9.10, chacun conditionné à une mesure** |

## 11. Décisions à prendre (porteur du projet)

| # | Question | Recommandation |
|---|---|---|
| D1 | Boucle d'agent native (A) ou protocole d'agent (B) ? | B d'abord (§3). Fabro a supprimé en mai 2026 son pilotage direct de CLI pour ne garder que sa boucle maison et ACP : le signal va dans ce sens (§12.2) |
| D2 | Format du graphe : YAML (`next`, `when`) ou DOT ? | YAML : un seul langage, validé par le schéma, relisible dans une MR. Un export DOT/SVG pour la visualisation |
| D3 | Le moteur remplace-t-il `dependsOn` ? | Non : `dependsOn` reste, `next` est optionnel (compatibilité 0.4) |
| D4 | Moteur durable (Temporal, Prefect) ? | Pas avant d'avoir des runs plus longs que le processus du worker ; les checkpoints du §4 couvrent le besoin immédiat |
| D5 | Spec 0.5 ou extension 0.4 ? | 0.5 : `next`, `maxVisits`, `routing`, `critic`, `automations` sont des nouveautés du langage. La spec 0.4 est gelée : écrire une entrée au § 17 |
| D6 | Texte intégral des prompts dans l'audit ? | Haché par défaut, texte en option sous rôle (§6) |
| D7 | Mémoire : base de graphe dédiée ou tables dans l'état existant ? | Tables et requêtes récursives ; la projection reste reconstructible, donc le choix est réversible (§9.3) |
| D8 | Les agents peuvent-ils écrire dans la mémoire ? | Oui, au niveau `proposed` seulement, promotion humaine (§9.5) |
| D9 | Un conflit entre runs sur un module bloque-t-il ? | Par défaut une gate `conflict` ; `warn` en option par projet (§9.8) |
| D10 | La mémoire d'organisation est-elle active par défaut ? | Non, opt-in : risque de fuite entre projets |
| D11 | Une gate `automated` peut-elle être autorisée sur la fusion de la MR ? | Non par défaut : `pr_merge` obligatoire dans le plancher d'organisation ; à lever explicitement par l'organisation (CIBLE_ENTREPRISE § 5, niveau 2). **[reporté]** Même question pour `prod_deploy` quand le déploiement entrera au périmètre |
| D12 | Le filtrage par domaine du sandbox : proxy intégré ou externe ? | Proxy externe configurable ; un runner sans proxy refuse le profil `allowlisted` |
| D13 | Expiration des approbations : durée par défaut ? | Courte (ex. 24 h) et configurable ; une approbation expirée repasse `pending` |
| D14 | Quel plafond de concurrence par défaut ? | **Décidé 2026-12-07.** 2 en local, 4 par projet sur la plateforme, `perKey: 1` ; modifiable, jamais en dessous du plancher d'organisation (§1.4) |
| D15 | Que fait-on quand la cible avance pendant un run ? | **Décidé 2026-12-07.** Rebase puis re-test, gate invalidée ; jamais de fusion sur base périmée (§1.4) |
| D16 | L'empreinte d'un run est-elle déclarée ou observée ? | **Décidé 2026-12-07.** Les deux : déclarée au départ, observée depuis le diff Git ; l'observée fait foi |
| D17 à D19 | Stockage de la mémoire : organisation, recherche, effacement | Voir §9.9 (recommandés, à valider) |
| D20 à D22 | Mémoire sans biais : périmètre, indépendance du contrôle, paliers M0 à M4 | **D20 décidé 2026-12-08** ; D21 et D22 recommandés (§9.10) |
| D23 à D26 | Enseignements du playbook : preuves vérifiées, politique de revue, ordre P1 à P12, gate des évals | **D23 à D25 décidés 2026-12-08** ; D26 recommandé (§12.5) |

## 12. Enseignements de Fabro et de Factory

Sources : l'étude du code de Fabro (`software-factory/code/docs/research/fabro.md`, commit
`0f2e34c`, 2026-12-04) et la documentation publique de Factory (docs.factory.com). Les deux sont
des observations d'un tiers : rien n'a été exécuté ici. Ce qui vient du marketing de Factory est
marqué comme tel.

### 12.1 À reprendre (avec la section concernée)

| Enseignement | Source | Où l'appliquer |
|---|---|---|
| **Sélection d'arête déterministe** dans un ordre fixe : saut direct, conditions triées par poids, étiquette, politique `on_failure` (`route` / `exit` / `succeed`), arête sans condition, puis `retryTarget` | Fabro, transitions | §1.1 : écrire cet ordre dans la spec, il fait partie de G9 |
| **Résultat `partial`** (`partially_succeeded`) et **politiques de retry nommées** (`none`, `standard`, `aggressive`, `linear`, `patient`) | Fabro | §1.1 et `retries` des vars |
| **Arrêt sur signature d'échec répétée** (3 fois la même) | Fabro | Déjà en §1.1 ; fixer le seuil à 3 |
| **Identifiant de passage `étape@n`** et lignée de reprise (`resumedFrom`) | Fabro | §4 : un passage en boucle ou repris a son identifiant, nécessaire pour auditer une boucle |
| **Trailers de commit** `Run` / `Step` / `Rules` | Fabro | §4.1 (déjà proposés) |
| **Sélection du fournisseur figée à la création du run** (reprise reproductible) | Fabro | §2.1 : le routage est résolu au lancement et stocké dans le checkpoint ; un changement de règles n'affecte pas un run en cours |
| **Bascule de modèle** sur 429, 5xx, délai, quota, 401/403/404, refus ; pas sur 400/413 | Fabro | §2.1 : liste exacte des causes de bascule |
| **Versions de workflow immuables adressées par contenu** | Fabro | §7.3 (déjà proposé) |
| **Refus dur d'une demande non applicable** (réseau `block` sur un runner qui ne sait pas le faire = erreur, pas silence) | Fabro | §3 et §5 : `asac validate` refuse une garantie que le runner ne peut pas tenir |
| **Redaction des secrets** par entropie et motifs gitleaks, sur logs, transcripts et événements | Fabro (`fabro-redact`) | §6 : appliquée avant d'écrire un événement, en plus du hachage |
| **Environnement du worker vidé puis repeuplé depuis une liste blanche** | Fabro | §8.3 : même principe pour les clés de fournisseur |
| **Jetons Git à portée minimale et renouvelés**, lecture seule pour le checkout | Fabro | §8.5 |
| **Règles de permission `allow` / `ask` / `block`** : un `block` l'emporte sur un `ask`, qui l'emporte sur un `allow` ; vérifiables à sec (`droid rules check`) | Factory | §3 : même précédence, et `asac rules check` pour prévisualiser |
| **Un hook ne peut pas lever un `block`, ni la politique, ni le sandbox** | Factory | Déjà vrai pour ASAC (G3) ; à écrire noir sur blanc dans §3 |
| **Politique d'organisation verrouillée** : hooks gérés par l'organisation, non désactivables par l'utilisateur | Factory (Enterprise Controls) | §7 et portail : une règle d'organisation prime sur le manifeste du projet |
| **Identité de l'agent = compte de service**, jamais l'identité de la personne qui a demandé | Factory (Agent Profiles) | §7.1 : `runAs` ; l'agent n'emprunte pas les droits de l'humain |
| **Un LLM est un composant non fiable**, la sûreté repose sur des contrôles déterministes | Factory | Confirme G9 |
| **Dossier partagé entre agents** (plans, notes, livrables) lisible par tous | Factory (Workstreams) | §9 : version « fichiers » de la mémoire de run, plus simple que le graphe, à livrer d'abord |
| **Mesure d'efficacité** (débit, sortie, coût rapporté au résultat) et **préparation du dépôt** (score de « prêt pour les agents ») | Factory | §6.3 : vues `v_dora` et coût ; un `asac readiness` est une idée à instruire |
| **Délégation depuis le tracker ou la messagerie** (Slack, Linear, Jira, Teams) | Factory | §7.1 et feuille de route « run depuis un ticket » |

### 12.2 À éviter, ce que Fabro montre par ses défauts

| Piège observé | Conséquence pour ASAC |
|---|---|
| **Branches parallèles sur un même checkout**, sans isolation ni détection de conflit, source de bugs ouverts | **Un worktree par branche parallèle**, et un fan-in qui fusionne ou échoue sur conflit. Ajouté en §1.3 ci-dessous. Cela rejoint les « étapes parallèles jamais prouvées dans un vrai run » de [status.md](../project/status.md) |
| **Boucles illimitées par défaut** | `maxVisits` obligatoire, défaut 3 (déjà en §1.1) |
| **Un chien de garde qui tue le run pendant qu'une gate humaine attend** (issue Fabro #1028) | Les gates ont leur propre délai, avec rappel et escalade, jamais une mort du run. À écrire en §5.3 |
| **Budget non exécutoire** (issue #943 ouverte) | G5 est déjà un plafond dur. Garder : alerte à 80 %, raison d'arrêt distincte (`budget_exhausted`), reprise qui conserve la dépense. Dire honnêtement qu'un seuil peut être dépassé par les requêtes en vol |
| **Secrets en clair dans la base** | Chiffrement au repos réel pour le coffre, avec un test qui le prouve |
| **Moteur d'exécution dans un dépôt tiers non épinglé** | Le moteur reste dans ce dépôt |
| **Socle Docker monté dans le serveur** (équivalent root sur l'hôte) | Runner séparé ; ne pas monter `docker.sock` dans le portail |
| **Pas d'identité de l'acteur** (qui a mis en pause, qui a répondu à une gate : issues #968, #970, #971) | Déjà couvert par G2 ; garder l'acteur sur **tout** événement, y compris pause, annulation, reprise |
| **Pas de commit par étape quand il n'y a pas de dépôt Git** | ASAC exige un dépôt Git : le dire en prérequis de `validate` plutôt que dégrader en silence |
| **Pilotage de CLI par commandes maison**, abandonné par Fabro au profit d'ACP | Conforte D1 : voie B (protocole d'agent) d'abord |

### 12.1 bis Enseignements de l'architecture « Agentic Software Factory »
Document d'un autre agent (Quarkus, NATS, OPA, SPIFFE), une plateforme de microservices à machine à
états fixe. Il ne sert pas de modèle de langage de workflow, mais de modèle de gouvernance.

| Idée | Où |
|---|---|
| Condensé d'action pour toute approbation (spec, MR, déploiement) | G1, §7.5a |
| Plancher d'organisation + profil de projet + contexte ; un projet ne fait que durcir | G11, §7.5b |
| Escalade dynamique par chemins sensibles et taille du diff | §7.5b |
| Gate `automated` définie : satisfaite par des preuves, décision signée `policy:<nom>`, jamais une absence de gate | §7.5c |
| Un compte de service ne crée jamais une approbation ; « quatre yeux » en option | G12, §7.5d |
| Fallback de modèle **fail-closed** selon la classification des données | §2.1 (corrigé) |
| Masquage des secrets avant tout envoi à un fournisseur externe | §2.1 |
| Budgets par run, par étape et par projet | G5, §2.1 |
| État unique `needs_attention` (budget, échec répété, régression, rebut) | §1.1 |
| Frontière d'outils unique avec idempotence ; matrice d'outils par agent | §3 |
| Sandbox avec liste de domaines via proxy de sortie, zéro secret dedans, Git hors sandbox | §5.1 bis |
| Outbox transactionnelle, file de rebut, artefacts hors base, SBOM | §6.6 |

**Écarté ou réservé** : SPIRE, KEDA, NATS et Kata sont trop lourds pour l'image unique d'ASAC (profil
avancé seulement) ; l'identité par le transport vaut pour les agents, pas pour les humains, donc ne
règle pas la limite d'identité de la CLI ; ce document n'a ni mémoire partagée (§9), ni audit
append-only explicite (ASAC est déjà plus fort).

### 12.3 Ce que ni l'un ni l'autre n'a, donc ce qui différencie ASAC
Rôles et audit d'actions (Fabro : aucun ; Factory : oui, mais en offre d'entreprise fermée),
approbation liée à un commit, preuves exigées avant une gate, politiques Rego, intégrité des règles
face à l'agent, Postgres, multi-forge. **Attention** : Factory a un audit, un RBAC, un SSO et une
télémétrie OpenTelemetry. L'argument « gouvernance » ne vaut donc plus face à Factory seul sur le
principe ; il vaut sur la **preuve** (gate sur un commit, preuves, Rego) et sur l'ouverture
(auto-hébergé, Apache-2.0, sans éditeur de modèle imposé).

### 12.4 Limites de ces sources
- Fabro : cœur d'exécution (Petri) non lu, rien exécuté, 131 issues ouvertes, une seule version
  stable taguée ; les fonctions vues sont celles de `HEAD`.
- Factory : produit fermé, documentation seulement. Les pages Missions et Workstreams ne disent pas
  comment l'état, les passages de relais et la mémoire sont stockés. On ne peut donc pas s'en inspirer
  pour §9 au-delà du dossier partagé.

---

### 12.5 Enseignements du playbook « SDLC natif IA » (validé le 2026-12-08)

Source : le guide d'Anthropic « The AI-Native SDLC Playbook », orienté Claude Code. **Il confirme
plusieurs choix d'ASAC, il ne prouve rien sur ASAC**, et aucun de ses gains n'est mesuré ici. Une
proposition d'amélioration en a été tirée, vérifiée contre le code, puis **validée par le porteur** avec
les corrections ci-dessous.

**Ce que le code confirme (2026-12-08)**
- `findings_count`, `coverage` et `sast_high_count` sont lus par les politiques mais **non produits** par
  le harness Claude Code (`status.md`).
- Aucun déclencheur sur **commentaire de MR** : `daemon/triggers.py` ne traite que les événements `issues`.
- `scope.paths` est au backlog ; le sandbox `srt` a déjà une clé `filesystem.denyWrite`, aujourd'hui vide.
- `evidenceTypes` est un nom et une description ; **il n'a pas de charge utile structurée**.

**Corrections retenues, qui s'imposent aux éléments ci-dessous**
1. **Une preuve auto-déclarée ne nourrit pas une politique** (G9, « déclaré contre vérifié »). Les
   compteurs `review_tally` et `eval_pass_rate` sont **calculés ou revérifiés par la plateforme**, jamais
   lus dans un fichier écrit par l'agent. `review_tally` vient d'une passe de revue **au contexte
   indépendant** de celui du producteur (D21).
2. **Les preuves typées sont un chantier de schéma**, pas une liste de noms : chaque type porte une charge
   utile validée.
3. **Neutralité vis-à-vis du harnais.** `REVIEW.md`, `CLAUDE.md` et `.claude/agents` sont des conventions
   de Claude Code. Le moteur ne les code pas en dur : le manifeste déclare un **chemin de politique de
   revue** (défaut `REVIEW.md`). Les réglages durcis de Claude Code s'appliquent à **ce seul harnais** et
   n'entrent pas dans le langage.
4. **Après la fusion : hors périmètre.** Les paliers de `band:` qui parlent de rollback sont reportés ; le
   palier « ouvre une MR de quarantaine ou de revert » reste dans le périmètre.

**Éléments retenus**

| # | Élément | Contenu | Dépend de |
|---|---|---|---|
| P1 | **Preuves typées vérifiées** | `intent_doc`, `spec_doc` (+ `flagged_concerns`), `plan_doc`, `plan_diff_match`, `review_tally` (`important_count`, `nit_count`, par passe `bugs`, `security`, `compliance`), `eval_pass_rate`. Charge utile validée par type ; les politiques Rego lisent de vrais compteurs. Comble le trou `findings_count` | L0 |
| P2 | `plan_diff_match` | Calculable de façon déterministe **seulement si** `plan.md` a une section structurée « fichiers modifiés » ; sinon c'est un jugement de modèle, donc une preuve **déclarée** | P1 |
| P3 | **`scope.denyWritePaths`** | Par étape. Gabarit `bugfix-tdd` : `reproduce` (écrit et commite le test rouge) → `fix` (`denyWritePaths: ["tests/**"]`) → `verify` (contexte vierge, lecture seule, pattern `critic` §2.2). Pour `srt` : alimente `filesystem.denyWrite` ; pour un autre runner, contrôle au diff | L4 |
| P4 | **Déclencheur sur commentaire de MR** | `@asac` dans un commentaire, et échec de CI : accompagne la MR jusqu'au vert. Une MR ouverte par le moteur ne se fusionne jamais seule : gate humaine inchangée (G12) | L6 |
| P5 | **`asac eval run`** | Exécute `evals/*.json` dans des worktrees jetables sur toute MR qui change `asac.yaml`, `.asac/skills/**`, `.asac/hooks/**` ou `routing`. Produit `eval_pass_rate` (écart de réussite, de coût, de durée) montré dans la Decision Room **avant** la fusion de la MR de configuration. Une gate peut en dépendre | P1 |
| P6 | **`sourceOfTruth` par artefact** | `ticket`, `intent`, `spec`, `plan`, `approval` : mode `repo`, `legacy` ou `linkage`. Se rattache à §9.3 (un seul registre append-only) et à la règle « le portail ne remplace pas la forge » | L0 |
| P7 | **Chaîne `intent.md` → `spec.md` → `plan.md`** | Artefacts versionnés qui précèdent le build ; chacun signé par une gate. Point d'entrée « Nouvel intent » du portail pour les métiers sans Git (parcours D) : il écrit `intent.md` **dans une MR**, il ne l'écrit pas à la place de la forge | P1, P6 |
| P8 | **Vues SQL** | Ajouter à `v_dora` et `v_gate_latency` : `v_intent_survival`, `v_plan_drift`, `v_first_pass_ci`, `v_skill_recidivism`, `v_eval_trend` | L3 |
| P9 | **Decision Room : « Créer une eval depuis ce rejet »** | Un rejet de gate devient un cas d'eval (incident vers régression) | P5 |
| P10 | **`doctor` et adaptateur Claude Code** | Contrôle d'une version minimale et de la disponibilité du sandbox ; lecture de la politique de revue (correction 3) ; détection de dérive de `CLAUDE.md` | rien |
| P11 | **Déclencheur `band:`** | Règles statistiques (Western Electric) sur des métriques CI et SDLC : 1σ journalise, 2σ diagnostique en lecture seule, 3σ propose une MR de quarantaine ou crée un `intent.md`. Détection **déterministe**, sans modèle | L3 |
| P12 | Slack et Teams bidirectionnels | Projet à part ; passe par le plancher d'organisation (G11) et G12 | plus tard |

**Ordre de livraison validé**
1. **P1** (preuves typées vérifiées) : comble `findings_count`, étape 1 de la cible.
2. **P3** (`denyWritePaths`, `bugfix-tdd`), puis **P4** (commentaire de MR).
3. **P5** (`asac eval run`) avec sa gate sur les MR de configuration.
4. **P8**, **P6**, **P7**, **P9**, **P10**.
5. **P11**, puis **P12**.

**Ce que je ne sais pas**
- Le coût d'un jeu d'évals sur chaque MR de configuration : aucune mesure.
- Si 20 à 50 cas, ordre de grandeur du playbook, suffisent pour ASAC : aucune base.
- Le comportement des réglages durcis de Claude Code sur d'autres versions que celle du guide.

**Décisions**

| # | Question | Statut |
|---|---|---|
| D23 | Les compteurs de preuve sont calculés ou revérifiés par la plateforme | **Décidé 2026-12-08** |
| D24 | Politique de revue déclarée dans le manifeste (défaut `REVIEW.md`), jamais codée en dur | **Décidé 2026-12-08** |
| D25 | Ordre de livraison P1 à P12 ci-dessus | **Décidé 2026-12-08** |
| D26 | `asac eval run` bloque-t-il la fusion d'une MR de configuration ? | Recommandé : oui par défaut, désactivable par le plancher d'organisation seulement vers plus strict |

## 13. Ce qui reste hors de ce document

- Le détail de l'interface utilisateur (éditeur de graphe visuel, page de steering) : à concevoir
  avec le portail.
- Les codes d'erreur `ASACxxx` des nouvelles validations : à attribuer à l'écriture du schéma 0.5.
- Les critères de réception par lot au format des fichiers `docs/project/features/Fxx.md` : à
  écrire quand un lot est engagé.

Rien de ce qui précède n'est dit « fait » : la page [status.md](../project/status.md) passera une
ligne à **Works** ou **Proven** seulement avec un test, comme aujourd'hui.
