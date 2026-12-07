# Étude C8 : le cloud hébergé porte tout, y compris le code des clients

**Statut : étude, révisée le 2026-12-07 après décision du porteur. Rien n'est construit.** Elle instruit
la question C8 de [CIBLE_ENTREPRISE.md](CIBLE_ENTREPRISE.md) § 9 pour le **cloud hébergé par nous**
(prévu, à étudier, hors lots).

> **Décisions du porteur (2026-12-07), qui remplacent la première version de cette étude.**
> 1. **Un client qui apporte son runner exploite déjà une partie de la plateforme : autant qu'il
>    exécute la plateforme chez lui.** Le modèle « le client apporte son runner à notre cloud » est
>    donc **écarté**. L'organisation qui veut garder son code chez elle choisit **l'auto-hébergé**.
> 2. **Si on choisit le cloud, tout est dans notre cloud** : le dépôt, les runners, les traces, et à
>    terme **une partie de la gestion des tickets dans l'application**. Le cloud est un service
>    complet, pas un morceau à brancher.

Conséquence : le cloud ne peut **pas** s'appuyer sur « le code reste chez le client ». Il doit
**mériter** la confiance de façon démontrable, parce qu'il porte l'actif le plus sensible du client.
Cette étude passe donc de « où le code passe-t-il ? » à « **comment le porter sans le fragiliser ?** ».

Sources : le code d'ASAC relu aujourd'hui ; la documentation publique de Factory ; la documentation
GitHub sur les jetons d'installation. Rien n'a été exécuté, et je n'ai pas lu le code de Factory
(produit fermé).

## 1. Le partage entre les deux offres

| | **Auto-hébergée** (open source) | **Cloud hébergé par nous** |
|---|---|---|
| Pour qui | L'organisation qui veut garder son code, ses runners et ses données chez elle | L'organisation qui préfère ne rien opérer |
| Où est le code | Chez l'organisation | **Chez nous** |
| Où tournent les runners | Chez l'organisation | **Chez nous**, isolés par client |
| Les tickets | Jira ou un autre tracker externe | Un tracker externe **ou** (plus tard) des tickets dans l'application |
| Qui répond d'une fuite | L'organisation | **Nous** |
| Ce qu'on vend | Un produit | Un service, avec ses garanties |

Il n'y a **pas de voie médiane** : une organisation qui veut garder le code chez elle mais profiter de
notre plan de contrôle opère déjà des runners, donc la charge d'exploitation de l'auto-hébergé est
déjà là pour elle. Cette question ne se pose plus.

## 2. Ce qu'ASAC fait aujourd'hui

Vérifié dans le code, 2026-12-07.

| Fait | Source | Conséquence pour le cloud |
|---|---|---|
| Le runner Docker monte **un worktree déjà présent sur le disque de l'hôte**, rien d'autre | `adapters/runner_local.py` | Le runner reçoit le code, il ne le récupère pas |
| Le moteur travaille sur un dépôt local : `git worktree add` | `engine/workspace.py` | Il suppose un dépôt déjà là |
| **Il n'y a ni `clone` ni `fetch` ni `push` dans le moteur.** Seul l'adaptateur de forge Git fait `fetch` et `push` de branches | `adapters/forge_git.py` | **Le chemin « forge → runner hébergé » n'existe pas** |
| Le port `Forge` lit un fichier, crée une branche, commite des fichiers, ouvre une demande de fusion ; il ne lit pas un dépôt entier | `ports/forge.py` | Idem |
| Le job `run` ne contient que pipeline, run, harness | `engine/worker.py` | Le job ne dit pas d'où vient le code |
| Les jetons de forge viennent d'une variable d'environnement du portail (`${vault.x}` → `ASAC_VAULT_*`) | `adapters/vault.py` | **Un seul jeu de secrets pour tout le portail** : pas de coffre par locataire |
| L'organisation est **unique** (une seule ligne en base) ; l'isolement se fait par **projet** (un schéma Postgres par projet) | `adapters/projects_sqlite.py`, `state_postgres.py` | Pas de notion de locataire |
| Le port `Tracker` est **en lecture seule** et ne connaît que des tickets **externes** (Jira, GitHub, GitLab) | `ports/tracker.py` | Un ticket interne est un cas entièrement nouveau |
| Le conteneur n'a **aucun secret de forge** ; réseau `none` par défaut | `runner_local.py`, F69 | Bon point de départ |

Le composant **« obtenir le code depuis la forge, avec un jeton court »** manque donc, pour
l'auto-hébergé comme pour le cloud. C'est le prérequis commun.

## 3. Ce que montre la comparaison

**Factory** propose *Managed* (plan de contrôle chez eux, contenu client « isolé par locataire »,
prompts, code et fichiers transitant vers leur plan de contrôle) et *Private* (sandboxes dans le
VPC du client). C'est, pour notre cas, un second signal : **le marché sépare bien « tout chez le
fournisseur » de « exécution chez le client »**, et ne propose pas de formule intermédiaire sans
exploitation côté client. Sa documentation publique ne chiffre ni la durée de conservation ni la
résidence hors UE, et laisse un contrôle `local-only` à la session. Rien n'a été testé.

