# Exemple : backend Java Spring, frontend Angular, base PostgreSQL

Une application à trois étages, livrée fonctionnalité par fonctionnalité : une spécification, une
migration Flyway, le backend et le frontend écrits en parallèle, une vérification d'intégration, une
livraison. Le résultat de chaque run est une branche `asac/<run>` qu'une personne fusionne.

```bash
cd examples/spring-angular-postgres
asac validate                                    # 0 error(s), 2 warning(s) : les deux ASAC027 attendus
asac plan -p feature                             # 6 étapes, 5 niveaux : backend et frontend au même niveau
cp asac.vars.yaml.example asac.vars.yaml         # puis remplacez les références ${vault.…}
asac vars check
```

## Les pipelines

| Pipeline | Étapes | Ce qu'il montre |
|---|---|---|
| `feature` | `requirements` → `database` → (`backend` ‖ `frontend`) → `verification` → `release` | Étapes en parallèle sur la même dépendance, une gate par rôle (PO, DBA, tech lead, QA), une gate **qualité** jugée par une politique Rego, une étape en **lecture seule** |
| `hotfix` | `fix` → `ship` | Un pipeline court, mêmes contrôles de base |

## Ce que chaque clé fait ici

| Clé | Utilisation dans l'exemple |
|---|---|
| `variables` | Deux outils distincts : `tool` (une personne conduit) et `dev_tool` (sans interface, pour `delegate`). Des secrets (`sensitive`), des valeurs par défaut. |
| `providers` + `mcp` | Un serveur MCP PostgreSQL **en lecture seule** (`--access-mode=restricted`), exposé au seul agent `dba`. Son secret est une référence `${vault…}` (`ASAC025` refuse une valeur). |
| `capabilities` / `evidenceTypes` | Six capacités, huit preuves : chaque étape en produit, la suivante en exige (`requiresEvidence`). |
| `skills` | Locaux (`.asac/skills/*.md`), avec des `params`. Un skill de registre donnerait l'avertissement `ASAC017` : pas de registre en 0.1. |
| `agents` | Un skill + un fournisseur + un outil, des `instructions` choisies agent par agent, des `tools` MCP. |
| `instructions` | Projetées dans `CLAUDE.md` / `AGENTS.md` du worktree. |
| `budgets` | Par run (jetons, coût, durée) et par étape (itérations). Un coût inconnu bloque. |
| `hooks` | Neuf contrôles : globaux (`pre_tool`, `post_step`) et par étape. Un seul est en `on_fail: warn` (`lint`). |
| `mode` | `assist` (une personne, aidée de l'agent) et `delegate` (un conteneur). |
| `execution` | `runner: docker` ; `fallback: assist` rend l'étape à une personne si Docker manque. |
| `autonomy` | `review` par défaut, `readonly` pour la vérification (l'agent lit, ne modifie rien). |
| `loop` | `until` + `max_iterations` : l'agent est relancé avec l'erreur du contrôle, jusqu'au plafond. |
| `gate` | `human` et `quality`, avec `role` et `timeout`. |
| `policies` | `no_regression` (fournie par ASAC) et `release-gate.rego`, avec ses tests `opa`. |

## Les contrôles (hooks)

Ils sont lus depuis le dépôt principal et lancés **sur le worktree** (`ASAC_WORKTREE`).

| Hook | Vérifie | Bloque ? |
|---|---|---|
| `no-secrets` (global, avant) | aucun secret évident dans le dépôt | oui |
| `deps-allowed` (global, après) | chaque dépendance Maven et npm est dans `allowed-deps.txt` | oui |
| `spec-present` | `SPEC.md` a ses cinq sections | oui |
| `migration-ok` | une migration `V…` **et** son annulation `U…`, pas de `DROP`, pas de `NOT NULL` sans défaut, aucun fichier Java ou TypeScript touché | oui |
| `backend-tests` | `mvn test` | oui |
| `frontend-tests` | `npm test` | oui |
| `coverage` | couverture JaCoCo ≥ 80 % | oui |
| `contract` | chaque route appelée par le frontend est dans `openapi.yaml` | oui |
| `lint` | pas de `System.out` en production | **non** (`warn`) |

## Tester de bout en bout (parallélisme `backend ‖ frontend`, MCP Postgres, portail et `asac verify`)

```bash
export WORK="$(mktemp -d)/spring-angular-postgres"
cp -R examples/spring-angular-postgres "$WORK" && cd "$WORK"
cp asac.vars.yaml.example asac.vars.yaml
git init -q -b main && git add -A && git commit -qm "init spring-angular"
asac validate
asac plan -p feature                             # backend et frontend au même niveau (niveau 2)

# Terminal 1 : portail local (http://127.0.0.1:8080/)
asac portal --local --port 8080 --harness fake

# Terminal 2 : lancer un run avec parallélisme activé (ASAC_PARALLEL=2) et demande structurée
ASAC_PARALLEL=2 asac apply -p feature --harness fake --run-id sap1 \
  --request "Ajouter l'endpoint /api/v1/invoices et l'écran Angular associé"
```

Points clés à vérifier :
1. **Parallélisme** : après validation de `requirements` (`product_owner`) et `database` (`dba`), les étapes `backend` et `frontend` sont planifiées dans la même vague.
2. **MCP par étape** : seul l'agent `dba` reçoit le serveur MCP PostgreSQL restreint (audité `tools.exposed` dans l'onglet **Audit** du portail).
3. **Consultation des livrables & reprise** : dans le portail, clique **View** sur les livrables (`SPEC.md`, migrations Flyway `V…`/`U…`, `openapi.yaml`) dans **Deliverables** et la **Decision Room** ; en cas d'étape `failed`/`blocked`, utilise **Resume run** après correction.
4. **Livraison MR/PR & vérification centrale** : ajoute `deliver: true` + `forge_*` dans `asac.vars.yaml` pour ouvrir automatiquement la MR et sa gate de fusion ; puis lance `asac verify asac/sap1 --protected main` (voir [../PORTAL_E2E.md](../PORTAL_E2E.md)).

## Ce que le moteur applique aujourd'hui (voir [docs/project/status.md](../../docs/project/status.md))

| Clé | Comportement actuel |
|---|---|
| `knowledge` | Acceptée par le modèle, non injectée à l'agent (`ASAC027`). |
| `pipelines.<p>.specLevel` | Vérifié par `validate` (`ASAC026`), non imposé dynamiquement. |
| `pipelines.<p>.trigger` | Lu par `asac daemon` (`--enqueue` vers `asac worker`) ; ignoré par `asac apply`. |
| `gate: { type: automated }` | Implémentée dans le moteur (`policy:<nom>` avec escalade vers humain si preuve manquante ou plancher G11) ; cet exemple utilise `human` et `quality`. |
| `skills` de registre | Registre local signé disponible (`asac registry publish\|search\|install`) ; transport OCI distant absent. |

## Ce que le réseau du conteneur ne fait pas

Les étapes `mode: delegate` tournent dans un conteneur sans réseau par défaut, ce qui coupe aussi le
modèle. Pour un vrai agent, vous nommez un réseau Docker (`runner_network`) que **vous** réglez
(pare-feu, proxy) pour joindre la passerelle du modèle. ASAC ne filtre pas par domaine et n'audite
pas les refus réseau sous Docker. Voir `docs/guides/delegate.md`.
