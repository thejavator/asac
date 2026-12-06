# Propositions de fonctionnalités après FOST Paris 2026

Écrit le 6 décembre 2026, à partir du programme officiel de FOST Paris (1–3 décembre, CNIT Forest) et de l'état du code d'ASAC.

## Ce que ce document est, et n'est pas

- **Source unique** : les **résumés publiés par les intervenants** (668 sessions hors pauses, 91 retenues). Je n'ai assisté à aucune conférence. Aucune affirmation ne vient du contenu réel des présentations.
- **Sessions listées** : le détail (résumé, intervenant, poste, société, biographie) de chacune des 91 sessions retenues, et la liste des 668, sont dans deux fichiers de travail (`sessions-pertinentes.md`, `sessions.csv`) **qui ne sont pas publiés ici** : ils contiennent les biographies de centaines de personnes. Ils se régénèrent depuis le programme officiel (voir « Comment retrouver les données » en fin de document).
- **Chaque proposition dit ce qui l'appuie, ce qui ne l'appuie pas, et ce que j'ai vérifié dans le code.** Quand une idée vient d'un résumé de session, je le dis. Quand elle vient d'une lacune que j'ai constatée dans ASAC, je le dis aussi : ce sont deux types de preuve différents.
- **Les éditeurs vendent ce dont ils parlent.** Gravitee, Choreo Labs, Broadcom, Acquia, Windmill et d'autres présentent leur produit. Que plusieurs disent la même chose montre un marché, pas une solution.
- **Le périmètre est gelé.** Selon `docs/internal/SCOPE_V1.md` (§ 12), ajouter, retirer ou déplacer un élément du périmètre de la v1 exige une entrée au registre. Tout ce qui suit est donc **post-v1 (0.2 ou plus)**, sauf indication contraire, et attend une décision du porteur.

## Ce que le programme dit, en une page

Le thème dominant n'est pas « faire écrire du code par des agents » : c'est **gouverner des agents qui agissent**. Sur 668 sessions, 264 touchent à au moins un des neuf thèmes que j'ai suivis, 91 à deux ou plus, 27 à trois ou plus (filtre par mots-clés, donc approximatif).

Quatre idées reviennent dans des résumés indépendants :

1. **Une identité propre à chaque agent**, pas une clé d'API partagée (Parecki / Okta ; Blanc / Gravitee ; Mauny / Choreo Labs ; Wilson / Broadcom).
2. **Un accès n'est pas une autorité** : l'autorisation doit porter sur *cette* action précise, avant son exécution (Barbas ; Veerapandian).
3. **Un contrôle qui ne dépend pas de la bonne volonté de l'agent** : un proxy, un bac à sable, une politique appliquée hors de l'agent (Nezbeda ; Guerrero ; Benbouzid).
4. **Le goulot d'étranglement se déplace vers la revue** : les agents produisent plus vite que les humains ne relisent (Debois ; Reznik ; Benbouzid).

## Ce qu'ASAC a déjà, vérifié dans le code

Pour ne pas proposer ce qui existe. Vérifié par lecture de `src/asac/` le 6 décembre.

| Élément | État | Où |
|---|---|---|
| Approbation liée à un commit précis | **Existe** | `GateRecord.subject`, affiché par `asac gates` |
| Règles lues depuis le dépôt principal, empreinte avant/après | **Existe** | `engine/integrity.py`, `integrity.violated` |
| Audit en ajout seul, preuves liées au commit | **Existe** | triggers SQLite, `evidence.produced` |
| Commit fait par ASAC, pas par l'agent | **Existe** | `engine/workspace.py`, `commit_step` |
| Coût par run, un coût inconnu bloque | **Existe** | `per_run.cost_usd`, `R21` |
| Portail avec connexion OIDC | **Existe, non supporté en 0.1** | `portal/oidc.py`, testé avec un faux fournisseur d'identité seulement |
| Identité authentifiée **en ligne de commande** | **N'existe pas** | `--by` et `--role` sont déclaratifs (limite n°1 déclarée) |
| Signature ou chaînage de hachage de l'audit | **N'existe pas** | aucune occurrence de `ed25519`, `cosign`, `prev_hash` |
| Export OpenTelemetry | **N'existe pas** | aucune occurrence |
| Serveur MCP **côté ASAC** (exposer l'état d'un run) | **N'existe pas** | ASAC *consomme* des serveurs MCP ; il n'en expose pas |
| Filtre réseau par hôte sous Docker | **N'existe pas**, déjà déclaré hors v1 | `F60`, § 16 de la spec |
| Vérification « la pointe de la branche est toujours le commit approuvé » | **N'existe pas** | aucune comparaison avec `gate.subject` hors affichage |
| Dérive de la base (la branche principale a avancé depuis le départ du run) | **N'existe pas** | |
| Inventaire des agents (propriétaire, sponsor) | **N'existe pas** | |
| Budget par agent ou par équipe | **N'existe pas** | seulement par run et par étape |
| Politique Rego qui voit le diff | **N'existe pas** | l'entrée d'une politique est le rapport de l'outil (coût, jetons, itérations) |

