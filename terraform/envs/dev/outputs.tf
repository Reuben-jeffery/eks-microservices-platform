output "vpc_id" {
  description = "ID of the dev VPC"
  value       = module.vpc.vpc_id
}

output "public_subnet_ids" {
  description = "Public subnet IDs (us-east-1a/b/c)"
  value       = module.vpc.public_subnet_ids
}

output "private_subnet_ids" {
  description = "Private subnet IDs (us-east-1a/b/c)"
  value       = module.vpc.private_subnet_ids
}

output "database_subnet_ids" {
  description = "Database subnet IDs (us-east-1a/b/c)"
  value       = module.vpc.database_subnet_ids
}

output "database_subnet_group_name" {
  description = "DB subnet group name for Aurora / ElastiCache"
  value       = module.vpc.database_subnet_group_name
}
