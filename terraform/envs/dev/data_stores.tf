################################################################################
# Data stores: RDS PostgreSQL 16 + ElastiCache Redis 7
#
# Both live in the VPC's database subnets: private, with a route table that
# has only the local VPC route (no internet, no NAT). Free plan eligible
# classes: RDS db.t4g.micro (AWS lists db.t3.micro / db.t4g.micro for
# PostgreSQL); ElastiCache cache.t3.micro (the node type AWS documents as
# free-tier).
#
# Ingress: 5432 / 6379 only from the EKS node security group, which every pod
# uses (managed system nodes, and Karpenter nodes select it by the
# karpenter.sh/discovery tag). With enable_eks = false there is no node SG,
# so there is no ingress at all.
################################################################################

locals {
  # Map (not list) so for_each keys are known at plan time.
  data_store_client_sgs = var.enable_eks ? { eks-nodes = module.eks[0].node_security_group_id } : {}
}

# ---------------------------------------------------------------- RDS PostgreSQL

resource "aws_security_group" "postgres" {
  name        = "${local.name}-postgres"
  description = "RDS PostgreSQL: 5432 from EKS nodes only"
  vpc_id      = module.vpc.vpc_id
  # No egress rules: Terraform removes the default allow-all, and the DB
  # never initiates connections (responses are allowed, SGs are stateful).
  tags = { Name = "${local.name}-postgres" }
}

resource "aws_vpc_security_group_ingress_rule" "postgres" {
  for_each = local.data_store_client_sgs

  security_group_id            = aws_security_group.postgres.id
  description                  = "PostgreSQL from ${each.key}"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = each.value
}

resource "aws_db_instance" "postgres" {
  identifier     = "${local.name}-postgres"
  engine         = "postgres"
  engine_version = "16" # latest 16.x; minor upgrades applied in the maintenance window
  instance_class = "db.t4g.micro"

  allocated_storage = 20
  storage_type      = "gp3" # 20 GiB gp3: 3,000 IOPS / 125 MiB/s baseline included
  storage_encrypted = true  # AWS-managed aws/rds key (no key charge)

  db_name  = "orders" # payments-svc's "payments" database is created by the app's bootstrap job
  username = "platform_admin"
  # The password is generated and rotated by RDS in Secrets Manager; it never
  # appears in Terraform state or code.
  manage_master_user_password = true

  db_subnet_group_name   = module.vpc.database_subnet_group_name
  vpc_security_group_ids = [aws_security_group.postgres.id]
  publicly_accessible    = false
  multi_az               = false
  port                   = 5432

  backup_retention_period    = 1 # minimal automated backups (backup storage <= DB size is free)
  auto_minor_version_upgrade = true
  apply_immediately          = true

  # Dev only: tear down without a snapshot or a protection flag.
  deletion_protection = false
  skip_final_snapshot = true

  performance_insights_enabled = false
  copy_tags_to_snapshot        = true
}

# ---------------------------------------------------------------- ElastiCache Redis

resource "aws_security_group" "redis" {
  name        = "${local.name}-redis"
  description = "ElastiCache Redis: 6379 from EKS nodes only"
  vpc_id      = module.vpc.vpc_id
  tags        = { Name = "${local.name}-redis" }
}

resource "aws_vpc_security_group_ingress_rule" "redis" {
  for_each = local.data_store_client_sgs

  security_group_id            = aws_security_group.redis.id
  description                  = "Redis from ${each.key}"
  ip_protocol                  = "tcp"
  from_port                    = 6379
  to_port                      = 6379
  referenced_security_group_id = each.value
}

resource "aws_elasticache_subnet_group" "redis" {
  name        = "${local.name}-redis"
  description = "Database subnets (private, no internet route)"
  subnet_ids  = module.vpc.database_subnet_ids
}

# AUTH token: generated here, stored in Secrets Manager for the apps. It is
# also in Terraform state, which lives in the encrypted, versioned, private
# state bucket. Alphanumeric only: ElastiCache rejects some symbols, and it
# ends up in a URL.
resource "random_password" "redis_auth" {
  length  = 32
  special = false
}

resource "aws_secretsmanager_secret" "redis_auth" {
  name        = "${local.name}/redis-auth"
  description = "ElastiCache Redis AUTH token (JSON: auth_token, host, port)"
  # Dev: delete immediately on destroy, so the name can be reused right away.
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "redis_auth" {
  secret_id = aws_secretsmanager_secret.redis_auth.id
  secret_string = jsonencode({
    auth_token = random_password.redis_auth.result
    host       = aws_elasticache_replication_group.redis.primary_endpoint_address
    port       = aws_elasticache_replication_group.redis.port
  })
}

# A replication group (not aws_elasticache_cluster) because transit
# encryption is configured here. 1 node, no replicas, no failover.
resource "aws_elasticache_replication_group" "redis" {
  replication_group_id = "${local.name}-redis"
  description          = "orders cache + notify dedupe store"

  engine               = "redis"
  engine_version       = "7.1"
  node_type            = "cache.t3.micro"
  num_cache_clusters   = 1
  parameter_group_name = "default.redis7"
  port                 = 6379

  subnet_group_name  = aws_elasticache_subnet_group.redis.name
  security_group_ids = [aws_security_group.redis.id]

  automatic_failover_enabled = false
  multi_az_enabled           = false

  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
  transit_encryption_mode    = "required" # TLS only: clients use rediss://
  auth_token                 = random_password.redis_auth.result
  # ROTATE: on a token change, old and new are both accepted until the next
  # SET, so running pods keep working while they pick up the new secret.
  auth_token_update_strategy = "ROTATE"

  snapshot_retention_limit = 0 # cache data is disposable
  apply_immediately        = true
}