> J'ai d'abord noté « oui » pour la dérive de la base et pour le diff dans les politiques : c'étaient deux faux positifs de recherche (un limiteur de débit du portail, et un `changed_files` qui ne sert qu'à l'affichage). Corrigé.

---

## Les propositions

Classées par **ratio apport / coût / risque**, pas par nombre de sessions qui en parlent. Chaque fiche : le besoin, ce qui l'appuie, ce qui ne l'appuie pas, le périmètre minimal, un critère d'acceptation vérifiable, et ce qu'il faudrait savoir avant de s'engager.

### P1. Vérifier que l'approbation porte toujours sur ce qui sera fusionné

**Besoin.** L'approbation est liée à un commit, mais rien ne contrôle ensuite que la branche `asac/<run>` pointe encore sur ce commit. Quelqu'un (ou un agent, dans un run suivant) peut ajouter un commit après l'approbation ; la personne qui fusionne croit fusionner ce qui a été approuvé.

**Ce qui l'appuie.**
- *Résumé de Veerapandian* (« From API Access to Authorized Action ») : « A successful tool call does not tell us whether the resulting change should be merged or deployed », avec des preuves « tied to a code revision ».
- *Résumé de Barbas* (« The API Is Not the Authority ») : lier l'autorité à l'action précise, avant et après.
- **Constat dans le code** : aucune comparaison de la pointe de branche avec `gate.subject` en dehors de l'affichage. C'est une lacune que je vois indépendamment des sessions.

