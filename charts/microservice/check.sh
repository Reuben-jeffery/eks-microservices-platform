#!/usr/bin/env bash
# Static checks for the microservice chart. No cluster needed, except the
# optional server-side dry run (pass --server with a kube context).
#
#   charts/microservice/check.sh                       # lint + template + assertions + negative tests
#   charts/microservice/check.sh --server kind-eks-platform
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CHART="$ROOT/charts/microservice"
SERVICES=(orders payments notify)
SERVER_CTX=""
[[ "${1:-}" == "--server" ]] && SERVER_CTX="${2:?kube context}"
fail=0
pass() { printf '  PASS  %s\n' "$*"; }
bad()  { printf '  FAIL  %s\n' "$*"; fail=1; }

echo "== helm lint --strict"
for svc in "${SERVICES[@]}"; do
  for overlay in "" "$ROOT/deploy/local/kind.yaml"; do
    args=(-f "$ROOT/deploy/$svc.yaml"); [[ -n "$overlay" ]] && args+=(-f "$overlay")
    label="$svc${overlay:+ + kind overlay}"
    if out=$(helm lint "$CHART" --strict "${args[@]}" 2>&1); then pass "$label"; else bad "$label"; echo "$out"; fi
  done
done

echo "== helm template + assertions"
for svc in "${SERVICES[@]}"; do
  rendered=$(helm template "$svc-svc" "$CHART" --namespace apps -f "$ROOT/deploy/$svc.yaml" -f "$ROOT/deploy/local/kind.yaml")
  if python3 "$CHART/check_manifests.py" "$svc" <<<"$rendered"; then
    pass "$svc: probes, resources, non-root, zone spread, PDB, Service, SA, ConfigMap + Secret refs, hooks"
  else bad "$svc rendered manifests"; fi
done

echo "== negative tests (must be rejected)"
neg() { # description, helm template args...
  local desc="$1"; shift
  if helm template t "$CHART" "$@" >/dev/null 2>&1; then bad "accepted: $desc"; else pass "rejected: $desc"; fi
}
neg "no image.repository"                     --set image.repository=
neg "both minAvailable and maxUnavailable"    -f "$ROOT/deploy/orders.yaml" --set podDisruptionBudget.minAvailable=1
neg "secret.env without secret.name"          -f "$ROOT/deploy/orders.yaml" --set secret.name=
neg "runAsNonRoot=false"                      -f "$ROOT/deploy/orders.yaml" --set podSecurityContext.runAsNonRoot=false
neg "allowPrivilegeEscalation=true"           -f "$ROOT/deploy/orders.yaml" --set securityContext.allowPrivilegeEscalation=true
neg "unknown top-level key (typo)"            -f "$ROOT/deploy/orders.yaml" --set replicas=3
neg "invalid env var name in config"          -f "$ROOT/deploy/orders.yaml" --set 'config.bad-name=x'
neg "migration enabled without command"       -f "$ROOT/deploy/payments.yaml" --set migration.enabled=true
neg "probe path without leading slash"        -f "$ROOT/deploy/orders.yaml" --set livenessProbe.httpGet.path=healthz
neg "dbBootstrap enabled without command"     -f "$ROOT/deploy/orders.yaml" --set dbBootstrap.enabled=true
neg "dbBootstrap.secretEnv without secret.name" -f "$ROOT/deploy/payments.yaml" --set secret.name= --set secret.env=null
if helm template t "$CHART" -f "$ROOT/deploy/orders.yaml" --set podDisruptionBudget.maxUnavailable=null --set podDisruptionBudget.minAvailable=1 2>/dev/null | grep -q 'minAvailable: 1'; then
  pass "accepted: switch PDB to minAvailable (maxUnavailable=null)"
else bad "switch PDB to minAvailable"; fi

if [[ -n "$SERVER_CTX" ]]; then
  echo "== server-side dry run against $SERVER_CTX (API schema + admission)"
  for svc in "${SERVICES[@]}"; do
    if out=$(helm template "$svc-svc" "$CHART" --namespace apps -f "$ROOT/deploy/$svc.yaml" -f "$ROOT/deploy/local/kind.yaml" \
        | kubectl --context "$SERVER_CTX" -n apps apply --dry-run=server -f - 2>&1); then
      pass "$svc: $(grep -c 'dry run' <<<"$out") objects valid"
    else bad "$svc"; echo "$out"; fi
  done
fi

echo
if [[ $fail -eq 0 ]]; then echo "ALL CHECKS PASSED"; else echo "SOME CHECKS FAILED"; exit 1; fi
