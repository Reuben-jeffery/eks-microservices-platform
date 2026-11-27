variable "admin_cidrs" {
  description = "CIDRs allowed to reach the EKS public API endpoint, normally just your current IP as /32. Set in terraform.tfvars (git-ignored); see terraform.tfvars.example."
  type        = list(string)
}

variable "enable_eks" {
  description = <<-EOT
    Create the EKS cluster, Karpenter, and everything that needs a running
    cluster (Pod Identity associations, data-store ingress from the node SG).
    false while EKS is torn down to save credits: the IAM roles, data stores,
    queues and ECR repos are still planned, the cluster is not.
    Set true (and enable_nat = true) to rebuild it.
  EOT
  type        = bool
  default     = false
}
