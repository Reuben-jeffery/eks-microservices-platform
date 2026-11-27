################################################################################
# Messaging: EventBridge bus orders-bus -> SQS queues (+ DLQs)
#
# Mirrors localstack/init/ready.d/01-orders-messaging.sh:
#   rule order-created   {source: orders-svc,   detail-type: OrderCreated}
#       -> payments-q
#   rule payment-result  {source: payments-svc, detail-type: PaymentSucceeded|PaymentFailed}
#       -> notify-q, orders-status-q
#   each queue: <name>-dlq, maxReceiveCount 3
################################################################################

locals {
  queues = toset(["payments-q", "notify-q", "orders-status-q"])

  rules = {
    order-created = {
      description = "OrderCreated from orders-svc -> payments"
      pattern     = { source = ["orders-svc"], "detail-type" = ["OrderCreated"] }
      targets     = ["payments-q"]
    }
    payment-result = {
      description = "PaymentSucceeded | PaymentFailed from payments-svc -> notifications + order status"
      pattern     = { source = ["payments-svc"], "detail-type" = ["PaymentSucceeded", "PaymentFailed"] }
      targets     = ["notify-q", "orders-status-q"]
    }
  }

  # rule/queue pairs, and for each queue the one rule allowed to send to it
  rule_targets = {
    for pair in flatten([
      for rule, r in local.rules : [for q in r.targets : { rule = rule, queue = q }]
    ]) : "${pair.rule}/${pair.queue}" => pair
  }
  queue_rule = { for pair in values(local.rule_targets) : pair.queue => pair.rule }
}

resource "aws_cloudwatch_event_bus" "orders" {
  name = "orders-bus"
}

# ---------------------------------------------------------------- queues

resource "aws_sqs_queue" "dlq" {
  for_each = local.queues

  name                      = "${each.key}-dlq"
  message_retention_seconds = 1209600 # 14 days, the maximum: time to inspect failures
  sqs_managed_sse_enabled   = true    # SSE-SQS: encrypted at rest, no KMS key to pay for
}

resource "aws_sqs_queue" "main" {
  for_each = local.queues

  name                       = each.key
  visibility_timeout_seconds = 30 # matches the services' VISIBILITY_TIMEOUT_SECONDS
  receive_wait_time_seconds  = 10 # long polling
  message_retention_seconds  = 345600
  sqs_managed_sse_enabled    = true

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq[each.key].arn
    maxReceiveCount     = 3
  })
}

# Each DLQ accepts dead letters only from its own source queue. (A separate
# resource: on the queue itself it would be a dependency cycle.)
resource "aws_sqs_queue_redrive_allow_policy" "dlq" {
  for_each  = local.queues
  queue_url = aws_sqs_queue.dlq[each.key].id

  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.main[each.key].arn]
  })
}

# ---------------------------------------------------------------- rules + targets

resource "aws_cloudwatch_event_rule" "this" {
  for_each = local.rules

  name           = each.key
  description    = each.value.description
  event_bus_name = aws_cloudwatch_event_bus.orders.name
  event_pattern  = jsonencode(each.value.pattern)
}

resource "aws_cloudwatch_event_target" "this" {
  for_each = local.rule_targets

  rule           = aws_cloudwatch_event_rule.this[each.value.rule].name
  event_bus_name = aws_cloudwatch_event_bus.orders.name
  target_id      = each.value.queue
  arn            = aws_sqs_queue.main[each.value.queue].arn
}

# ---------------------------------------------------------------- queue policies

# Only the one EventBridge rule that targets a queue may send to it, and only
# over TLS. Consumers get their permissions from IAM (pod_identity.tf).
data "aws_iam_policy_document" "queue" {
  for_each = local.queues

  statement {
    sid       = "AllowOnlyItsEventBridgeRule"
    effect    = "Allow"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.main[each.key].arn]

    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.this[local.queue_rule[each.key]].arn]
    }
  }

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["sqs:*"]
    resources = [aws_sqs_queue.main[each.key].arn]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_sqs_queue_policy" "main" {
  for_each  = local.queues
  queue_url = aws_sqs_queue.main[each.key].id
  policy    = data.aws_iam_policy_document.queue[each.key].json
}
