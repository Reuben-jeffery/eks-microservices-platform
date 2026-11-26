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
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "Kubernetes API server endpoint"
  value       = module.eks.cluster_endpoint
}

output "cluster_version" {
  description = "Kubernetes version"
  value       = module.eks.cluster_version
}

output "node_security_group_id" {
  description = "Node security group (tagged karpenter.sh/discovery)"
  value       = module.eks.node_security_group_id
}

output "configure_kubectl" {
  description = "Command to add this cluster to your kubeconfig"
  value       = "aws eks update-kubeconfig --region us-east-1 --name ${module.eks.cluster_name}"
}

output "karpenter_queue_name" {
  description = "SQS queue Karpenter reads interruption events from"
  value       = module.karpenter.queue_name
}

output "karpenter_node_iam_role_name" {
  description = "IAM role assumed by nodes Karpenter launches"
  value       = module.karpenter.node_iam_role_name
}
