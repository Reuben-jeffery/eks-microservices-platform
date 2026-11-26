locals {
  name = "eks-platform-dev"
}

module "vpc" {
  source = "../../modules/vpc"

  name       = local.name
  cidr       = "10.0.0.0/16"
  azs        = ["us-east-1a", "us-east-1b", "us-east-1c"]
  enable_nat = false # NAT gateway + EIP cost ~$36.50/month; off while EKS is torn down. Set true before re-creating EKS (nodes need egress).
}

data "aws_iam_user" "jeff_admin" {
  user_name = "Jeff-admin"
}

module "eks" {
  source = "../../modules/eks"

  name               = local.name
  kubernetes_version = "1.37"

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnet_ids

  endpoint_public_access_cidrs = var.admin_cidrs
  cluster_admin_principal_arns = [data.aws_iam_user.jeff_admin.arn]

  log_retention_days = 7

  # m7i-flex.large (2 vCPU / 8 GiB): this account is on the AWS Free plan, which
  # only allows free-tier-eligible instance types (t3.medium is rejected).
  system_node_group = {
    instance_types = ["m7i-flex.large"]
    capacity_type  = "ON_DEMAND"
    min_size       = 2
    max_size       = 2
    desired_size   = 2
  }
}
