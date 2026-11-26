module "vpc" {
  source = "../../modules/vpc"

  name       = "eks-platform-dev"
  cidr       = "10.0.0.0/16"
  azs        = ["us-east-1a", "us-east-1b", "us-east-1c"]
  enable_nat = true
}
