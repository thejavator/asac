# Exemple : site e-commerce PHP (Symfony)

Un site qui **touche à l'argent**. Ce que ce cas montre et que les autres ne montrent pas : un
pipeline à part pour tout changement de **paiement ou de prix**, avec des contrôles bloquants
supplémentaires et des rôles qui ne se confondent pas, plus des audits SEO et performance en
parallèle.

```bash
cd examples/php-ecommerce
asac validate                                    # 0 error(s), 0 warning(s)
asac plan -p payment-change
cp asac.vars.yaml.example asac.vars.yaml
asac vars check
```

## Les pipelines

| Pipeline | Étapes | Ce qu'il montre |
|---|---|---|
| `feature` | `requirements` → `implementation` → (`seo` ‖ `performance`) → `compliance` → `release` | Audits en parallèle, rôles marketing / tech lead / conformité / direction |
| `payment-change` | `requirements` → `payment-implementation` → `security-review` → `compliance` → `release` | Contrôles bloquants (montants, SQL, périmètre), **pas de repli vers une personne** (`fallback` absent), gate **qualité** tenue par la sécurité |
| `hotfix` | `fix` → `ship` | Correction d'un défaut visible, hors paiement |

`payment-implementation` est en `delegate` **sans** `fallback: assist` : un paiement ne se « fait pas
à la main » si Docker est absent, l'étape se bloque.

## Les contrôles (hooks)

| Hook | Vérifie | Bloque ? |
|---|---|---|
| `no-secrets` (global, avant) | pas de clé de production (`sk_live_…`), de clé privée, de mot de passe de base | oui |
| `no-debug` (global, après) | pas de `var_dump`, `dd`, `die` dans `src/` | oui |
| `spec-present` | critères d'acceptation et les trois impacts (prix, stock, données personnelles) | oui |
| `phpunit` / `phpstan` | PHPUnit et PHPStan | oui |
| `sql-safe` | pas de SQL construit par concaténation ou interpolation | oui |
| `money-types` | aucun montant en `float` dans `src/Payment` et `src/Pricing` (les commentaires sont ignorés) | oui |
| `payment-scope` | un changement de paiement ne sort pas de `src/Payment`, `src/Pricing` et leurs tests ; aucune clé de production | oui |
| `seo-check`, `perf-check` | `<title>`, URL canonique ; une requête dans une boucle | **non** (`warn`) |

## Séparation des tâches

Dans `payment-change`, la gate de la revue de sécurité est tenue par `security_officer`. Le product
owner qui a demandé le changement ne peut pas l'approuver : `asac approve` rend le code 3, et le
portail refuse côté serveur (`403` + `gate.denied`). Avec l'option **quatre yeux** (`four_eyes: true`
dans le profil gouvernance L0/G0), le lanceur du run ne peut pas non plus approuver seul la fusion.

## Tester de bout en bout (`payment-change`, séparation des rôles et portail)

```bash
export WORK="$(mktemp -d)/php-ecommerce"
cp -R examples/php-ecommerce "$WORK" && cd "$WORK"
cp asac.vars.yaml.example asac.vars.yaml
git init -q -b main && git add -A && git commit -qm "init php-ecommerce"
asac validate

# Terminal 1 : portail local (http://127.0.0.1:8080/)
asac portal --local --port 8080 --harness fake

# Terminal 2 : démarrer un changement de paiement
asac apply -p payment-change --harness fake --run-id pay1 \
  --request "Ajouter l'arrondi centime sur la remise panier (src/Pricing)"
```

Points clés à tester :
1. **Hooks métier** : introduire un `float` dans `src/Payment/` ou une concaténation SQL déclenche `money-types` / `sql-safe` (code `3`) ; modifier un fichier hors `src/Payment`/`src/Pricing` déclenche `payment-scope`.
2. **Séparation des tâches** : tente d'approuver `gate_pay1_security-review` en tant que `product_owner` → refusé (`exit 3` en CLI, `403` + `gate.denied` dans le portail).
3. **Absence de `fallback: assist`** : si `runner_kind: docker` n'est pas disponible sur `payment-implementation`, l'étape se bloque (pas de repli manuel sur du code de paiement).
4. **Lecture des livrables & vérification centrale** : relis les fichiers modifiés via **View** dans la Decision Room, puis exécute `asac verify asac/pay1 --protected main --pipeline payment-change` (et [../PORTAL_E2E.md](../PORTAL_E2E.md) pour bundles signés et attestations DSSE).

## Ce que le moteur applique aujourd'hui (voir [docs/project/status.md](../../docs/project/status.md))

| Clé | Comportement actuel |
|---|---|
| `knowledge` | Acceptée par le modèle, non injectée à l'agent (`ASAC027`). |
| `pipelines.<p>.specLevel` | Vérifié par `validate` (`ASAC026`), non imposé dynamiquement. |
| `pipelines.<p>.trigger` | Lu par `asac daemon` (`--enqueue` vers `asac worker`) ; ignoré par `asac apply`. |
| `gate: { type: automated }` | Implémentée dans le moteur (`policy:<nom>`, bloquée si plancher G11 exige `human`) ; cet exemple utilise `human` et `quality`. |
| Livraison MR/PR (`deliver: true`) | Active push, ouverture MR et gate humaine `gate_<run>__merge` avec `actionDigest` (voir [../PORTAL_E2E.md](../PORTAL_E2E.md), Scénario B). |

## Ce que le réseau du conteneur ne fait pas

Les étapes `mode: delegate` tournent dans un conteneur sans réseau par défaut, ce qui coupe aussi le
modèle. Pour un vrai agent, vous nommez un réseau Docker (`runner_network`) que **vous** réglez
(pare-feu, proxy) pour joindre la passerelle du modèle. ASAC ne filtre pas par domaine et n'audite
pas les refus réseau sous Docker. Voir `docs/guides/delegate.md`.
