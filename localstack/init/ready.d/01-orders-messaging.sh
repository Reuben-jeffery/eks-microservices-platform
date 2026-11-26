#!/bin/bash
# LocalStack "ready" hook: runs after SQS + EventBridge are up (every container
# start; LocalStack keeps no state between restarts in this setup).
#
#   orders-bus (custom EventBridge bus)
#     rule order-created      {source: orders-svc,   detail-type: OrderCreated}
#         -> payments-q
#     rule payment-result     {source: payments-svc, detail-type: PaymentSucceeded|PaymentFailed}
#         -> notify-q, orders-status-q
#   each queue has <name>-dlq with maxReceiveCount 3
set -euo pipefail

REGION="${AWS_DEFAULT_REGION:-us-east-1}"
BUS=orders-bus
export AWS_DEFAULT_REGION="$REGION"

log() { echo "[init-orders-messaging] $*"; }

queue_arn() {
  awslocal sqs get-queue-attributes --queue-url "$1" --attribute-names QueueArn --query Attributes.QueueArn --output text
}

# ---------------------------------------------------------------- event bus
if ! awslocal events describe-event-bus --name "$BUS" >/dev/null 2>&1; then
  awslocal events create-event-bus --name "$BUS" >/dev/null
fi
BUS_ARN=$(awslocal events describe-event-bus --name "$BUS" --query Arn --output text)
log "bus $BUS_ARN"

# ---------------------------------------------------------------- queues + DLQs
declare -A QURL QARN
for q in payments-q notify-q orders-status-q; do
  dlq_url=$(awslocal sqs create-queue --queue-name "${q}-dlq" \
    --attributes MessageRetentionPeriod=1209600 --query QueueUrl --output text)
  dlq_arn=$(queue_arn "$dlq_url")
  redrive=$(printf '{"deadLetterTargetArn":"%s","maxReceiveCount":"3"}' "$dlq_arn")
  attrs=$(python3 -c 'import json,sys; print(json.dumps({"VisibilityTimeout":"30","ReceiveMessageWaitTimeSeconds":"10","RedrivePolicy":sys.argv[1]}))' "$redrive")
  QURL[$q]=$(awslocal sqs create-queue --queue-name "$q" --attributes "$attrs" --query QueueUrl --output text)
  QARN[$q]=$(queue_arn "${QURL[$q]}")
  log "queue $q (dlq ${q}-dlq, maxReceiveCount 3)"
done

# ---------------------------------------------------------------- rules + targets
put_rule() {  # name pattern -> echoes rule ARN
  awslocal events put-rule --name "$1" --event-bus-name "$BUS" --event-pattern "$2" --query RuleArn --output text
}

allow_rule_to_send() {  # queue rule_arn: queue policy scoped to the rule (as in real AWS)
  local policy
  policy=$(python3 -c '
import json, sys
q_arn, rule_arn = sys.argv[1], sys.argv[2]
doc = {"Version": "2012-10-17", "Statement": [{
    "Sid": "AllowEventBridgeRule", "Effect": "Allow",
    "Principal": {"Service": "events.amazonaws.com"}, "Action": "sqs:SendMessage", "Resource": q_arn,
    "Condition": {"ArnEquals": {"aws:SourceArn": rule_arn}}}]}
print(json.dumps({"Policy": json.dumps(doc)}))' "${QARN[$1]}" "$2")
  awslocal sqs set-queue-attributes --queue-url "${QURL[$1]}" --attributes "$policy"
}

ORDER_RULE=$(put_rule order-created '{"source":["orders-svc"],"detail-type":["OrderCreated"]}')
awslocal events put-targets --rule order-created --event-bus-name "$BUS" \
  --targets "Id=payments-q,Arn=${QARN[payments-q]}" >/dev/null
allow_rule_to_send payments-q "$ORDER_RULE"
log "rule order-created -> payments-q"

RESULT_RULE=$(put_rule payment-result '{"source":["payments-svc"],"detail-type":["PaymentSucceeded","PaymentFailed"]}')
awslocal events put-targets --rule payment-result --event-bus-name "$BUS" \
  --targets "Id=notify-q,Arn=${QARN[notify-q]}" "Id=orders-status-q,Arn=${QARN[orders-status-q]}" >/dev/null
allow_rule_to_send notify-q "$RESULT_RULE"
allow_rule_to_send orders-status-q "$RESULT_RULE"
log "rule payment-result -> notify-q, orders-status-q"

log "done"
