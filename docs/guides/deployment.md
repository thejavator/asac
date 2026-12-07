# Deploying the portal and the daemon

ASAC ships one container image. The same image runs the CLI, the portal (`asac portal`) and the webhook daemon (`asac daemon`). Nothing in it is tied to a vendor: identity is any standard OIDC provider, state is SQLite or Postgres, notifications are configured by URL.

## Two ways to run

| | Developer's machine | Organisation platform |
|---|---|---|
| Portal | `asac portal --local`: no sign-in, `127.0.0.1` only, reads the state the CLI writes. A viewer of local state, not an enterprise portal | `asac portal --data <dir> --project ID=PATH`, behind TLS, with an OIDC provider. Projects stay apart |
| State | SQLite | PostgreSQL |
| Where the agent works | A local worktree, local Docker, local Kubernetes or `srt` | A runner the organisation manages: Docker or Kubernetes. Micro-VMs and sandbox clouds (Daytona, Modal) are planned, not built |
| Started by | The developer | A webhook from Jira, GitHub or GitLab, or the portal |

The portal never connects to a developer's machine. A developer's local runs do not show up in the
organisation portal unless they are pushed and reported outbound. Hosted work starts from the forge
and the tracker. What is proven for each runner: [Status](../project/status.md).

Options and variables: [Portal and daemon](../reference/portal.md).

## What you need

| Need | Choice |
|---|---|
| Identity | Any OIDC provider. Set `ASAC_OIDC_ISSUER`, `ASAC_OIDC_CLIENT_ID`, `ASAC_OIDC_REDIRECT_URI`, optionally `ASAC_OIDC_CLIENT_SECRET` and `ASAC_OIDC_ROLES_CLAIM`. |
| State | `ASAC_STATE_URL=postgresql://…` for a team. Without it, SQLite under `ASAC_STATE_DIR`. |
| Project files | `asac.yaml` and `.asac/` mounted at `/project`. |
| TLS | Terminated by your reverse proxy or ingress. The portal sets secure cookies and HSTS. |
| Webhooks | `ASAC_WEBHOOK_SECRET` for the HMAC check on `/webhooks/jira`. |
| Notifications | Optional `ASAC_NOTIFY`, see [Notifications](notifications.md). |

Both services answer `GET /healthz` for liveness and readiness probes. It returns no data.

## One VM with Docker Compose

```bash
cp .env.example .env     # fill in the values
docker compose up -d --build
```

`compose.yaml` starts Postgres, the portal and the daemon. Ports are bound to `127.0.0.1`: put your TLS proxy in front. Set `ASAC_PROJECT` to the directory that holds your `asac.yaml`, and `ASAC_PORTAL_PORT` / `ASAC_DAEMON_PORT` if the defaults (8080, 8090) are taken.

## Trying it without sign-in

To look at the portal in Docker before you have an identity provider, set `ASAC_ENV=dev` instead of the OIDC variables. The portal then offers four test personas (`po`, `auditor`, `dev`, `admin`) and no password. **Never expose it:** anyone who reaches the port can sign in as an admin.

```yaml
# compose.dev.yaml: portal and Postgres, for a trial only
services:
  postgres:
    image: postgres:16-alpine
    environment: { POSTGRES_USER: asac, POSTGRES_PASSWORD: trial, POSTGRES_DB: asac }
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U asac"], interval: 3s, retries: 20 }
  portal:
    build: .
    command: ["portal", "--host=0.0.0.0", "--port=8080", "--data=/state/portal", "--project=demo=/project/asac.yaml"]
    environment:
      ASAC_ENV: dev
      ASAC_STATE_URL: postgresql://asac:trial@postgres:5432/asac
      ASAC_STATE_DIR: /state
    volumes: [ "./examples/payments-service:/project:ro", "state:/state" ]
    ports: ["127.0.0.1:18090:8080"]
    depends_on: { postgres: { condition: service_healthy } }
volumes: { state: {} }
```

```bash
docker compose -f compose.dev.yaml up -d --build
open "http://127.0.0.1:18090/app/"       # pick a persona
```

Before you start, check that the port you publish is free (`lsof -nP -iTCP:18090 -sTCP:LISTEN`). A forgotten portal on the same port answers in its place, and the symptom looks like a failure of the new one.

A run started by the CLI with the same `ASAC_STATE_URL` and `ASAC_PROJECT=demo` appears in this portal, and a gate decided there is seen by the CLI.

The image has no `git`. The portal and the daemon do not need it, but a run that works in its own worktree does: `asac apply` in this image refuses it ("git is not installed") unless the harness is `fake`. Run real work from a machine that has git, with `ASAC_STATE_URL` pointing at the same database.

## Kubernetes or OpenShift

`deploy/kubernetes/asac.yaml` has a Secret, two Deployments, two Services and an Ingress. It sets no fixed user id, drops all capabilities and uses a read-only root filesystem for the portal, so it runs under OpenShift's restricted policy. On OpenShift, replace the Ingress with a Route.

Before applying:

1. Push the image to your registry and replace `ghcr.io/example/asac`.
2. Replace the Secret values (or create the Secret from your secret manager).
3. Create a PersistentVolumeClaim named `asac-project` holding the project files, or swap that volume for a git-sync sidecar.
4. Replace the host name `asac.example.com`.

The manifests are checked for well-formed YAML by the test suite. They have not been applied to a cluster: see [Status](../project/status.md).

## Behind a reverse proxy

The portal rate-limits login by client address. Behind a proxy every request appears to come from the proxy, so limits are shared by all users. Keep the proxy's own rate limiting enabled until trusted-proxy support lands.
