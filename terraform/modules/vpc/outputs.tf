output "vpc_id" {
  description = "ID of the VPC"
  value       = module.vpc.vpc_id
}

output "vpc_cidr_block" {
  description = "CIDR block of the VPC"
  value       = module.vpc.vpc_cidr_block
}

output "public_subnet_ids" {
  description = "IDs of the public subnets (one per AZ)"
  value       = module.vpc.public_subnets
}

output "private_subnet_ids" {
  description = "IDs of the private subnets (one per AZ)"
  value       = module.vpc.private_subnets
}

output "database_subnet_ids" {
  description = "IDs of the database subnets (one per AZ)"
  value       = module.vpc.database_subnets
}

output "s3_gateway_endpoint_id" {
  description = "ID of the S3 gateway VPC endpoint (attached to the private route tables)"
  value       = aws_vpc_endpoint.s3.id
}

output "database_subnet_group_name" {
  description = "Name of the DB subnet group spanning the database subnets"
  value       = module.vpc.database_subnet_group_name
}
