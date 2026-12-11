# ASAC on Kubernetes / OpenShift (Production & Kind Validation Guide)

This folder ships plain Kubernetes manifests ([asac.yaml](./asac.yaml)) compatible with standard Kubernetes (`kind`, `k3s`, EKS, GKE, AKS) and OpenShift (no privileged mode, `runAsNonRoot: true`, `seccompProfile: RuntimeDefault`, optional arbitrary UID via `ASAC_RUNNER_K8S_UID=openshift`).

## Architecture deployed

- **`asac-portal` (2 replicas, HA)**: read-only `/project`, zero cluster RBAC (`automountServiceAccountToken: false`), delegates all execution via PostgreSQL (`--enqueue`). All portal stores (state, jobs, projects, admin, L5 products, L9 SDD memory) share PostgreSQL when `ASAC_STATE_URL` is set.
- **`asac-daemon` (1 replica)**: receives GitHub/GitLab/Jira webhooks and enqueues runs.
- **`asac-worker` (2 replicas, dynamic multi-project pool)**: least-privilege `Role` (`pods` + `pods/exec` only, zero Secret read access), spawns one hardened ephemeral pod per delegated step via `KubernetesRunner`.
- **`asac-step-isolation` (`NetworkPolicy`)**: default-deny ingress, allows DNS + HTTPS egress while blocking cloud metadata (`169.254.0.0/16`) and RFC-1918 internal ranges.

## Validate on a local `kind` cluster

```bash
# 1. Create a local cluster
kind create cluster --name asac-e2e

# 2. Build and load the ASAC + agent images
docker build --target runtime -t ghcr.io/example/asac:0.1.0 .
docker build -f docker/agent/Dockerfile -t ghcr.io/example/asac-agent:0.1.0 .
kind load docker-image ghcr.io/example/asac:0.1.0 --name asac-e2e
kind load docker-image ghcr.io/example/asac-agent:0.1.0 --name asac-e2e

# 3. Apply manifests (replace placeholder secrets first)
kubectl apply -f deploy/kubernetes/asac.yaml

# 4. Run the opt-in real-cluster E2E test suite
ASAC_TEST_K8S_LIVE=1 ASAC_K8S_NAMESPACE=asac ASAC_K8S_IMAGE=python:3.13-slim \
  pytest tests/test_k8s_live.py -v
```
