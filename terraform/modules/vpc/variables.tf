variable "name" {
  description = "Name prefix for the VPC and its resources (also used as the Karpenter discovery tag value)"
  type        = string
}

variable "cidr" {
  description = "IPv4 CIDR block for the VPC. Designed for a /16; subnets are carved from it automatically."
  type        = string

  validation {
    condition     = can(cidrhost(var.cidr, 0)) && tonumber(split("/", var.cidr)[1]) == 16
    error_message = "cidr must be a valid IPv4 /16 block, e.g. 10.0.0.0/16."
  }
}

variable "azs" {
  description = "Exactly three availability zones; one public, private and database subnet is created in each."
  type        = list(string)

  validation {
    condition     = length(var.azs) == 3
    error_message = "azs must contain exactly 3 availability zones."
  }
}

variable "enable_nat" {
  description = "Create a (single, shared) NAT gateway so private subnets have outbound internet access. Costs ~$33/month plus data; set false to save money when nothing in private subnets needs egress."
  type        = bool
  default     = true
}
