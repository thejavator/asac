# Cible : une plateforme de delivery agentique pour l'entreprise

**Statut : cadrage décidé le 2026-12-07 par le porteur. Il remplace le cadrage « v1, outil local »** de
[SCOPE_V1.md](SCOPE_V1.md) et de [asac-specs-v1.md](asac-specs-v1.md), qui restent comme historique de
la fondation 0.1.x et comme référence de leurs critères. Rien de ce document n'est dit « fait » :
l'état réel est dans [status.md](../project/status.md), et nulle part ailleurs.

Documents liés : [MOTEUR_WORKFLOW.md](MOTEUR_WORKFLOW.md) (le moteur de workflow et la gouvernance),
[portail-entreprise.md](portail-entreprise.md) (plan de contrôle, vérification, interface).

## 1. La cible en une phrase

Un ticket arrive dans Jira (ou un autre tracker). ASAC le transforme en travail d'agents, de la
spécification jusqu'à une **demande de fusion approuvée puis fusionnée dans git**, avec des gates
humaines, des preuves et un audit. Un développeur peut faire la même chose seul sur sa machine. La
part humaine diminue avec le temps, sous des garde-fous qui, eux, ne diminuent pas.

## 2. Deux modes, quatre parcours

Les deux modes existent et partagent le même moteur, le même langage (`asac.yaml`) et les mêmes
règles. Ce qui change, c'est **où** tourne le travail et **qui** le déclenche.

| | Parcours | Qui déclenche | Où tourne le travail | État | Ce que voit le portail |
|---|---|---|---|---|---|
| **A** | **Développeur, assisté** | Le développeur, en ligne de commande | Sa machine, à la main avec l'outil de son choix (`assist`) | SQLite local | Rien, tant qu'il ne pousse pas ; ensuite ce qu'il affirme (déclaré) |
| **B** | **Développeur, délégué sur sa machine** | Le développeur | Sa machine : l'agent travaille seul (`autorun` ou `delegate`) | SQLite local | Idem |
| **C** | **Plateforme, depuis un ticket** | Un ticket Jira (ou autre), après un `git push` du dépôt | Un **runner géré par l'entreprise** | Postgres | Tout, de source vérifiée |
| **D** | **Plateforme, depuis le web** | Un utilisateur du portail | Un runner géré par l'entreprise | Postgres | Tout, de source vérifiée |

- **A et B** : le développeur peut **initier ASAC dans un projet existant ou dans un nouveau** (`asac
  init`, gabarits), développer sur sa machine, ou déléguer complètement à l'agent sur sa machine.
