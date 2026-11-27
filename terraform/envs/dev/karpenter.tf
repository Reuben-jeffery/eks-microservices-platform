################################################################################
# Karpenter: AWS side (IAM, Pod Identity, interruption handling)
################################################################################

module "karpenter" {
  source  = "terraform-aws-modules/eks/aws//modules/karpenter"
  count   = var.enable_eks ? 1 : 0
  version = "~> 21.0" # same constraint as modules/eks, so both resolve to the same release

  cluster_name = module.eks[0].cluster_name

  # The generated controller policy is ~6.2k characters, over IAM's 6,144 limit
  # for managed policies (CreatePolicy fails with LimitExceeded, which the
  # provider retries forever). Inline role policies allow 10,240.
  enable_inline_policy = true

  # Controller IAM role bound to the karpenter service account via EKS Pod
  # Identity (no IRSA / OIDC trust).
  create_pod_identity_association = true
  namespace                       = "kube-system"
  service_account                 = "karpenter"

  # IAM role for the nodes Karpenter launches + its EKS access entry
  # (type EC2_LINUX). SSM lets you open a shell on a node without SSH.
  create_node_iam_role = true
  create_access_entry  = true
  node_iam_role_additional_policies = {
    AmazonSSMManagedInstanceCore = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
  }

  # SQS interruption queue + EventBridge rules (spot interruption, rebalance,
  # scheduled maintenance, instance state changes) so Karpenter can drain
  # nodes before AWS takes them away.
  enable_spot_termination = true
}

################################################################################
# Karpenter: controller (Helm)
################################################################################

locals {
  # Karpenter 1.15.x is the line that supports Kubernetes 1.37
  # (https://karpenter.sh/docs/upgrading/compatibility/).
  karpenter_version = "1.15.3"
  discovery_tag     = { "karpenter.sh/discovery" = local.cluster_name }
}

resource "helm_release" "karpenter" {
  count = var.enable_eks ? 1 : 0

  name       = "karpenter"
  namespace  = "kube-system"
  repository = "oci://public.ecr.aws/karpenter"
  chart      = "karpenter"
  version    = local.karpenter_version
  wait       = true

  values = [yamlencode({
    # Run the controller on the managed "system" nodes, never on nodes it
    # manages itself (it could otherwise consolidate away its own node).
    nodeSelector = {
      role = "system"
    }
    serviceAccount = {
      name = module.karpenter[0].service_account
    }
    settings = {
      clusterName       = module.eks[0].cluster_name
      interruptionQueue = module.karpenter[0].queue_name
    }
  })]
}

################################################################################
# Karpenter: what to launch (EC2NodeClass + NodePool)
################################################################################

resource "kubectl_manifest" "karpenter_node_class" {
  count = var.enable_eks ? 1 : 0

  yaml_body = yamlencode({
    apiVersion = "karpenter.k8s.aws/v1"
    kind       = "EC2NodeClass"
    metadata = {
      name = "default"
    }
    spec = {
      role = module.karpenter[0].node_iam_role_name
      amiSelectorTerms = [
        { alias = "al2023@latest" }
      ]
      subnetSelectorTerms = [
        { tags = local.discovery_tag } # the 3 private subnets
      ]
      securityGroupSelectorTerms = [
        { tags = local.discovery_tag } # the EKS node security group
      ]
      # Provider default_tags don't reach instances Karpenter creates.
      tags = {
        Project   = "eks-platform"
        Env       = "dev"
        ManagedBy = "karpenter"
      }
    }
  })

  depends_on = [helm_release.karpenter] # CRDs ship with the chart
}

resource "kubectl_manifest" "karpenter_node_pool" {
  count = var.enable_eks ? 1 : 0

  yaml_body = yamlencode({
    apiVersion = "karpenter.sh/v1"
    kind       = "NodePool"
    metadata = {
      name = "default"
    }
    spec = {
      template = {
        spec = {
          nodeClassRef = {
            group = "karpenter.k8s.aws"
            kind  = "EC2NodeClass"
            name  = "default"
          }
          requirements = [
            {
              key      = "karpenter.sh/capacity-type"
              operator = "In"
              values   = ["on-demand"]
            },
            {
              # This account is on the AWS Free plan: only free-tier-eligible
              # instance types can launch.
              key      = "node.kubernetes.io/instance-type"
              operator = "In"
              values   = ["m7i-flex.large", "c7i-flex.large"]
            },
          ]
        }
      }
      # Hard cap on the total CPU Karpenter may provision for this pool
      # (4 nodes x 2 vCPU). Account on-demand vCPU quota is 16.
      limits = {
        cpu = "8"
      }
      disruption = {
        consolidationPolicy = "WhenEmptyOrUnderutilized"
        consolidateAfter    = "1m"
      }
    }
  })

  depends_on = [kubectl_manifest.karpenter_node_class]
}
