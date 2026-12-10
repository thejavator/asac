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
| [enterprise-showcase/README.md](enterprise-showcase/README.md) | **Exemple vitrine complet (Ticket → PR → Fusion)** : `asac.yaml` contenant toutes les nouvelles features (`trigger` GitHub, `scope.denyWritePaths`, `loop`, `gate: automated`, `review` readonly, `bugfix-tdd`, graphe L2 `autofix-graph`, `evals/`, `deliver: true`, exemple `routing:` L4) |
| [sdd-studio-demo/README.md](sdd-studio-demo/README.md) | **Phases 2 bis & 5 (`Specs & Chat`, Mémoire L9, Routage L4 & Proxy)** : `grill-me` IA readonly (`claude --permission-mode plan` / API), composition multi-skills `agent.skills: [grill-me, write-a-prd, vertical-slice]`, approbation Mémoire L9, `asac models list\|test` et sidecar gouverné `asac proxy` (DLP, budget HTTP `429`, métriques P8) |
| [multirepo-product/README.md](multirepo-product/README.md) | **Phases 0, 2, 3 & 4 (Portail UX, Onboarding Day-0, Multi-dépôts L5 & Web ↔ CLI)** : 2 dépôts (`billing-api` Wave 1 → `checkout-web` Wave 2), `product.yaml`, verrou `merge_after`, **Onboard new project**, FinOps `/costs`, Admin 7 onglets, **Take over in CLI** (`asac login` / `asac checkout` / `asac submit --remote`) |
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
| Refonte UX Portail shadcn (Projets Grid/Table, Costs & Budgets FinOps, Inbox pleine largeur, Settings 4 onglets, Admin 7 onglets) — **Phase 0** | [multirepo-product/README.md](multirepo-product/README.md) (Scénario 1) |
| Multi-projets Postgres, Worker dynamique `--multi-project` & Kubernetes (`deploy/kubernetes/asac.yaml`) — **Phase 1** | [DOCKER_E2E.md](DOCKER_E2E.md) & [multirepo-product/README.md](multirepo-product/README.md) |
| Registre OCI (`OciRegistry`) & Day-0 Onboarding Web (`bootstrap` / `sdd-feature`) — **Phase 2** | [multirepo-product/README.md](multirepo-product/README.md) (Scénario 2) |
| Atelier SDD (`Specs & Chat` + `grill-me` IA readonly), composition `agent.skills` & Mémoire gouvernée L9 — **Phase 2 bis** | [sdd-studio-demo/README.md](sdd-studio-demo/README.md) (Scénario 1) |
| Produits & Initiatives Multi-dépôts L5 (`product.yaml`, vagues topologiques, verrou `merge_after`) — **Phase 3** | [multirepo-product/README.md](multirepo-product/README.md) (Scénario 3) |
| Symétrie Web ↔ CLI sous R1 (**Take over in CLI**, `asac login`, `asac checkout`, `asac submit --remote`) — **Phase 4** | [multirepo-product/README.md](multirepo-product/README.md) (Scénario 4) |
| Routage multi-modèles L4 (`routing:`, G6 `critic.distinct`, `asac models list\|test`) & sidecar gouverné `asac proxy` — **Phase 5** | [sdd-studio-demo/README.md](sdd-studio-demo/README.md) (Scénario 2) & [DOCKER_E2E.md](DOCKER_E2E.md) |
