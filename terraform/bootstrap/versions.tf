terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # This stack creates the state bucket, so it started with local state and was
  # then migrated into that same bucket (terraform init -migrate-state).
  # If the bucket is ever lost, remove this block, re-apply with local state,
  # and migrate again.
  #
  # Bucket name (contains the account ID) comes from git-ignored backend.hcl:
  #   cp backend.hcl.example backend.hcl && terraform init -backend-config=backend.hcl
  backend "s3" {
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