**GitHub** : un jeton d'installation d'application dure **1 heure** et peut être limité à des dépôts
et des permissions précis à sa création (jusqu'à 500 dépôts ; sans restriction il couvre tous les
dépôts de l'installation). Les équivalents des autres forges ne sont **pas vérifiés** ici.

## 4. Ce que « tout dans notre cloud » exige : le code est un actif à protéger

Puisque nous portons le code, l'étude se réduit à ce qu'il faut **prouver**.

### 4.1 Le dépôt et les runners

| Exigence | Sens | Comment la rendre vérifiable |
|---|---|---|
| **Un runner n'est jamais partagé entre deux clients** | Un agent compromis d'un client ne voit rien d'un autre | Un sandbox par run, détruit à la fin ; **Docker partagé ne suffit pas** contre un locataire hostile : microVM (feuille de route) |
| **Le code ne persiste pas hors de ce qui est nécessaire** | Répertoire de travail éphémère, pas de cache partagé entre clients | Test : après un run, rien du dépôt ne subsiste sur le disque du runner |
| **Le jeton de forge est court et minimal** | Un dépôt, lecture plus une branche, ~1 h | Délivré par le portail, injecté **hors** du sandbox de l'agent |
| **Le clone et le push sont faits par la plateforme, pas par l'agent** | L'agent ne détient aucun secret (MOTEUR § 3) | Déjà vrai pour le runner Docker actuel |
| **Chiffrement par locataire, au repos, sauvegardes comprises** | Une fuite de base n'expose pas tous les clients | **Un test qui le prouve** ; Fabro stocke ses secrets en clair dans sa base : ne pas refaire |
| **Localisation choisie par le client** | Le contenu d'un run reste dans la région | Configuration par locataire, contrôle à l'écriture |
| **Conservation configurable, suppression à la demande et en fin de contrat** | Exigence contractuelle courante | Fonction d'effacement par locataire, testée, avec preuve d'effacement |
| **Nos équipes n'accèdent pas au contenu sans action tracée et approuvée** | Réduit le risque côté fournisseur | Accès « bris de glace » journalisé dans l'audit du locataire |

### 4.2 Le modèle de langage

Le fournisseur de modèle **voit le code** : porter le dépôt avec soin ne sert à rien si les prompts
partent sans garde-fou. Dans le cloud, **nous choisissons et contractualisons les fournisseurs** :

- seulement des fournisseurs avec **non-conservation et non-entraînement** contractuels ;
- classification `confidential` : fournisseur autorisé uniquement, **sans repli** (MOTEUR § 2.1) ;
- masquage des secrets avant tout envoi (MOTEUR § 2.1) ;
- un client peut **désigner sa propre passerelle de modèle** (clé à lui, contrat à lui) tout en gardant
  le reste chez nous : c'est une option de configuration, pas un runner à opérer.

### 4.3 Les traces

Les traces de run contiennent du code déguisé (extraits, diffs, transcriptions). Règles : prompts et
arguments d'outils **hachés** par défaut ; texte intégral en option sous rôle (MOTEUR D6) ; **redaction**
avant écriture ; diffs **lus dans la forge** plutôt que copiés (P3 du plan portail).

### 4.4 Isolation entre clients : le niveau au-dessus du projet

Aujourd'hui une organisation unique, isolée par projet. Le cloud demande un **locataire** :

- identifiant de locataire dans **tout** événement, reçu, clé de signature, jeton et requête ;
- **un coffre de secrets par locataire** (le mécanisme actuel est un seul jeu de variables) ;
- identité (OIDC) par locataire ; rôles, plancher d'organisation et jetons de service par locataire ;
- toute fonction transverse (vue d'organisation, requête SQL, mémoire d'organisation, catalogue de
  modèles) **bornée au locataire**, jamais seulement au projet ;
- une **base par locataire** (ou une instance) plutôt qu'un schéma partagé : c'est l'isolement le plus
  fort et le plus simple à expliquer (C6).

## 5. Les tickets dans l'application (évolution prévue)

Dans le cloud, tout est chez nous, donc **la gestion des tickets peut l'être aussi** : une partie des
tickets vivra dans l'application, à côté de ceux qui viennent de Jira ou d'ailleurs. Décidé comme
**évolution future**, hors lots, mais qui change des choix à faire dès maintenant.

**Ce que cela suppose**
- Le port `Tracker` est aujourd'hui **en lecture seule** et pour des tickets **externes**. Un ticket
  interne a un cycle de vie **écrit par nous** : création, statut, commentaires, pièces jointes,
  lien avec un run et avec une MR. Ce n'est pas un nouvel adaptateur, c'est un **nouveau domaine**
  (un modèle de données, une interface, des droits).
- La demande d'un run est déjà décrite comme **une entrée enregistrée avec sa source et un condensé**
  (roadmap, « Next: where the request comes from »). Un ticket interne en est **une source de plus** :
  la règle ne change pas.
- Le graphe de mémoire (MOTEUR § 9) a déjà un nœud `ticket` et des arêtes `blocks`, `relatesTo`,
  `causedBy` : des tickets internes en seraient la source la plus riche.

**Ce qu'il faut décider avant de l'écrire**

| # | Question | Pourquoi |
|---|---|---|
| T1 | Les tickets internes sont-ils un **vrai tracker** (backlog, tableaux, sprints) ou seulement une **file de demandes** pour déclencher des runs ? | La première option nous met en concurrence directe avec Jira ; la seconde reste dans notre sujet (déclencher et suivre des runs) |
| T2 | Les tickets internes existent-ils aussi en **auto-hébergé** ? | Même code, donc probablement oui ; mais « tout chez nous » est l'argument du cloud |
| T3 | Synchronisation avec un tracker externe (Jira) : à sens unique, bidirectionnelle, aucune ? | La bidirectionnelle est un chantier à part entière (conflits, identités) |
| T4 | Droits : qui voit, qui crée, qui déclenche un run ? | Le portail a déjà des rôles par projet ; un ticket est une ressource de plus |

**Ce que cela impose maintenant (sans le construire).** Ne pas supposer, dans le moteur et dans le
modèle de données, qu'une demande est toujours un ticket **externe** : la source d'une demande est un
champ typé (`jira`, `github`, `gitlab`, `web`, **`internal`**), identique pour tous.

L'appui existe : l'événement du daemon est déjà **neutre vis-à-vis du fournisseur** (`Event` a un champ
`provider` valant `jira`, `github` ou `gitlab`, et une `key` stable, dans `daemon/triggers.py`). Un ticket
interne s'y ajoute comme un fournisseur de plus. Deux points à corriger à ce moment-là : l'identifiant
de run est aujourd'hui `run_<pipeline>_<key>`, donc deux fournisseurs qui produisent la même clé (`12`
pour GitHub et pour GitLab) **entrent en collision** ; la clé doit porter son fournisseur ou son
locataire. Et le portail lit un ticket par un port en lecture seule, qui devra apprendre à en écrire.

