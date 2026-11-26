terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }

  # Intentionally no backend block: this stack creates the remote-state bucket,
  # so its own state lives locally (terraform.tfstate, git-ignored).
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
