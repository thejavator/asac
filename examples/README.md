# Exemples et runbooks ASAC

Ce dossier regroupe les projets d'exemple et les runbooks de test de bout en bout d'ASAC.
Pour savoir exactement ce qui est **Proven** (testé contre le système réel) ou **Works** (testé avec doubles / dépôts locaux), consulte [docs/project/status.md](../docs/project/status.md).

> **Rendre `asac` disponible dans ta session terminal** :
> ```bash
> export PATH="/Users/elmehditahri/workspace/perso/projects/asac/.venv/bin:$PATH"
> # ou depuis la racine du dépôt :
> export PATH="$(pwd)/.venv/bin:$PATH"
> ```

## Index des runbooks

| Fichier / Exemple | Ce qu'il permet de tester de bout en bout |
|---|---|
| [enterprise-showcase/README.md](enterprise-showcase/README.md) | **Exemple vitrine complet (Ticket → PR → Fusion)** : `asac.yaml` contenant toutes les nouvelles features (`trigger` GitHub, `scope.denyWritePaths`, `loop`, `gate: automated`, `review` readonly, `bugfix-tdd`, graphe L2 `autofix-graph`, `evals/`, `deliver: true`) |
| [DOCKER_E2E.md](DOCKER_E2E.md) | **Stack 100 % Docker, Zéro CLI développeur** : `compose.docker-e2e.yaml` (`postgres` + `portal --enqueue` sans `docker.sock` + `daemon --enqueue` + `worker` isolé lançant des conteneurs éphémères `asac-agent:0.1.0`), `asac.docker.yaml` |
| [PORTAL_E2E.md](PORTAL_E2E.md) | **Runbook maître** : portail `--local` et multi-projets, prévisualisation inline des livrables (**View**), reprise d'un run en échec (**Resume run**), livraison MR/PR (`deliver: true`), gouvernance L0/G0 (plancher, `gate.stale`, G12), `bugfix-tdd` (`denyWritePaths`), `asac eval run`, vérification centrale (`asac verify`, bundles signés Ed25519, traces chaînées V4, attestations DSSE V5), `asac registry`, expressivité L1–L2 et concurrence L5 bis |
| [real-tools/RUNBOOK.md](real-tools/RUNBOOK.md) | Exécution réelle avec Claude Code (`claude -p`), sandbox OS `srt` (macOS), boucles `loop`, rejet + relance, soumission manuelle, portail `--local`, `asac verify` et attestations |
| [payments-service/README.md](payments-service/README.md) | Parcours C complet : webhook Jira (`Story` + label `asac-enabled`), `asac daemon --enqueue`, `asac worker`, livraison MR/PR, gate `quality` Rego et gouvernance d'organisation (L0/G0) |
| [spring-angular-postgres/README.md](spring-angular-postgres/README.md) | Pipeline à 6 étapes avec parallélisme (`backend` ‖ `frontend`), serveur MCP PostgreSQL en lecture seule (`dba`), gate `quality` Rego, livraison et relecture des livrables dans le portail |
| [php-ecommerce/README.md](php-ecommerce/README.md) | Pipeline critique `payment-change` sans `fallback: assist`, séparation des tâches (`product_owner` ≠ `security_officer`), hooks métier (`money-types`, `sql-safe`, `payment-scope`) et vérification centrale |
| [mobile-app/README.md](mobile-app/README.md) | Multi-outils (`copilot` en `assist` pour `design`, `claude-code` en `delegate` pour `implementation`), gate humaine sur appareil réel (`qa_engineer`), budget Rego `mobile-budget.rego` |

## Matrice rapide « Quelle fonctionnalité tester où ? »

| Fonctionnalité | Où la tester |
|---|---|
| Parcours A/B (assisté, `claude -p`, `autorun`, sandbox `srt`) | [real-tools/RUNBOOK.md](real-tools/RUNBOOK.md) & [PORTAL_E2E.md](PORTAL_E2E.md) (Scénarios A & H) |
| Portail web : Decision Room, bouton **View** livrables, **Resume run** | [PORTAL_E2E.md](PORTAL_E2E.md) (Scénario A) |
| Parcours C : webhook Jira/GitHub/GitLab → daemon `--enqueue` → worker → MR/PR → fusion → ticket | [enterprise-showcase/README.md](enterprise-showcase/README.md), [PORTAL_E2E.md](PORTAL_E2E.md) (Scénarios B & C) & [payments-service/README.md](payments-service/README.md) |
| Gouvernance L0 / G0 : plancher d'organisation, `actionDigest`, `gate.stale`, 4-yeux, refus jeton de service (G12), gate `automated` | [PORTAL_E2E.md](PORTAL_E2E.md) (Scénarios B & C) & [php-ecommerce/README.md](php-ecommerce/README.md) |
| Confinement `scope.denyWritePaths` & Golden Path `bugfix-tdd` | [PORTAL_E2E.md](PORTAL_E2E.md) (Scénario D) |
| Évaluations de non-régression `asac eval run` | [PORTAL_E2E.md](PORTAL_E2E.md) (Scénario D) |
| Vérification centrale `asac verify`, bundles Ed25519 (`--bundle`/`--pubkey`), traces chaînées V4, attestations DSSE V5 (`asac attest verify`) | [PORTAL_E2E.md](PORTAL_E2E.md) (Scénario E) & [real-tools/RUNBOOK.md](real-tools/RUNBOOK.md) |
| Registre d'entreprise signé (`asac registry publish\|search\|install`) | [PORTAL_E2E.md](PORTAL_E2E.md) (Scénario F) |
| Concurrence multi-runs L5 bis, empreintes Git, rebase sur base mouvante | [PORTAL_E2E.md](PORTAL_E2E.md) (Scénario G) |
| Expressivité L1–L2 : checkpoints, `fork`/`rewind` (G1), graphe `next`/`when`/`maxVisits`/`goalGate` (`ASAC030`) | [PORTAL_E2E.md](PORTAL_E2E.md) (Scénario G) |
| Parallélisme intra-run (`backend` ‖ `frontend`) & MCP par étape | [spring-angular-postgres/README.md](spring-angular-postgres/README.md) |
| Multi-harnais (IDE + headless) & validation sur appareil réel | [mobile-app/README.md](mobile-app/README.md) |