## 6. Recommandation

1. **Le cloud est un service complet ; l'auto-hébergé reste l'option « chez moi ».** Ne pas proposer
   de modèle intermédiaire où le client apporte son runner : il porterait déjà la charge de
   l'auto-hébergé.
2. **Premier modèle du cloud : le code est cloné chez nous, dans un runner éphémère et isolé par
   client**, avec jeton court, destruction à la fin du run, chiffrement par locataire, localisation
   choisie et suppression sur demande. Tant que l'isolement n'est pas **prouvé** (test d'absence de
   résidu, séparation entre clients), on **ne l'ouvre pas** à un client à contrainte forte.
3. **Les microVM sont un prérequis de fait** pour héberger du code de clients qui ne se connaissent
   pas. Docker partagé suffirait pour un pilote avec des clients de confiance, pas pour une offre
   commerciale ouverte. Ceci place les microVM de la feuille de route **avant** le cloud commercial.
4. **Le composant « obtenir le code depuis la forge avec un jeton court »** est le même pour les deux
   offres : à construire pour le parcours C de l'auto-hébergé, puis réutilisé.
5. **Les tickets internes sont une évolution du cloud, hors lots**, avec T1 à T4 à trancher d'abord. À
   court terme, une seule précaution : une demande a une source typée qui n'est pas forcément externe.

## 7. Ce que je ne sais pas

- **Le coût** d'une base et de runners isolés par client, et celui des microVM : aucun chiffre.
- **L'exigence juridique d'un client donné** (secteur, pays, contrat) : à recueillir auprès des
  premiers clients visés. Un secteur fortement réglementé choisira l'auto-hébergé de toute façon.
- **Les jetons courts des autres forges** (GitLab, Bitbucket, Azure DevOps, Gitea) : seul GitHub est
  vérifié. Sans jeton restreint, le cloud ne peut pas cloner dans de bonnes conditions.
- **Les engagements des fournisseurs de modèles** (non-conservation, non-entraînement, région) : à
  vérifier contrat par contrat.
- **La conformité** (ISO 27001, SOC 2, RGPD, hébergement des données) : un service qui porte le code
  d'autrui doit pouvoir la démontrer. Ce n'est pas un sujet technique seul, et il n'est pas instruit ici.
- **Le comportement exact de Factory** : documentation publique seulement.

## 8. Décisions

| # | Question | Statut |
|---|---|---|
| C8a | Le cloud porte tout, y compris le code (pas de runner apporté par le client) | **Décidé 2026-12-07** |
| C8b | Premier modèle du cloud : clone éphémère chez nous, runner isolé par client | Recommandé, à valider |
| C8c | Les microVM précèdent l'ouverture commerciale du cloud | Recommandé, à valider |
| C8d | Le composant « code depuis la forge, jeton court » est construit pour le parcours C de l'auto-hébergé | Recommandé : nécessaire de toute façon |
| C8e | Tickets internes : évolution du cloud, hors lots ; T1 à T4 à trancher avant | **Décidé 2026-12-07** (principe) ; détail ouvert |
| C8f | Une demande a une source typée, pas forcément externe | Recommandé dès maintenant |