- **C** : le développeur (ou n'importe qui) **pousse le dépôt** sur la forge ; un ticket dans Jira ou
  un autre tracker déclenche ensuite un run sur la plateforme hébergée. Le texte du ticket est la
  demande du run.
- **D** : on peut **démarrer un projet directement depuis le portail**, sans passer par une machine de
  développeur. Trois points d'entrée, au choix de la personne :

  | Entrée | Ce que fait la plateforme | Ce qu'elle exige de la forge |
  |---|---|---|
  | **D1. Depuis un gabarit** | Crée le projet, écrit les fichiers du gabarit (`asac.yaml`, `.asac/`, hooks, instructions) dans un dépôt, ouvre la première demande | Écrire dans un dépôt (nouveau ou vide) |
  | **D2. Projet vide initialisé** | Crée un projet avec un `asac.yaml` minimal et la structure `.asac/`, sans pipeline imposé | Idem |
  | **D3. Dépôt git existant repris** | Enregistre un dépôt déjà créé ; si `asac.yaml` manque, propose de l'ajouter par une **MR**, jamais en poussant sur la branche protégée | Lire le dépôt ; écrire sur une branche |
- Un projet peut passer d'un parcours à l'autre : on commence en A, on pousse, et C prend le relais.
  Le dépôt et `asac.yaml` sont la continuité ; l'état local ne l'est pas. D3 est le pont naturel : un
  dépôt créé sur un poste (A ou B) et poussé devient un projet de la plateforme.

### Règle R1 : le portail ne joint jamais un poste de développeur

Elle **reste**, et elle est la contrainte de conception la plus structurante.

- Toute communication entre un poste et la plateforme part du poste (HTTPS sortant). Le portail ne
  se connecte pas à un poste, ne lui envoie pas de commande et ne lit pas son disque.
- Le parcours C **ne contredit pas R1** : il ne joint pas le poste. Il part de la **forge** (le
  dépôt poussé) et du **tracker** (le ticket), tous deux accessibles à la plateforme. Le runner
  hébergé clone depuis la forge.
- Conséquence : tout ce qui n'est pas poussé n'existe pas pour la plateforme. Un travail local non
  poussé est invisible, et une approbation ne peut porter que sur un objet poussé (commit, MR).
- Ce que le poste affirme (coût, chemin, journal de l'agent) reste **déclaré** (P8 du plan portail).
  Seul un runner géré produit des faits de source vérifiée.
- Conséquence sur les fonctions interactives : pas d'accès du portail au sandbox d'un poste ni de
  steering vers un poste. Ces fonctions de [MOTEUR_WORKFLOW.md](MOTEUR_WORKFLOW.md) § 5 ne valent
  **que pour les runners hébergés**. Sur un poste, le développeur est déjà aux commandes.

## 3. Périmètre : du ticket à la fusion dans git

| Dans le périmètre | Hors périmètre (roadmap, pas maintenant) |
|---|---|
| Ticket → demande → spécification → code → tests → relecture → **ouverture de la MR** → CI de la forge → gate → **fusion dans git** | **Tout ce qui suit la fusion** : déploiement en staging et en production, vérification post-déploiement, canary, retour arrière, gate `prod_deploy`, condensé d'image et de manifeste |
| Retour de statut dans le ticket | Remédiation depuis la production (`monitor.signal`) |
| Gates humaines, puis gates `automated` conditionnées par des preuves | |

La fin du parcours est donc **« la MR est fusionnée »**. La CD existante de l'entreprise reprend la
main à partir de là, comme aujourd'hui. Ce qui est préparé sans être construit : le condensé d'action
([MOTEUR § 7.5](MOTEUR_WORKFLOW.md)) est conçu pour couvrir aussi le déploiement plus tard, mais seule
sa forme « commit / MR » est dans le périmètre.

## 4. État et runners

### 4.1 État

| Mode | État | Pourquoi |
|---|---|---|
| Machine du développeur | **SQLite** | Un seul écrivain, hors ligne, aucun service à opérer |
| Plateforme | **PostgreSQL** | Plusieurs écrivains, plusieurs projets, audit et événements protégés en ajout seul |

La continuité entre les deux passe par le **flux d'événements** (outbox, MOTEUR § 6 et plan portail
§ 6.2), pas par une copie de base.

### 4.2 Où tourne l'agent

| Mode | Runners visés | Ordre |
|---|---|---|
| **Machine du développeur** | Worktree local (sans conteneur), Docker local, Kubernetes local, bac à sable `srt` | Tous, au choix du développeur |
| **Plateforme** | Docker, Kubernetes | **Premiers** |
| **Plateforme, plus tard** | MicroVM, nuages de sandbox (Daytona, Modal) | Roadmap |

Le runner est un **port** (`ports/runner.py`) : ajouter une microVM ou un nuage de sandbox ne change
ni le moteur ni le langage. Les garanties minimales sont les mêmes pour tous les runners et sont
vérifiées à `asac validate` (MOTEUR G8) : règles montées en lecture seule, aucun secret dans le
sandbox, réseau déclaré. **Un runner qui ne peut pas tenir une garantie demandée la refuse**, il ne la
dégrade pas en silence.

## 4 bis. Deux façons d'obtenir la plateforme

Décidé le 2026-12-07 : **les deux sont prévues**. C'est la même plateforme, le même code, le même
langage ; seul change qui l'opère. **L'auto-hébergée est celle qu'on construit. Le cloud hébergé est
prévu, laissé à la roadmap pour être étudié, et n'entre dans aucun lot tant que l'étude n'est pas
faite** (voir C6 à C8, et la section « Planned, under study » de la roadmap publique).

| | **Auto-hébergée** (open source) | **Cloud hébergé par nous** |
|---|---|---|
| Qui opère | L'organisation, dans son infrastructure | Nous, pour plusieurs organisations clientes |
| Licence et code | Open source (Apache-2.0), image unique | Le même code |
| Locataires | Un seul (l'organisation) | **Plusieurs** : le multi-tenant devient une exigence de sécurité |
| Runners | Ceux de l'organisation (Docker, Kubernetes) | Runners isolés par client, ou ceux du client |
| Données et secrets | Restent chez l'organisation | Chez nous : isolement, chiffrement et conservation à définir (C8) |
| Ce que l'on promet | Un produit | Un service : disponibilité, sauvegarde, support, conformité |
| Tickets | Jira ou autre tracker externe | Tracker externe **ou, plus tard, tickets dans l'application** (voir l'étude C8, § 5) |

**Ce que cela impose, dès maintenant** (sans le construire) : concevoir pour un seul locataire sans
fermer la porte au multi-locataire.

- Aujourd'hui l'**organisation est unique** (une seule ligne en base, `set_organization`) et l'isolement
  se fait par **projet** (un schéma Postgres par projet). Le cloud demande un niveau au-dessus : un
  **locataire** (tenant) qui contient des projets, ses utilisateurs, son plancher, ses jetons et ses
  secrets. À introduire comme concept avant d'écrire du code qui suppose « une seule organisation ».
- Les fonctions qui **lisent à travers** les projets deviennent des surfaces de fuite entre clients :
  la vue d'organisation, la requête SQL (MOTEUR § 6), la **mémoire d'organisation** (MOTEUR § 9, déjà
  prévue en opt-in), le catalogue de modèles. Chacune est bornée au locataire, jamais seulement au
  projet. Voir MOTEUR G10 et portail-entreprise T25.
- L'identité (OIDC) est **par locataire** : chaque client branche son propre fournisseur. Les rôles,
  le plancher d'organisation (G11) et les jetons de service (G12) sont aussi par locataire.
- Les secrets des clients (jetons de forge et de tracker, clés de fournisseurs de modèles) sont
  chiffrés au repos **par locataire** ; l'agent n'en voit jamais (MOTEUR § 3, frontière d'outils).
- Le runner ne partage **jamais** un sandbox entre deux clients. Une microVM ou un nuage de sandbox
  (roadmap) renforcera cet isolement ; Docker partagé ne suffit pas pour du multi-locataire hostile.
- **Le client du cloud n'apporte pas son runner** (décidé le 2026-12-07) : un client qui opère un
  runner opère déjà une partie de la plateforme, il choisit alors l'auto-hébergé. Le cloud porte
  **tout**, y compris le code, les runners et, plus tard, une partie des tickets (voir
  [ETUDE_CLOUD_C8.md](ETUDE_CLOUD_C8.md)). Seule exception de configuration : un client peut désigner
  **sa propre passerelle de modèle**, sans rien exploiter.

**Ordre** : l'auto-hébergé d'abord (un locataire, le cadre actuel). Le cloud hébergé est **prévu, à
étudier** : il ajoute le locataire, l'isolement des runners et l'exploitation du service. Ce qui est
demandé dès maintenant n'est pas de le construire, mais de **ne pas fermer la porte** (aucun code qui
suppose une organisation unique) et de **conduire l'étude** : C6 à C8 sont les questions à trancher
avant de l'engager.

## 5. Vers l'automatique

La trajectoire est un curseur, pas un interrupteur. Chaque cran réduit la part humaine **sans retirer
une garantie** : ce qui change, c'est qui satisfait la gate.

| Niveau | Qui décide | Garantie conservée |
|---|---|---|
| **1. Humain à chaque gate** (aujourd'hui) | Une personne, sur un commit | Approbation liée à l'objet, audit, rôle |
| **2. Gate `automated` pour le faible risque** | Une politique, si **toutes** les preuves sont rejouées | Acteur `policy:<nom>` dans l'audit ; plancher d'organisation ; chemins sensibles forcent l'humain |
| **3. Humain par exception** | Une personne, seulement sur escalade | Escalade par chemin sensible, taille du diff, preuve manquante |
| **4. Sans intervention** | Politique et preuves seules, sur un périmètre explicitement autorisé par l'organisation | Plancher inviolable ; budget dur ; arrêt vers `needs_attention` |

Le plancher d'organisation, les budgets et la séparation des tâches ne baissent à aucun niveau : voir
G5, G11 et G12 de [MOTEUR_WORKFLOW.md](MOTEUR_WORKFLOW.md). Un projet monte d'un niveau par décision
explicite, tracée, jamais par défaut.

## 6. Écarts avec l'existant, parcours par parcours

Source : [status.md](../project/status.md), relu le 2026-12-07. « Absent » signifie : pas dans le code.

| Parcours | Ce qui existe | Ce qui manque |
|---|---|---|
| **A** assisté | `init`, `validate`, `apply`, `submit`, `approve`, worktree par run, hooks, Rego | Identité authentifiée en ligne de commande (`--by` et `--role` sont déclarés) ; initialisation guidée d'un projet existant |
| **B** délégué local | Claude Code en `autorun` (prouvé), `delegate` en Docker (prouvé), `srt` sur macOS (prouvé) | Runner Kubernetes jamais lancé sur un cluster ; Codex et Cursor non lancés ; `srt` testé sur macOS seulement ; parallèle jamais prouvé |
| **C** ticket → plateforme | Webhooks Jira, GitHub, GitLab (Works) ; file de jobs sur Postgres (Proven) ; worker | **Aucun composant ne récupère le code depuis une forge** (le moteur n'a ni `clone` ni `fetch` : il suppose un dépôt déjà sur le disque, que le runner Docker monte tel quel ; le job `run` ne dit pas d'où vient le code) ; **le texte du ticket n'atteint pas l'agent** ; ouverture de la MR en fin de run ; retour de statut dans le ticket ; runner hébergé non éprouvé à l'échelle ; le daemon répond 500 si le projet n'est pas un dépôt git ; Monday sans adaptateur |
| **D** projet depuis le web | Le portail **enregistre** un projet (`POST /admin/projects`), mais il exige le chemin absolu d'un `asac.yaml` **déjà présent sur la machine du portail** ; les brouillons de pipeline sont proposés en MR (`commit_files`, `open_change_request`) ; les gabarits `minimal` et `feature` existent, mais **dans la CLI seulement** (`asac init`) | **D1, D2, D3 tous trois** : écrire les fichiers d'un gabarit dans un dépôt, créer ou reprendre un dépôt (le port `Forge` n'a ni création de dépôt ni clonage), enregistrer un projet par son URL de dépôt et non par un chemin disque ; extraire la logique de `asac init` pour que CLI et portail la partagent ; champ de demande au lancement |
| **Transversal** | Portail OIDC (Works) ; état Postgres (Proven) | Vérification centrale (conçue, non construite) ; identité authentifiée ; toute l'extension du moteur de [MOTEUR_WORKFLOW.md](MOTEUR_WORKFLOW.md) |

**Premier chemin de bout en bout à prouver** : le parcours C, jusqu'à la fusion. Il combine ce qui
existe (daemon, file, worker, runner Docker, forges) avec ce qui manque (ticket → demande, MR,
statut). C'est lui qui fait passer le portail de « Works » à « Proven ».

## 7. Vocabulaire : ce qui remplace « v1 »

- « v1 » désignait un **périmètre minimal d'outil local**. Ce n'est plus la cible. Ce vocabulaire est
  conservé dans les documents gelés, qui portent un bandeau qui renvoie ici.
- **Fondation 0.1.x** : ce qui est livré et prouvé (moteur, worktree, hooks, Rego, gates, runner
  Docker). Elle sert de base aux deux modes.
- **Langage 0.4** : gelé. Les nouveautés (`next`, `when`, `routing`, `critic`, `automations`, gates à
  plancher) sont le **langage 0.5**.
- Les lots du moteur (L0 à L9) et les paliers du portail (V, P, G) restent les unités de livraison.
  Ce document ne les remplace pas : il fixe **dans quel ordre de valeur** les prendre (§ 8).

## 8. Ordre de valeur proposé

| Étape | Résultat | S'appuie sur |
|---|---|---|
| **1** | Parcours C jusqu'à la fusion : ticket → demande → **obtention du code depuis la forge (jeton court, clone hors sandbox)** → agent sur runner Docker → MR → gate humaine → fusion ; statut dans le ticket | Fondation 0.1.x, daemon, file, forges |
| **2** | Gouvernance de la fusion : condensé d'action pour la MR, plancher d'organisation, séparation des tâches, refus serveur des jetons de service (lot L0 du moteur, palier G0 du portail) | Étape 1 |
| **2 bis** | **Preuves vérifiées par la plateforme** (`review_tally`, `eval_pass_rate`, chaîne `intent` → `spec` → `plan`) puis `asac eval run` sur les MR de configuration, `denyWritePaths`, commentaire de MR (MOTEUR § 12.5, P1 à P5) | Étape 2 |
| **3** | Vérification centrale et identité authentifiée : le portail cesse d'afficher « déclaré » pour les runs hébergés | Étapes 1 et 2 |
| **3 bis** | **Plusieurs runs en même temps** : tout run passe par la file, plafonds de concurrence, base mouvante (rebase + re-test), identifiant sans collision (MOTEUR § 1.4, L5 bis) | Étape 1 ; **avant** d'ouvrir à plusieurs tickets en parallèle |
| **4** | Expressivité : checkpoints, boucles, conditions, routage, parallèle isolé (L1 à L5) | Étape 3 |
| **5** | Kubernetes en production comme runner hébergé | Étape 1 |
| **6** | Automatique : gates `automated`, escalade par exception (§ 5, niveaux 2 et 3) | Étapes 2 et 3 |
| **7** | Parcours D complet (D1 gabarit, D2 projet vide, D3 dépôt repris) | Étape 1 |
| *Étude* | **Cloud hébergé** (prévu, à étudier, **hors lots**) : concept de locataire, isolement des données, des secrets et des runners par client, exploitation du service. L'étude répond à C6, C7 et C8 avant tout engagement | Étapes 1 à 3 ; microVM recommandées |
| **Plus tard** | MicroVM et nuages de sandbox ; **déploiement après fusion** | Roadmap |

## 9. Décisions encore ouvertes

| # | Question | Recommandation |
|---|---|---|
| C2 | Quel tracker après Jira ? | Celui du premier client ; l'adaptateur est un port |
| C3 | Création d'un projet depuis le web (D1, D2) : le portail crée-t-il le dépôt sur la forge, ou écrit-il dans un dépôt vide que la personne a créé ? | Dépôt vide fourni par la personne d'abord (droits d'écriture seulement) ; la création de dépôt exige des droits larges sur la forge, à ouvrir ensuite |
| C4 | Une MR peut-elle être fusionnée automatiquement (niveau 2) dès la première livraison ? | Non : humain d'abord, `automated` après l'étape 3 |
| C5 | Que devient `asac portal --local` ? | **Décidé : il reste**, comme visionneuse d'un état local ; il n'est pas un portail d'entreprise |
| C6 | Cloud hébergé (étude) : une base par client, ou un schéma par client dans une base partagée ? | Une base (ou une instance) par client : l'isolement le plus fort pour le prix d'un déploiement automatisé ; à confirmer avec le coût |
| C7 | Cloud hébergé (étude) : où tournent les runners des clients ? | **Chez nous**, isolés par client, jamais mutualisés ; **le client n'apporte pas son runner** (décidé le 2026-12-07). Docker partagé suffit au plus pour un pilote de confiance ; une offre ouverte demande des microVM |
| C8 | Cloud hébergé (étude) : le code du client passe-t-il par notre infrastructure ? | **Décidé le 2026-12-07 : oui, le cloud porte tout, y compris le code.** Le client qui veut le garder chez lui choisit l'auto-hébergé. L'étude ([ETUDE_CLOUD_C8.md](ETUDE_CLOUD_C8.md)) devient « comment le porter sans le fragiliser » : isolement par client, microVM, jeton court, chiffrement par locataire, suppression prouvée |
| C9 | Cloud hébergé : des **tickets dans l'application**, plus tard | **Décidé en principe le 2026-12-07**, hors lots. T1 à T4 de l'étude à trancher avant. Dès maintenant : la source d'une demande est un champ typé (`jira`, `github`, `gitlab`, `web`, `internal`), jamais supposée externe |
| C10 | Plafond de concurrence par défaut et politique de conflit entre runs (`warn`, `gate`, `serialize`) | **Décidé 2026-12-07** : 2 local, 4 par projet, `perKey: 1`, `gate` ; voir MOTEUR D14 à D16 |
| C11 | Preuves typées vérifiées par la plateforme, politique de revue déclarée, `sourceOfTruth` par artefact | **Décidé 2026-12-08** (MOTEUR D23 à D25) ; la gate des évals (D26) reste à valider |
