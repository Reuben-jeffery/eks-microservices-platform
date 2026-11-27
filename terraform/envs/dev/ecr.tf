################################################################################
# ECR: one private repository per service
################################################################################

locals {
  # Service -> Kubernetes identity and the queue it consumes. Used by ECR,
  # messaging and Pod Identity, so names stay consistent with the Helm chart
  # (release/ServiceAccount "<svc>-svc" in namespace "apps").
  services = {
    orders   = { name = "orders-svc", consumes = "orders-status-q" }
    payments = { name = "payments-svc", consumes = "payments-q" }
    notify   = { name = "notify-svc", consumes = "notify-q" }
  }
  apps_namespace = "apps"
}

resource "aws_ecr_repository" "service" {
  for_each = local.services

  name                 = each.value.name
  image_tag_mutability = "IMMUTABLE" # a tag always means the same image

  image_scanning_configuration {
    scan_on_push = true # basic scanning (free)
  }

  encryption_configuration {
    encryption_type = "AES256" # SSE-S3; KMS would add a key charge
  }

  # Dev: allow `terraform destroy` even if images are left.
  force_delete = true
}

resource "aws_ecr_lifecycle_policy" "service" {
  for_each   = aws_ecr_repository.service
  repository = each.value.name

  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the 10 most recent images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 10
      }
      action = { type = "expire" }
    }]
  })
}
