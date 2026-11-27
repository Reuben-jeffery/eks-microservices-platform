# microservice Helm chart

One reusable chart for all three services. Each service passes its own values file, and an optional environment overlay sits on top:

```bash
helm upgrade --install orders-svc charts/microservice -n apps \
  -f deploy/orders.yaml \
  -f deploy/local/kind.yaml      # environment overlay (kind); omit or swap for EKS
```

## What it renders

| Resource | Details |
|---|---|
| **Deployment** | 2 replicas by default. Rolling update with `maxSurge: 1` and `maxUnavailable: 0`. A config checksum annotation restarts the pods when the ConfigMap changes |
| Liveness probe | `GET /healthz` (process only, so a database outage doesn't restart pods) |
| Readiness probe | `GET /readyz` (dependencies; on `503` the pod is taken out of the Service) |
| Resources | CPU and memory **requests and limits**, on the init container too |
| Security | Pod: `runAsNonRoot`, UID/GID 10001, `RuntimeDefault` seccomp. Container: no privilege escalation, **read-only root filesystem** (with a writable `/tmp` emptyDir), all capabilities dropped. No service account token is mounted |
| Topology spread | Across `topology.kubernetes.io/zone`, then across `kubernetes.io/hostname`. `ScheduleAnyway` makes it best effort, so a single-zone cluster still schedules |
| Init container (optional) | `migration.command` runs with the same image, env and securityContext; orders-svc uses it for `alembic upgrade head` |
| **PodDisruptionBudget** | `maxUnavailable: 1`, which never blocks a node drain, plus `unhealthyPodEvictionPolicy: AlwaysAllow` |
| DB bootstrap hook (optional) | `dbBootstrap`: a **pre-install/pre-upgrade** Job that runs before the app, under its own ServiceAccount `<fullname>-db-bootstrap` (an earlier hook, weight -10). Its config is inline, because the release's ConfigMap doesn't exist yet; it gets the same securityContext and resources as the app. payments-svc uses it to create its database and role |
| **Service** | ClusterIP, port 80 → named port `http` (8000) |
| **ServiceAccount** | Per service, with `annotations` available for IRSA (EKS Pod Identity needs none) |
| **ConfigMap** | `config:` map → loaded with `envFrom` |
| Secret **reference** | `secret.name` and `secret.env: {ENV_VAR: key}` → `secretKeyRef`. The chart **never creates or contains secrets** |

## Values

The defaults and their comments are in [`values.yaml`](values.yaml). Every value is checked against [`values.schema.json`](values.schema.json) by `helm lint`, `template` and `install`, which rejects:
- typos (unknown top-level keys) and a missing `image.repository`;
- invalid env var names in `config`;
- `runAsNonRoot: false` and `allowPrivilegeEscalation: true`;
- a probe path without a leading `/`.

The templates also refuse two combinations:
- setting both `minAvailable` and `maxUnavailable` on the PDB;
- `secret.env` without `secret.name`, or `migration.enabled` without a command.

| Service file | Highlights |
|---|---|
| [`deploy/orders.yaml`](../../deploy/orders.yaml) | Alembic init container; Secret `orders-svc-secrets` (`DATABASE_URL`, `REDIS_URL`) |
| [`deploy/payments.yaml`](../../deploy/payments.yaml) | Secret `payments-svc-secrets` (`DATABASE_URL`); payment simulation config |
| [`deploy/notify.yaml`](../../deploy/notify.yaml) | Secret `notify-svc-secrets` (`REDIS_URL`); smaller resources |
| [`deploy/local/kind.yaml`](../../deploy/local/kind.yaml) | Overlay: `image.tag: local`; LocalStack endpoint and its dummy credentials |

## Checks

```bash
charts/microservice/check.sh                            # no cluster needed
charts/microservice/check.sh --server kind-eks-platform # + server-side dry run
```

1. **`helm lint --strict`** for each service, with and without the kind overlay.
2. **`helm template` + [`check_manifests.py`](check_manifests.py)**, which asserts on the rendered YAML:
   - probe paths, and resources on every container;
   - non-root and locked-down security contexts;
   - a zone spread whose selector matches the pods;
   - at least 2 replicas and a PDB selecting the pods;
   - Service selector and port;
   - config through the ConfigMap, and the secret env vars only through `secretKeyRef` (never in the ConfigMap, no `user:pass@` URLs);
   - the orders-svc migration init container.
3. **Negative tests:** 11 bad value sets that must be rejected (including `dbBootstrap` without a command or without `secret.name`), plus 1 valid PDB switch that must be accepted.
   - The render assertions also check the payments hook: hook types and weights, its ServiceAccount, the inline config, and secret vars only through `secretKeyRef`.
4. **Optional:** `kubectl apply --dry-run=server`, which validates against the real API server and its admission controllers.
