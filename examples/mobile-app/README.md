# Exemple : application mobile (Flutter, iOS et Android)

Une application mobile avec un backend d'API existant. Ce que ce cas montre et que les autres ne
montrent pas : des **outils différents selon l'étape** (un IDE pour la conception, un outil sans
interface pour le code), des contrôles propres au mobile, et une **validation sur appareil réel**.

```bash
cd examples/mobile-app
asac validate                                    # 0 error(s), 0 warning(s)
asac plan -p feature                             # 5 étapes
cp asac.vars.yaml.example asac.vars.yaml
asac vars check
```

## Les pipelines

| Pipeline | Étapes | Ce qu'il montre |
|---|---|---|
| `feature` | `design` → `requirements` → `implementation` → `device_check` → `release` | Un outil non headless (IDE) sur la conception, `delegate` sur le code, une gate tenue par une personne **devant l'appareil**, une livraison aux magasins |
| `hotfix` | `fix` → `release` | Correctif d'une version publiée : pas de conception, pas d'appareil, un relecteur |

`asac validate` refuse un agent `delegate` dont l'outil n'est pas headless (`ASAC013`) : l'agent
`designer` (un IDE, `copilot`) reste en `assist`. C'est voulu.

## Les contrôles (hooks), testés sur un vrai projet Flutter

| Hook | Vérifie | Bloque ? |
|---|---|---|
| `no-secrets` (global) | pas de clé ni de mot de passe de signature dans le dépôt | oui |
| `design-present` | `DESIGN.md` couvre chargement, erreur, hors ligne, accessibilité, texte à 200 % | oui |
| `spec-present` | `SPEC.md` a des critères d'acceptation et dit un mot des permissions | oui |
| `flutter-analyze` | `flutter analyze --fatal-infos` | oui |
| `flutter-tests` | `flutter test` | oui |
| `a11y` | chaque `IconButton`/zone tactile a un libellé (`tooltip`, `Semantics`) | oui |
| `permissions` | aucune permission Android/iOS ajoutée sans être demandée dans `SPEC.md` | oui |
| `app-size` | taille du paquet Android sous le budget | **non** (`warn`) |
| `changelog` | `CHANGELOG.md` a une entrée pour la version de `pubspec.yaml` | oui |

La politique `mobile-budget.rego` juge le rapport de l'outil après chaque lancement de
`implementation` : un coût inconnu, ou un tour trop cher, bloque.

## Une preuve que ni un script ni un agent ne remplacent

`device_check` est une gate `human` tenue par le rôle `qa_engineer`. L'agent prépare une liste de
vérifications ; **une personne tient le téléphone** et approuve un commit précis (`actionDigest` G1).

## Tester de bout en bout (multi-outils, budget Rego et portail)

```bash
export WORK="$(mktemp -d)/mobile-app"
cp -R examples/mobile-app "$WORK" && cd "$WORK"
cp asac.vars.yaml.example asac.vars.yaml
git init -q -b main && git add -A && git commit -qm "init mobile-app"
asac validate                                    # vérifie aussi ASAC013 (IDE interdit en delegate)

# Terminal 1 : portail local (http://127.0.0.1:8080/)
asac portal --local --port 8080 --harness fake

# Terminal 2 : démarrer un run mobile
asac apply -p feature --harness fake --run-id mob1 \
  --request "Ajouter l'écran de réception de virement avec mode hors ligne"
```

Points clés à tester :
1. **Multi-harnais** : `design` reste en `assist` (IDE `copilot`), `implementation` tourne en `delegate` (`claude-code`). Passer `design` en `delegate` provoque l'erreur statique `ASAC013`.
2. **Relecture des livrables** : dans le portail (**Decision Room** et **Deliverables**), clique sur **View** pour inspecter `DESIGN.md`, `SPEC.md`, `CHANGELOG.md` et les écrans Flutter avant de signer `device_check`.
3. **Politique de budget** : `mobile-budget.rego` bloque si le coût est inconnu ou dépasse le seuil du tour.
4. **Reprise & vérification centrale** : si une étape échoue (`failed`/`blocked`), clique **Resume run** dans le portail après correction ; vérifie la branche produite avec `asac verify asac/mob1 --protected main --pipeline feature` (voir [../PORTAL_E2E.md](../PORTAL_E2E.md)).

## Ce que le moteur applique aujourd'hui (voir [docs/project/status.md](../../docs/project/status.md))

| Clé | Comportement actuel |
|---|---|
| `knowledge` | Acceptée par le modèle, non injectée à l'agent (`ASAC027`). |
| `pipelines.<p>.specLevel` | Vérifié par `validate` (`ASAC026`), non imposé dynamiquement. |
| `pipelines.<p>.trigger` | Lu par `asac daemon` (`--enqueue` vers `asac worker`) ; ignoré par `asac apply`. |
| `gate: { type: automated }` | Implémentée dans le moteur (`policy:<nom>` avec escalade vers humain si preuve manquante ou plancher G11) ; `device_check` reste volontairement `human`. |
| Livraison MR/PR (`deliver: true`) | Active push, ouverture MR et gate humaine `gate_<run>__merge` (voir [../PORTAL_E2E.md](../PORTAL_E2E.md), Scénario B). |

## Ce que le réseau du conteneur ne fait pas

Les étapes `mode: delegate` tournent dans un conteneur sans réseau par défaut, ce qui coupe aussi le
modèle. Pour un vrai agent, vous nommez un réseau Docker (`runner_network`) que **vous** réglez
(pare-feu, proxy) pour joindre la passerelle du modèle. ASAC ne filtre pas par domaine et n'audite
pas les refus réseau sous Docker. Voir `docs/guides/delegate.md`.
