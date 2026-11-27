#!/usr/bin/env bash
# Rebuild the dev platform on AWS: VPC + NAT, EKS, Karpenter, RDS, ElastiCache,
# EventBridge/SQS, ECR, Pod Identity. Infrastructure only: deploying the apps
# (images to ECR, helm install) is a separate step.
#
#   scripts/up.sh          # asks for approval at each apply
#   scripts/down.sh        # back to "VPC only" (keeps the VPC and the state bucket)
#
# Why two applies: Karpenter's manifests use the kubectl provider, which needs
# the cluster's endpoint and CA when it is configured. Before the cluster
# exists those are unknown, so a single plan fails ("kubectl provider:
# configure failed"). So:
#   1. apply -target=module.vpc -target=module.eks   -> NAT + cluster + nodes
#   2. apply                                         -> everything else
#
# enable_eks = true is written to eks.auto.tfvars (git-ignored, *.tfvars) so that
# any later plain `terraform plan/apply` keeps the cluster instead of planning
# to destroy it. down.sh removes that file.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TF_DIR="$ROOT/terraform/envs/dev"
REGION=us-east-1
CLUSTER=eks-platform-dev

APPROVE=()
[[ "${1:-}" == "--yes" ]] && APPROVE=(-auto-approve)

for bin in terraform aws kubectl; do
  command -v "$bin" >/dev/null || { echo "missing: $bin" >&2; exit 1; }
done
log() { printf '\n==> %s\n' "$*"; }

cd "$TF_DIR"
[[ -f backend.hcl ]] || { echo "missing $TF_DIR/backend.hcl (see backend.hcl.example)" >&2; exit 1; }
[[ -f terraform.tfvars ]] || { echo "missing $TF_DIR/terraform.tfvars (see terraform.tfvars.example)" >&2; exit 1; }

log "caller: $(aws sts get-caller-identity --query Arn --output text | sed -E 's/[0-9]{12}/<account>/')"
echo "Your public IP now: $(curl -fsS https://checkip.amazonaws.com || echo '?')  (admin_cidrs in terraform.tfvars must include it)"

log "terraform init"
terraform init -backend-config=backend.hcl -input=false >/dev/null

echo 'enable_eks = true # written by scripts/up.sh; removed by scripts/down.sh' > eks.auto.tfvars

log "step 1/2: VPC (NAT on) + EKS cluster and system nodes"
terraform apply "${APPROVE[@]}" -input=false -target=module.vpc -target=module.eks

log "step 2/2: everything else (Karpenter, data stores, messaging, ECR, Pod Identity)"
terraform apply "${APPROVE[@]}" -input=false

log "kubeconfig"
aws eks update-kubeconfig --region "$REGION" --name "$CLUSTER" >/dev/null
kubectl get nodes -o wide

log "done"
terraform output -json | python3 -c '
import json, sys
o = json.load(sys.stdin)
for k in ("cluster_endpoint", "postgres_endpoint", "redis_primary_endpoint", "event_bus_name"):
    value = o[k]["value"]
    print(f"  {k:<24} {value}")
print("  ECR repos              ", ", ".join(o["ecr_repository_urls"]["value"]))'
