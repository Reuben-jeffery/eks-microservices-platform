locals {
  # Subnet layout for a /16 (example values for 10.0.0.0/16):
  #   private  /20 x3  10.0.0.0/20, 10.0.16.0/20, 10.0.32.0/20  - EKS nodes + pods (VPC CNI uses real IPs)
  #   public   /24 x3  10.0.48.0/24 - 10.0.50.0/24             - load balancers, NAT gateway
  #   database /24 x3  10.0.52.0/24 - 10.0.54.0/24             - Aurora / ElastiCache
  private_subnets  = [for i in range(3) : cidrsubnet(var.cidr, 4, i)]
  public_subnets   = [for i in range(3) : cidrsubnet(var.cidr, 8, 48 + i)]
  database_subnets = [for i in range(3) : cidrsubnet(var.cidr, 8, 52 + i)]
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 6.0"

  name = var.name
  cidr = var.cidr
  azs  = var.azs

  public_subnets   = local.public_subnets
  private_subnets  = local.private_subnets
  database_subnets = local.database_subnets

  create_database_subnet_group = true

  # Give the DB subnets their own route table with only the local VPC route:
  # no internet gateway route, no NAT route (both default to false upstream).
  create_database_subnet_route_table     = true
  create_database_internet_gateway_route = false
  create_database_nat_gateway_route      = false

  enable_nat_gateway = var.enable_nat
  single_nat_gateway = true

  enable_dns_hostnames = true
  enable_dns_support   = true

  public_subnet_tags = {
    "kubernetes.io/role/elb" = "1"
  }

  private_subnet_tags = {
    "kubernetes.io/role/internal-elb" = "1"
    "karpenter.sh/discovery"          = var.name
  }
}

data "aws_region" "current" {}

# S3 gateway endpoint: free (no hourly or per-GB charge). Keeps S3 traffic from
# the private subnets (ECR image layers, state, artifacts) off the NAT gateway,
# saving the $0.045/GB NAT processing charge.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${data.aws_region.current.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = module.vpc.private_route_table_ids

  tags = {
    Name = "${var.name}-s3-gateway"
  }
}
