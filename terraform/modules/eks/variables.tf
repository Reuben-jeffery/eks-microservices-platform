variable "name" {
  description = "EKS cluster name (also used as the karpenter.sh/discovery tag value)"
  type        = string
}

variable "kubernetes_version" {
  description = "Kubernetes version for the control plane and managed node groups, e.g. \"1.37\""
  type        = string
}

variable "vpc_id" {
  description = "VPC to create the cluster in"
  type        = string
}

variable "subnet_ids" {
  description = "Private subnet IDs for the control plane ENIs and the worker nodes"
  type        = list(string)
}

variable "endpoint_public_access_cidrs" {
  description = "CIDRs allowed to reach the public API endpoint (e.g. [\"203.0.113.10/32\"]). The private endpoint is always on."
  type        = list(string)

  validation {
    condition     = length(var.endpoint_public_access_cidrs) > 0 && !contains(var.endpoint_public_access_cidrs, "0.0.0.0/0")
    error_message = "Provide at least one CIDR, and do not open the public endpoint to 0.0.0.0/0."
  }
}

variable "cluster_admin_principal_arns" {
  description = "IAM principal ARNs (users or roles) granted AmazonEKSClusterAdminPolicy through EKS access entries"
  type        = list(string)
}

variable "log_retention_days" {
  description = "CloudWatch retention for control plane logs (api, audit, authenticator)"
  type        = number
  default     = 7
}

variable "system_node_group" {
  description = "Settings for the managed \"system\" node group"
  type = object({
    instance_types = optional(list(string), ["t3.medium"])
    capacity_type  = optional(string, "ON_DEMAND")
    min_size       = optional(number, 2)
    max_size       = optional(number, 3)
    desired_size   = optional(number, 2)
  })
  default = {}
}
