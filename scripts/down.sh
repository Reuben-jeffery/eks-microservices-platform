#!/usr/bin/env bash
# Destroy everything in the dev environment except the VPC (and the Terraform
# state bucket, which lives in its own stack, terraform/bootstrap, and is never
# touched here). Then turn the NAT gateway off. Leaves the free VPC only.
#
#   scripts/down.sh          # shows the targets, asks for approval
#   scripts/down.sh --yes    # no prompts
#
# DESTROYS DATA: RDS is deleted without a final snapshot (dev settings), and
# ECR repositories are deleted with their images.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TF_DIR="$ROOT/terraform/envs/dev"

APPROVE=()
[[ "${1:-}" == "--yes" ]] && APPROVE=(-auto-approve)
log() { printf '\n==> %s\n' "$*"; }

cd "$TF_DIR"
terraform init -backend-config=backend.hcl -input=false >/dev/null

# Every top-level resource and module in state except module.vpc and data
# sources, collapsed to one -target each (module.eks[0].x.y -> module.eks,
# aws_sqs_queue.main["a"] -> aws_sqs_queue.main).
mapfile -t TARGETS < <(
  terraform state list \
    | grep -v -e '^module\.vpc\.' -e '^data\.' \
    | sed -E -e 's/^(module\.[A-Za-z0-9_-]+)(\[[^]]*\])?\..*/\1/' -e 's/\[[^]]*\]$//' \
    | sort -u
)

if [[ ${#TARGETS[@]} -eq 0 ]]; then
  echo "nothing to destroy outside module.vpc"
else
  log "destroy (keeps module.vpc and the state bucket):"
  printf '  %s\n' "${TARGETS[@]}"
  # Kubernetes-side resources (Karpenter NodePool/EC2NodeClass, helm release)
  # are destroyed before the cluster by dependency order, while the Karpenter
  # controller can still drain and terminate the nodes it launched.
  terraform destroy "${APPROVE[@]}" -input=false "${TARGETS[@]/#/-target=}"
fi

log "NAT off (enable_eks = false)"
rm -f eks.auto.tfvars
terraform apply "${APPROVE[@]}" -input=false -target=module.vpc

log "left in state"
terraform state list | grep -v '^data\.' | sed -E 's/^(module\.[A-Za-z0-9_-]+(\.module\.[A-Za-z0-9_-]+)?)\..*/\1/' | sort | uniq -c