**Ce qui ne l'appuie pas.** Les deux résumés parlent d'actions *externes* (un déploiement, un appel d'API). Je les applique ici à la fusion, qui est le seul geste final d'ASAC. L'analogie est la mienne.

**Périmètre minimal.**
- `asac evidence verify <run>` compare la pointe de `asac/<run>` à chaque `gate.subject` approuvé et à `step.committed`, et échoue avec le nom du premier commit qui n'a pas été approuvé.
- Une commande ou un message dit « cette branche est prête à fusionner » seulement si la vérification passe.
- Pas de crochet git, pas de forge.

**Critère d'acceptation.** Un test réel : un run approuvé, puis un commit ajouté à la main sur `asac/<run>` ; `evidence verify` sort avec le code 1 et nomme ce commit. Le même run, sans commit ajouté, sort avec 0.

**Coût.** Faible : une lecture git et une comparaison. **Risque.** Faible. **Ce qu'il faut savoir avant.** Si le flux normal d'une équipe est de retoucher la branche avant de la fusionner, la vérification doit distinguer « modifié après approbation » de « ajouté par une nouvelle étape approuvée ».

### P2. Dire d'où vient chaque étape : à quel commit de base le run a démarré, et si la branche principale a bougé

**Besoin.** Le worktree part de `HEAD` au lancement. Si la branche principale avance pendant un run long, la fusion échouera, ou réussira avec un résultat que personne n'a testé ensemble. ASAC enregistre déjà la base (`workspace.created … base=<sha>`) mais ne s'en sert pas.

**Ce qui l'appuie.** *Debois* (« Multiplayer factories », Tessl) : des centaines d'agents travaillent en parallèle, les demandes de fusion se concurrencent, le contexte devient périmé. *Reznik* (« From Copilot to the Dark Factory ») : « PR volume rises, review queues grow ».

**Ce qui ne l'appuie pas.** Ces sessions parlent de **centaines d'agents**. ASAC exécute un run à la fois par worktree, et les étapes parallèles restent hors v1. C'est un problème que la v1 n'a pas encore.

**Périmètre minimal.** Un événement d'audit `base.drifted` écrit quand un run reprend et que la branche principale a avancé, avec le nombre de commits. Un avertissement dans `asac gates` à côté du commit. **Aucune fusion, aucun rebase automatique.**

**Critère d'acceptation.** Un test : un run, la branche principale avance de deux commits, la gate affiche « branche principale en avance de 2 commits ».

**Coût.** Faible. **Risque.** Faible. **Décision à prendre avant.** Veut-on un jour qu'ASAC fusionne ? La spec dit que non (R5). Cette fonctionnalité n'y change rien.

### P3. Un rapport de preuves exportable pour un tiers

**Besoin.** Un auditeur, un responsable conformité ou un client demande : « montrez-moi ce qui a été fait, par qui, sur quel commit, avec quels contrôles, à quel coût ». Aujourd'hui il faut lire `asac logs` ou la base SQLite.

**Ce qui l'appuie.** Plusieurs résumés convergent : *Mauny / Choreo Labs* (« audit trails and policy enforcement »), *Blanc / Gravitee* (« an audit trail »), *Elena Guz* (indépendante, « AI governance in financial services », dans le cycle FINOS du 3 décembre : « evidencing it to regulators and auditors »), *Poupeney / FINOS* (« AI Governance as Code »). Ce dernier n'a **aucun résumé publié** : je ne sais pas ce qu'il montrera.

**Ce qui ne l'appuie pas.** Ce sont des éditeurs de passerelles et un consortium financier. Je n'ai aucun retour d'un utilisateur d'ASAC qui demande ce rapport.

**Périmètre minimal.** `asac evidence export <run> --format json|md` : le pipeline déclaré, chaque étape avec son commit, chaque gate (rôle, approbateur déclaré, date, sha), chaque contrôle (réussi ou non), le coût, l'empreinte de chaque sortie d'outil. **Il dit explicitement que l'identité est déclarée et que l'audit n'est pas signé** tant que ce n'est pas vrai.

**Critère d'acceptation.** Le fichier exporté d'un run réel contient, pour chaque gate, le sha approuvé, et ce sha existe dans le dépôt. Un test relit le fichier sans la base.

**Coût.** Faible à moyen. **Risque.** Faible, **sauf un** : un rapport qui a l'air officiel pour un audit qui ne l'est pas. C'est pourquoi la mention « déclaré » doit être dans le fichier.

### P4. Une identité d'agent et d'approbateur qui ne soit pas du texte libre

**Besoin.** C'est la limite n°1 déclarée d'ASAC (R9) : `--by` et `--role` ne sont pas authentifiés. N'importe qui qui peut lancer `asac` approuve pour n'importe quel rôle.

**Ce qui l'appuie.** Le plus fort du programme :
- *Aaron Parecki* (Sr Director of Identity Standards, Okta), « Agents Without Users: Giving Every Agent Its Own Identity », 1er décembre. Il co-rédige un projet IETF (*Workload Authorization Grant*) avec des ingénieurs d'Anthropic, OpenAI, Defakto Security et Ping Identity. Le problème posé : « give them all the same API key and lose any record of which agent did what ».
- *Blanc / Gravitee* : identité, **sponsor humain**, autorité bornée.
- *Rob Wilson / Broadcom* : « Non-human identities outnumber human employees 144-to-1 ».

**Ce qui ne l'appuie pas.**
- Le WAG est « an early proposal », pas un standard. Rien ne dit qu'il sera adopté.
- Ces sessions parlent de l'identité d'un **agent** vers un **service**. ASAC a un autre problème : l'identité d'un **humain qui approuve**. Les deux se rejoignent mal : je n'ai pas de résumé qui traite l'approbateur.

**Périmètre minimal, en deux temps.**
1. **Humain** : `asac approve` accepte un jeton OIDC (`--token`), vérifie sa signature et son rôle contre un fournisseur configuré, et écrit l'identité vérifiée dans l'audit. Sans jeton, le comportement actuel reste, **marqué « déclaré »** dans l'audit.
2. **Agent** : un identifiant stable par run et par étape (`run.created`, `step.started` le portent déjà) est exposé à l'outil dans une variable d'environnement, pour qu'un service en aval puisse l'attribuer. **Je ne propose pas d'émettre des jetons WAG** : la spécification n'est pas stable.

**Critère d'acceptation.** Un test avec un vrai fournisseur OIDC en conteneur (pas un faux) : un jeton valide approuve ; un jeton d'un autre rôle est refusé avec le code 3 ; l'audit distingue « vérifié » de « déclaré ».

**Coût.** Élevé. **Risque.** Moyen : une mauvaise vérification de jeton est pire que pas de vérification. **À savoir avant.** Quel fournisseur d'identité les premiers utilisateurs ont-ils ? Sans réponse, je construirais pour un cas imaginaire. Le portail a déjà de l'OIDC, jamais testé contre un vrai fournisseur.

### P5. Filtrer par hôte le réseau d'un agent sous Docker, et auditer les refus

**Besoin.** Sous `srt`, chaque refus réseau est audité (`sandbox.denied`). Sous Docker, le réseau est `none` ou un réseau préparé par l'opérateur : ASAC ne filtre pas et ne voit rien. La spec le déclare (F60, § 16).

**Ce qui l'appuie.** *Harald Nezbeda* (Python Technical Lead, Anexia Digital Engineering), « The Unmanaged Node: Policy and Audit for AI Coding Agents », 3 décembre : un **proxy intermédiaire** applique des règles autoriser/refuser **par conteneur**, journalise chaque requête dans une base SQLite locale, explique pourquoi l'en-tête `Host` fourni par le client ne peut pas décider, et quand le filtre doit échouer ouvert ou fermé. Il s'appuie sur « a public archive of 58 sourced incidents » d'agents de code (volumes supprimés, bases de production détruites, `.env` divulgués, paquets malveillants). C'est **le plus proche d'ASAC** dans tout le programme, et c'est exactement le trou de F60.

**Ce qui ne l'appuie pas.**
- Je n'ai que le résumé. Je ne sais pas si son proxy est publié, sous quelle licence, ni s'il tient en production.
- *Raymond de Jong* (eBPF) et les sessions agentgateway proposent d'autres couches (noyau, maillage). Elles ne sont pas équivalentes.

**Périmètre minimal.** Un conteneur « proxy » à côté du conteneur de l'agent, sur un réseau Docker dédié ; liste d'hôtes autorisés déclarée dans `asac.yaml` (`execution.network.allow`) ; chaque requête refusée devient un événement `network.denied` dans l'audit (hôte, source), comme `sandbox.denied`.

**Critère d'acceptation.** Un test réel sur Docker : un agent factice hostile appelle un hôte absent de la liste, la requête échoue **et** l'audit contient `network.denied` avec l'hôte. Un appel à un hôte autorisé passe.

**Coût.** Moyen à élevé. **Risque.** Moyen : ASAC deviendrait responsable d'un composant réseau de sécurité. **À savoir avant.** Écrire un proxy est un projet ; réutiliser celui de la conférence, ou un proxy existant, demande de le lire d'abord.

### P6. Donner aux hooks et aux politiques le diff réel, pas seulement le rapport de l'outil

**Besoin.** Une politique Rego ne voit que `cost_usd`, `tokens`, `iterations`. Elle ne peut pas dire « ce changement touche `src/Payment/` donc exige deux approbateurs » ou « plus de 500 lignes : escalade ». C'est ce que mes exemples ont dû contourner avec des hooks en shell (`payment-scope.sh`).

**Ce qui l'appuie.** *Ruben Fiszel* (CEO, Windmill), « Vibe-coding in the enterprise: what your platform has to enforce » : « sort review by blast radius ». *Benbouzid* (« Swisscheese ») : des couches de revue qui s'empilent.

**Ce qui ne l'appuie pas.** Rien dans les résumés ne dit *comment* mesurer le rayon d'impact. Je propose le plus simple (fichiers touchés, lignes) ; ce n'est pas ce que disent les orateurs.

**Périmètre minimal.** L'entrée d'une politique reçoit `changed_files` (chemin, ajout/modification/suppression) et `lines_added` / `lines_deleted` pour le diff entre la base du run et le commit de l'étape. Rien d'autre.

**Critère d'acceptation.** Une politique qui bloque quand un fichier sous `src/Payment/` change ; un test avec un faux outil qui modifie ce fichier est bloqué, un autre qui modifie `README.md` passe. **Les exemples `php-ecommerce` n'ont plus besoin de `payment-scope.sh`** : c'est la preuve que la fonctionnalité sert à quelque chose.

**Coût.** Faible. **Risque.** Faible. **À noter.** C'est la proposition la plus **petite et la plus utile en retour d'expérience** : elle vient de ma propre difficulté, pas d'une conférence.

### P7. Un serveur MCP côté ASAC, en lecture

**Besoin.** Un agent (ou une personne qui travaille avec un agent) demande « où en est le run, quelle gate attend, qu'est-ce qui a échoué ? » sans quitter son outil. ASAC *consomme* des serveurs MCP ; il n'en expose aucun.

**Ce qui l'appuie.** La conférence ContextCon et MCP Summit existe, et plusieurs sessions parlent de MCP en production. **Mais** je n'ai pas isolé de résumé qui demande qu'un outil de gouvernance expose son état par MCP. C'est une inférence.

**Ce qui ne l'appuie pas.** Rien de direct. Le risque est de construire pour suivre une mode.

**Périmètre minimal.** Un serveur MCP **en lecture seule** : `status`, `gates`, `logs`, `evidence show`. **Aucun outil qui approuve.** Un agent ne doit jamais pouvoir décider une gate.

**Critère d'acceptation.** Un client MCP réel (le SDK) liste les gates en attente d'un run ; l'outil `approve` n'existe pas.

**Coût.** Faible. **Risque.** Faible en lecture, **élevé si quelqu'un ajoute l'approbation plus tard**. **Décision.** Je ne le ferais qu'après P1 et P6, et seulement si un utilisateur le demande.

---

## Ce que je ne propose pas, et pourquoi

| Idée entendue | Pourquoi pas |
|---|---|
| **Une passerelle IA / MCP complète** (agentgateway, Gravitee, WSO2, Choreo Labs) | Marché occupé par des éditeurs et un projet de la Linux Foundation. ASAC n'y apporterait rien qu'ils n'aient déjà, et le périmètre exploserait |
| **Émettre des jetons WAG** (Parecki) | « Early proposal » à l'IETF : on ne construit pas sur une spécification qui bouge |
| **Un budget par agent / par équipe / FinOps** (Mauny ; TokenOps, GreenIO) | Aucun utilisateur ne l'a demandé. ASAC a un budget par run, et son coût est une *estimation de l'outil*, pas une facture : bâtir un FinOps dessus serait trompeur |
| **Orchestrer des centaines d'agents en parallèle** (Debois ; Reznik) | ASAC n'a pas prouvé un seul run parallèle réel. C'est une autre échelle, et le test instable des étapes parallèles est resté sans cause connue |
| **Un hash chaîné ou une signature de l'audit** | Probablement utile, mais c'est le « registre signé » que le scope renvoie explicitement après la v1. Aucun résumé du programme n'en fait une exigence ; je le garde pour une décision à part |
| **Un nouveau pattern « critic » ou multi-agents** | Déjà renvoyé après la v1. *Swisscheese* le motive, mais avec un résumé seulement, je ne sais pas ce que « package qui passe la revue à l'échelle » contient |

## Ordre que je recommande

1. **P6** (le diff dans les politiques) : petit, vient d'un vrai besoin rencontré, et supprime du code des exemples.
2. **P1** (la branche est toujours ce qui a été approuvé) : petit, ferme un trou réel de la promesse centrale d'ASAC.
3. **P3** (l'export de preuves) : petit à moyen, rend la promesse d'audit **lisible par quelqu'un d'autre**.
4. **P2** (la dérive de la base) : petit, mais n'a de valeur que quand des runs deviennent longs.
5. **P5 et P4** : les deux plus lourds, et les deux qui répondent aux limites les plus visibles (réseau sous Docker ; identité). À ne lancer qu'avec un utilisateur réel : je n'en ai pas.
6. **P7** : seulement sur demande.

## Ce qui reste à faire, et que je ne peux pas faire

- **Lire les supports des sessions.** Les résumés sont ce que les intervenants *annoncent*. La session de Nezbeda, les deux de Parecki et celle de Veerapandian valent d'être vues ou lues en entier avant d'engager P4, P5 ou P1.
- **Parler aux intervenants** : Nezbeda (proxy), Veerapandian (« software-factory prototype », dont le résumé distingue lui-même ce qui est démontré de ce qui est « unresolved »), Debois.
- **Décider du périmètre.** Tout ce qui précède est hors v1. L'inscription au registre du § 12.3 de `docs/internal/SCOPE_V1.md` est à vous.

## Comment retrouver les données

Le programme n'a pas d'API publique : la page `joinfost.io/events/paris` charge deux iframes depuis le portail de l'événement.

1. Programme : `https://portal.joinfost.io/embed/5e27c773-7fa8-4169-b6a7-93494701212a/program/5e27c773-7fa8-4169-b6a7-93494701212a?style=fost`. Les sessions sont dans le bloc `<script type="application/json" id="program-data">` (686 entrées le 6 décembre, 668 hors pauses).
2. Fiches des intervenants : `https://portal.joinfost.io/embed/5e27c773-7fa8-4169-b6a7-93494701212a/speakers?program=5e27c773-7fa8-4169-b6a7-93494701212a&style=fost`. Chaque fiche (nom, poste, société, biographie) est dans un attribut `data-speaker`.
3. Les biographies sont rapprochées des sessions **par le nom** : il n'y a pas d'identifiant commun entre les deux pages.

Ces adresses peuvent changer ; elles valaient le 6 décembre 2026.
