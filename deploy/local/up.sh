#!/usr/bin/env bash
# Bring up the whole platform on a local kind cluster:
#   kind cluster (3 "zones") -> load images -> infra (Postgres, Redis, LocalStack)
#   -> Secrets from .env -> helm install orders/payments/notify.
#
# Usage (from the repo root):
#   docker compose build            # builds orders-svc:local, payments-svc:local, notify-svc:local
#   deploy/local/up.sh
#   deploy/local/down.sh            # delete the cluster
#
# Idempotent: re-running upgrades the releases and re-applies everything.
# Secrets are built from .env here and never printed or written to disk.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CLUSTER=eks-platform
APPS_NS=apps
INFRA_NS=infra
IMAGES=(orders-svc:local payments-svc:local notify-svc:local)
KCTX="kind-${CLUSTER}"
k() { kubectl --context "$KCTX" "$@"; }
log() { printf '\n==> %s\n' "$*"; }

for bin in kind kubectl helm docker; do
  command -v "$bin" >/dev/null || { echo "missing: $bin" >&2; exit 1; }
done
[[ -f "$ROOT/.env" ]] || { echo "missing $ROOT/.env (cp .env.example .env and set passwords)" >&2; exit 1; }

# .env holds plain KEY=VALUE lines.
set -a; # shellcheck disable=SC1091
source "$ROOT/.env"; set +a
: "${POSTGRES_USER:?}" "${POSTGRES_PASSWORD:?}" "${POSTGRES_DB:?}" "${REDIS_PASSWORD:?}"
# payments-svc's own Postgres role (created by its Helm hook). Optional in .env;
# otherwise derived from POSTGRES_PASSWORD, so re-runs keep the same value.
PAYMENTS_DB_PASSWORD="${PAYMENTS_DB_PASSWORD:-$(printf '%s' "payments:${POSTGRES_PASSWORD}" | sha256sum | cut -c1-32)}"

log "kind cluster ${CLUSTER}"
if kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  echo "exists"
else
  kind create cluster --config "$ROOT/deploy/local/kind-cluster.yaml" --wait 120s
fi

log "load images into the cluster"
for img in "${IMAGES[@]}"; do
  docker image inspect "$img" >/dev/null 2>&1 || { echo "image $img not built (docker compose build)" >&2; exit 1; }
  kind load docker-image "$img" --name "$CLUSTER"
done

log "namespaces"
k apply -f - <<EOF
apiVersion: v1
kind: Namespace
metadata: {name: ${APPS_NS}}
EOF

# Values arrive on stdin (--from-env-file=/dev/stdin), so they never appear
# on a command line (ps) or in a file. create --dry-run | apply = idempotent.
apply_secret() { # ns name < KEY=VALUE lines on stdin
  k -n "$1" create secret generic "$2" --from-env-file=/dev/stdin --dry-run=client -o yaml | k apply -f - >/dev/null
  echo "secret $1/$2 applied"
}

log "infra secrets + LocalStack init script"
k apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Namespace
metadata: {name: ${INFRA_NS}}
EOF
printf 'POSTGRES_USER=%s\nPOSTGRES_PASSWORD=%s\nPOSTGRES_DB=%s\n' "$POSTGRES_USER" "$POSTGRES_PASSWORD" "$POSTGRES_DB" | apply_secret "$INFRA_NS" postgres
printf 'password=%s\n' "$REDIS_PASSWORD" | apply_secret "$INFRA_NS" redis
k -n "$INFRA_NS" create configmap localstack-init \
  --from-file="$ROOT/localstack/init/ready.d/01-orders-messaging.sh" --dry-run=client -o yaml | k apply -f -

log "infra: Postgres, Redis, LocalStack"
k apply -f "$ROOT/deploy/local/infra.yaml"
k -n "$INFRA_NS" rollout status statefulset/postgres --timeout=180s
k -n "$INFRA_NS" rollout status deploy/redis --timeout=120s
k -n "$INFRA_NS" rollout status deploy/localstack --timeout=300s   # Ready = init script succeeded

log "app secrets"
PG="postgres.${INFRA_NS}.svc.cluster.local:5432"
RD="redis.${INFRA_NS}.svc.cluster.local:6379"
printf 'database-url=postgresql+asyncpg://%s:%s@%s/%s\nredis-url=redis://:%s@%s/0\n' \
  "$POSTGRES_USER" "$POSTGRES_PASSWORD" "$PG" "$POSTGRES_DB" "$REDIS_PASSWORD" "$RD" | apply_secret "$APPS_NS" orders-svc-secrets
printf 'database-url=postgresql+asyncpg://payments_app:%s@%s/payments\nadmin-database-url=postgresql+asyncpg://%s:%s@%s/postgres\n' \
  "$PAYMENTS_DB_PASSWORD" "$PG" "$POSTGRES_USER" "$POSTGRES_PASSWORD" "$PG" | apply_secret "$APPS_NS" payments-svc-secrets
printf 'redis-url=redis://:%s@%s/1\n' "$REDIS_PASSWORD" "$RD" | apply_secret "$APPS_NS" notify-svc-secrets

log "helm releases"
for svc in orders payments notify; do
  helm --kube-context "$KCTX" upgrade --install "${svc}-svc" "$ROOT/charts/microservice" \
    --namespace "$APPS_NS" \
    -f "$ROOT/deploy/${svc}.yaml" -f "$ROOT/deploy/local/kind.yaml" \
    --wait --timeout 5m
done

log "done"
k -n "$APPS_NS" get pods -o wide
