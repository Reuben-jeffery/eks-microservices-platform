variable "admin_cidrs" {
  description = "CIDRs allowed to reach the EKS public API endpoint, normally just your current IP as /32. Set in terraform.tfvars (git-ignored); see terraform.tfvars.example."
  type        = list(string)
}
