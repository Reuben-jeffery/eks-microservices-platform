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

output "s3_gateway_endpoint_id" {
  description = "S3 gateway VPC endpoint ID"
  value       = module.vpc.s3_gateway_endpoint_id
}

output "cluster_name" {
  description = "EKS cluster name"
  value       = try(module.eks[0].cluster_name, null)
}

output "cluster_endpoint" {
  description = "Kubernetes API server endpoint"
  value       = try(module.eks[0].cluster_endpoint, null)
}

output "cluster_version" {
  description = "Kubernetes version"
  value       = try(module.eks[0].cluster_version, null)
}

output "node_security_group_id" {
  description = "Node security group (tagged karpenter.sh/discovery)"
  value       = try(module.eks[0].node_security_group_id, null)
}

output "configure_kubectl" {
  description = "Command to add this cluster to your kubeconfig"
  value       = var.enable_eks ? "aws eks update-kubeconfig --region us-east-1 --name ${local.cluster_name}" : null
}

output "karpenter_queue_name" {
  description = "SQS queue Karpenter reads interruption events from"
  value       = try(module.karpenter[0].queue_name, null)
}

output "karpenter_node_iam_role_name" {
  description = "IAM role assumed by nodes Karpenter launches"
  value       = try(module.karpenter[0].node_iam_role_name, null)
}

output "ecr_repository_urls" {
  description = "ECR repository URL per service"
  value       = { for k, r in aws_ecr_repository.service : r.name => r.repository_url }
}

output "event_bus_name" {
  description = "EventBridge bus the services publish to"
  value       = aws_cloudwatch_event_bus.orders.name
}

output "queue_urls" {
  description = "SQS queue URL per queue (DLQs: <name>-dlq)"
  value       = { for q, r in aws_sqs_queue.main : q => r.url }
}

output "postgres_endpoint" {
  description = "RDS PostgreSQL host:port"
  value       = aws_db_instance.postgres.endpoint
}

output "postgres_master_secret_arn" {
  description = "Secrets Manager secret holding the RDS master credentials (managed by RDS)"
  value       = aws_db_instance.postgres.master_user_secret[0].secret_arn
}

output "redis_auth_secret_arn" {
  description = "Secrets Manager secret holding the Redis AUTH token (JSON: auth_token, host, port)"
  value       = aws_secretsmanager_secret.redis_auth.arn
}

output "redis_primary_endpoint" {
  description = "ElastiCache Redis primary endpoint (TLS required: rediss://)"
  value       = aws_elasticache_replication_group.redis.primary_endpoint_address
}

output "service_role_arns" {
  description = "Pod Identity IAM role per service"
  value       = { for k, r in aws_iam_role.service : local.services[k].name => r.arn }
}
