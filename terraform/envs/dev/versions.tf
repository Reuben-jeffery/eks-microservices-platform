terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "~> 3.0"
    }
    kubectl = {
      source  = "alekc/kubectl"
      version = "~> 3.0"
    }
  }
}

provider "aws" {
  region = "us-east-1"

  default_tags {
    tags = {
      Project   = "eks-platform"
      Env       = "dev"
      ManagedBy = "terraform"
    }
  }
}

# Both Kubernetes-facing providers authenticate the same way kubectl does:
# a short-lived token from `aws eks get-token`, using the caller's AWS
# credentials (AWS_PROFILE=Jeff-admin), which the EKS access entry maps to
# cluster admin. Nothing long-lived is stored.
locals {
  k8s_host           = module.eks.cluster_endpoint
  k8s_ca_certificate = base64decode(module.eks.cluster_certificate_authority_data)
  k8s_exec_args      = ["eks", "get-token", "--cluster-name", module.eks.cluster_name, "--region", "us-east-1"]
}

provider "helm" {
  kubernetes = {
    host                   = local.k8s_host
    cluster_ca_certificate = local.k8s_ca_certificate
    exec = {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "aws"
      args        = local.k8s_exec_args
    }
  }
}

provider "kubectl" {
  host                   = local.k8s_host
  cluster_ca_certificate = local.k8s_ca_certificate
  load_config_file       = false

  exec {
    api_version = "client.authentication.k8s.io/v1beta1"
    command     = "aws"
    args        = local.k8s_exec_args
  }
}
