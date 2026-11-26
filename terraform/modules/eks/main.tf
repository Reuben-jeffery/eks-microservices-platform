module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 21.0"

  name               = var.name
  kubernetes_version = var.kubernetes_version

  vpc_id                   = var.vpc_id
  subnet_ids               = var.subnet_ids # worker nodes
  control_plane_subnet_ids = var.subnet_ids # control plane ENIs (private only)

  # API endpoint: reachable privately from inside the VPC, and publicly only
  # from the listed CIDRs.
  endpoint_private_access      = true
  endpoint_public_access       = true
  endpoint_public_access_cidrs = var.endpoint_public_access_cidrs

  # STANDARD: when standard support for this version ends, AWS auto-upgrades the
  # control plane instead of moving it into paid extended support ($0.60/hr).
  upgrade_policy = {
    support_type = "STANDARD"
  }

  # Access entries only; no aws-auth ConfigMap.
  authentication_mode = "API"

  # The creator (whoever runs apply) would otherwise get an implicit admin entry.
  # Admins are granted explicitly below instead, which avoids a duplicate entry
  # when the creator is also listed.
  enable_cluster_creator_admin_permissions = false

  access_entries = {
    # Key = last path segment of the ARN, e.g. ".../user/Jeff-admin" -> "Jeff-admin"
    for arn in var.cluster_admin_principal_arns : regex("[^/]+$", arn) => {
      principal_arn = arn
      policy_associations = {
        cluster_admin = {
          policy_arn = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = {
            type = "cluster"
          }
        }
      }
    }
  }

  # Control plane logging
  enabled_log_types                      = ["api", "audit", "authenticator"]
  create_cloudwatch_log_group            = true
  cloudwatch_log_group_retention_in_days = var.log_retention_days

  addons = {
    # vpc-cni and the pod identity agent must be running before nodes join,
    # or nodes come up NotReady (no pod networking).
    vpc-cni = {
      before_compute = true
    }
    eks-pod-identity-agent = {
      before_compute = true
    }
    coredns    = {}
    kube-proxy = {}
  }

  eks_managed_node_groups = {
    system = {
      instance_types = var.system_node_group.instance_types
      capacity_type  = var.system_node_group.capacity_type
      min_size       = var.system_node_group.min_size
      max_size       = var.system_node_group.max_size
      desired_size   = var.system_node_group.desired_size

      labels = {
        role = "system"
      }
    }
  }

  node_security_group_tags = {
    "karpenter.sh/discovery" = var.name
  }
}
