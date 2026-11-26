terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }

  # This stack creates the state bucket, so it started with local state and was
  # then migrated into that same bucket (terraform init -migrate-state).
  # If the bucket is ever lost, remove this block, re-apply with local state,
  # and migrate again.
  backend "s3" {
    bucket       = "eks-platform-tfstate-<ACCOUNT_ID>"
    key          = "bootstrap/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = "us-east-1"

  default_tags {
    tags = {
      Project   = "eks-microservices-platform"
      Stack     = "bootstrap"
      ManagedBy = "terraform"
    }
  }
}
