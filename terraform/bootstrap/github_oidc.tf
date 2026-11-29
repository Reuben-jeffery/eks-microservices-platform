# GitHub Actions -> AWS without long-lived keys.
#
# GitHub issues each workflow job a short-lived OIDC token; AWS STS exchanges it
# for temporary credentials of one of the roles below. The trust policies only
# accept tokens for this repository's `main` branch (pushes, manual dispatch,
# schedules), so pull requests, forks and other branches can't assume them.
#
# Lives in the bootstrap stack (with the state bucket) because it must survive
# scripts/down.sh. Everything here is free (IAM).
#
# The role ARNs contain the account ID: put them in GitHub repo secrets
# (see README "CI/CD"), never in git.

variable "github_repo" {
  description = "GitHub repository (owner/name) allowed to assume the CI roles."
  type        = string
  default     = "Reuben-jeffery/eks-microservices-platform"
}

locals {
  account_id    = data.aws_caller_identity.current.account_id
  github_issuer = "token.actions.githubusercontent.com"
  # Repositories created by terraform/envs/dev/ecr.tf.
  ecr_repositories = ["orders-svc", "payments-svc", "notify-svc"]
  # Secrets the dev plan has to read to refresh their versions.
  plan_readable_secrets = ["eks-platform-dev/redis-auth"]
}

# AWS validates GitHub's certificate chain itself, so no thumbprint is needed.
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://${local.github_issuer}"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "github_main_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.github_issuer}:aud"
      values   = ["sts.amazonaws.com"]
    }

    # Exact match on purpose (not StringLike with wildcards).
    condition {
      test     = "StringEquals"
      variable = "${local.github_issuer}:sub"
      values   = ["repo:${var.github_repo}:ref:refs/heads/main"]
    }
  }
}

# ---------------------------------------------------------------- ECR push

resource "aws_iam_role" "gha_ecr_push" {
  name                 = "gha-ecr-push"
  description          = "GitHub Actions (main): push service images to ECR"
  assume_role_policy   = data.aws_iam_policy_document.github_main_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "ecr_push" {
  statement {
    sid       = "Login"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # account-level API, can't be scoped
  }

  statement {
    sid = "PushServiceImages"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:CompleteLayerUpload",
      "ecr:DescribeImages",
      "ecr:DescribeRepositories",
      "ecr:InitiateLayerUpload",
      "ecr:PutImage",
      "ecr:UploadLayerPart",
    ]
    resources = [for r in local.ecr_repositories : "arn:aws:ecr:us-east-1:${local.account_id}:repository/${r}"]
  }
}

resource "aws_iam_role_policy" "gha_ecr_push" {
  name   = "ecr-push"
  role   = aws_iam_role.gha_ecr_push.id
  policy = data.aws_iam_policy_document.ecr_push.json
}

# ---------------------------------------------------------- terraform plan

resource "aws_iam_role" "gha_terraform_plan" {
  name                 = "gha-terraform-plan"
  description          = "GitHub Actions (main): read-only terraform plan"
  assume_role_policy   = data.aws_iam_policy_document.github_main_trust.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy_attachment" "gha_terraform_plan_readonly" {
  role       = aws_iam_role.gha_terraform_plan.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

data "aws_iam_policy_document" "terraform_plan_extra" {
  # ReadOnlyAccess has no secretsmanager:GetSecretValue; refreshing an
  # aws_secretsmanager_secret_version needs it. Only the Terraform-generated
  # secrets (the RDS master secret is AWS-managed and never read by Terraform).
  statement {
    sid       = "RefreshTerraformSecrets"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [for s in local.plan_readable_secrets : "arn:aws:secretsmanager:us-east-1:${local.account_id}:secret:${s}-*"]
  }

  # Plans run with -lock=false; belt and braces so CI can never change state.
  statement {
    sid       = "NeverWriteState"
    effect    = "Deny"
    actions   = ["s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion", "s3:PutBucketPolicy", "s3:DeleteBucket"]
    resources = [aws_s3_bucket.tfstate.arn, "${aws_s3_bucket.tfstate.arn}/*"]
  }
}

resource "aws_iam_role_policy" "gha_terraform_plan_extra" {
  name   = "terraform-plan-extra"
  role   = aws_iam_role.gha_terraform_plan.id
  policy = data.aws_iam_policy_document.terraform_plan_extra.json
}

output "github_ecr_push_role_arn" {
  description = "GitHub secret AWS_ECR_PUSH_ROLE_ARN"
  value       = aws_iam_role.gha_ecr_push.arn
}

output "github_terraform_plan_role_arn" {
  description = "GitHub secret AWS_TF_PLAN_ROLE_ARN"
  value       = aws_iam_role.gha_terraform_plan.arn
}
