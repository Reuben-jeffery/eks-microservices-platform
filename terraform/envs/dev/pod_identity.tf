################################################################################
# EKS Pod Identity: one IAM role per service, least privilege
#
#   orders-svc    events:PutEvents on orders-bus
#                 consume orders-status-q
#                 read the RDS master-user secret + the Redis AUTH secret
#   payments-svc  consume payments-q
#                 events:PutEvents (+ DescribeEventBus, used by its /readyz) on orders-bus
#                 read the RDS master-user secret (app + database bootstrap Job)
#   notify-svc    consume notify-q
#                 read the Redis AUTH secret (its dedupe store is Redis)
#
# Secret reads are secretsmanager:GetSecretValue on that one secret ARN. Both
# secrets use the AWS-managed aws/secretsmanager key, so no KMS grant is needed.
#
# The roles exist without a cluster. The associations (role <-> namespace/SA)
# need one, so they're created only with enable_eks = true.
################################################################################

locals {
  account_id  = data.aws_caller_identity.current.account_id
  cluster_arn = "arn:aws:eks:${data.aws_region.current.region}:${local.account_id}:cluster/${local.cluster_name}"

  # What consuming a queue needs: GetQueueUrl at startup, the receive/delete
  # loop, visibility changes, and GetQueueAttributes for /readyz.
  sqs_consume_actions = [
    "sqs:GetQueueUrl",
    "sqs:GetQueueAttributes",
    "sqs:ReceiveMessage",
    "sqs:DeleteMessage",
    "sqs:ChangeMessageVisibility",
  ]
}

data "aws_iam_policy_document" "pod_identity_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole", "sts:TagSession"]

    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }

    # Only this account's dev cluster can hand these roles to pods
    # (the ARN is fixed, so this works before the cluster exists).
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [local.cluster_arn]
    }
  }
}

resource "aws_iam_role" "service" {
  for_each = local.services

  name               = "${local.name}-${each.value.name}"
  description        = "Pod Identity role for ${each.value.name} (namespace ${local.apps_namespace})"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
}

# ---------------------------------------------------------------- permissions

data "aws_iam_policy_document" "orders" {
  statement {
    sid       = "PublishToOrdersBus"
    actions   = ["events:PutEvents"]
    resources = [aws_cloudwatch_event_bus.orders.arn]
  }
  statement {
    sid       = "ConsumeOrdersStatusQueue"
    actions   = local.sqs_consume_actions
    resources = [aws_sqs_queue.main["orders-status-q"].arn]
  }
  statement {
    sid       = "ReadDatabaseSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_db_instance.postgres.master_user_secret[0].secret_arn]
  }
  statement {
    sid       = "ReadRedisAuthSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.redis_auth.arn]
  }
}

data "aws_iam_policy_document" "payments" {
  statement {
    sid       = "ConsumePaymentsQueue"
    actions   = local.sqs_consume_actions
    resources = [aws_sqs_queue.main["payments-q"].arn]
  }
  statement {
    sid = "PublishToOrdersBus"
    # DescribeEventBus: payments-svc's /readyz checks the bus exists.
    actions   = ["events:PutEvents", "events:DescribeEventBus"]
    resources = [aws_cloudwatch_event_bus.orders.arn]
  }
  statement {
    # The bootstrap Job uses it to create the payments database and role;
    # the app can use it via DATABASE_SECRET_ARN.
    sid       = "ReadDatabaseSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_db_instance.postgres.master_user_secret[0].secret_arn]
  }
}

data "aws_iam_policy_document" "notify" {
  statement {
    sid       = "ConsumeNotifyQueue"
    actions   = local.sqs_consume_actions
    resources = [aws_sqs_queue.main["notify-q"].arn]
  }
  statement {
    sid       = "ReadRedisAuthSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.redis_auth.arn]
  }
}

locals {
  service_policies = {
    orders   = data.aws_iam_policy_document.orders.json
    payments = data.aws_iam_policy_document.payments.json
    notify   = data.aws_iam_policy_document.notify.json
  }
}

resource "aws_iam_role_policy" "service" {
  for_each = local.services

  name   = "${each.value.name}-least-privilege"
  role   = aws_iam_role.service[each.key].id
  policy = local.service_policies[each.key]
}

# ---------------------------------------------------------------- associations

# Every ServiceAccount that acts as a service: the app's own (the Helm
# chart's "<svc>-svc") plus payments' database bootstrap Job, which runs
# under "<svc>-svc-db-bootstrap" (a Helm hook, created before the app's SA).
locals {
  pod_identity_bindings = merge(
    { for k, s in local.services : s.name => k },
    { "payments-svc-db-bootstrap" = "payments" },
  )
}

resource "aws_eks_pod_identity_association" "service" {
  for_each = var.enable_eks ? local.pod_identity_bindings : {}

  cluster_name    = module.eks[0].cluster_name
  namespace       = local.apps_namespace
  service_account = each.key
  role_arn        = aws_iam_role.service[each.value].arn
}
