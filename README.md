# EKS Microservices Platform

[![ci](https://github.com/Reuben-jeffery/eks-microservices-platform/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Reuben-jeffery/eks-microservices-platform/actions/workflows/ci.yml)

A portfolio project with two parts:

- **An event-driven order system:** three small Python services that talk through AWS messaging.
- **The AWS infrastructure to run it:** Terraform for VPC, EKS and Karpenter.

Everything runs locally with Docker Compose and LocalStack, with no AWS bill. The cloud side is built and tested with Terraform, then torn down to save credits.

> **Status:** the three services run end to end locally. The dev VPC is live on AWS (free); EKS and Karpenter were built, verified, then destroyed to save credits. The full build history, with what was verified at each step, is in [`docs/PROGRESS.md`](docs/PROGRESS.md).

---

## Contents

1. [How it works](#how-it-works)
2. [Repository layout](#repository-layout)
3. [The services](#the-services)
4. [Reliability patterns](#reliability-patterns)
5. [Infrastructure (Terraform)](#infrastructure-terraform)
6. [Run it locally](#run-it-locally)
   - [On Kubernetes (kind + Helm)](#on-kubernetes-kind--helm)
7. [Tests](#tests)
8. [CI/CD (GitHub Actions)](#cicd-github-actions)
9. [Security and cost guardrails](#security-and-cost-guardrails)
10. [Roadmap](#roadmap)

---

## How it works

A customer places an order. A payment is attempted. The order status is updated and the customer is notified. Services never call each other directly: every step goes through the event bus.

```mermaid
flowchart LR
    client([Client]) -->|POST /orders| orders

    subgraph orders-svc
        orders[API] -->|same transaction| db[(Postgres<br/>orders + outbox)]
        relay[Outbox relay] -->|reads unpublished rows| db
        consumer[Status consumer]
    end

    relay -->|OrderCreated| bus{{EventBridge<br/>orders-bus}}
    bus --> pq[[payments-q]] --> payments[payments-svc]
    payments -->|PaymentSucceeded /<br/>PaymentFailed| bus
    bus --> sq[[orders-status-q]] --> consumer
    bus --> nq[[notify-q]] --> notify[notify-svc]

    consumer -->|PENDING → PAID / FAILED| db
    notify -->|dedupe by event id| redis[(Redis)]
    orders -->|read cache| redis
```

**Step by step:**

| # | What happens | Where |
|---|---|---|
| 1 | `POST /orders` saves the order (`PENDING`) **and** an `OrderCreated` event row in one database transaction | orders-svc |
| 2 | A background relay publishes unsent event rows to EventBridge every second | orders-svc |
| 3 | EventBridge routes `OrderCreated` to `payments-q` | rule `order-created` |
| 4 | payments-svc simulates a payment (90 % success) and publishes `PaymentSucceeded` or `PaymentFailed` | payments-svc |
| 5 | EventBridge sends the result to **two** queues: `orders-status-q` and `notify-q` | rule `payment-result` |
| 6 | orders-svc updates the order to `PAID` or `FAILED` | orders-svc |
| 7 | notify-svc logs `Order {id} confirmed` or `Order {id} payment failed`, once per event | notify-svc |

Every queue has a dead-letter queue (`<name>-dlq`). A message that fails 3 times is moved there instead of being retried forever.

---

## Repository layout

```text
eks-microservices-platform/
│
├── services/                      ← application code (Python 3.12, FastAPI)
│   ├── orders-svc/                  order API, outbox relay, status consumer
│   │   ├── app/                       source code
│   │   ├── migrations/                Alembic database migrations (0001–0003)
│   │   ├── tests/                     pytest suite (54 tests)
│   │   ├── Dockerfile                 multi-stage build (tests run during the build)
│   │   └── README.md                  service details
│   ├── payments-svc/                payment simulator + DB bootstrap job (30 tests)
│   └── notify-svc/                  customer notifications (27 tests)
│
├── charts/microservice/           ← ONE reusable Helm chart for all 3 services
│                                    (Deployment, Service, ServiceAccount, PDB, ConfigMap)
├── deploy/                        ← Kubernetes deployment config
│   ├── orders.yaml, payments.yaml, notify.yaml   per-service Helm values
│   └── local/                       kind cluster: config, infra (Postgres/Redis/LocalStack),
│                                    overlay values, up.sh / down.sh
│
├── terraform/                     ← AWS infrastructure
│   ├── bootstrap/                   S3 state bucket + GitHub OIDC roles for CI (long-lived)
│   ├── modules/
│   │   ├── vpc/                       network: 3 AZs, public/private/database subnets
│   │   └── eks/                       Kubernetes cluster + system node group
│   └── envs/dev/                    the dev environment: wires the modules together,
│                                    plus Karpenter (karpenter.tf)
│
├── .github/workflows/             ← CI (tests, scans, checks), ECR release, terraform plan
├── scripts/up.sh, down.sh         ← rebuild / tear down the AWS environment (two-step EKS apply)
├── localstack/init/ready.d/       ← creates the bus, queues, DLQs and rules locally
├── tests/karpenter/inflate.yaml   ← load test that makes Karpenter add nodes
├── docker-compose.yml             ← the whole local stack in one file
├── .env.example                   ← copy to .env and set passwords (.env is git-ignored)
└── docs/PROGRESS.md               ← dated build log: what, how, verified, notes
```

**What's inside each service:**

| File | orders-svc | payments-svc | notify-svc |
|---|---|---|---|
| `app/main.py` | HTTP API + startup/shutdown | HTTP API + startup | HTTP probes + startup |
| `app/config.py` | Settings, all from environment variables | same | same |
| Core logic | `outbox.py` (relay), `events.py` (status consumer) | `processor.py` (payment consumer) | `notifier.py` (notification consumer) |
| Data | `models.py` (Order, OutboxEvent) | `models.py` (Payment) | Redis keys only |
| Extra | `migrations/` (Alembic) | `db.py` | `logging_json.py` (JSON logs) |

---

## The services

### orders-svc (port 8000)

| Endpoint | What it does |
|---|---|
| `POST /orders` | Validates the order, computes the total, saves it as `PENDING` with its `OrderCreated` event. Returns `201` |
| `GET /orders/{id}` | Returns the order. Cached in Redis for 60 s (`X-Cache: HIT` or `MISS`) |
| `GET /healthz` | Is the process alive? |
| `GET /readyz` | Can it reach Postgres and Redis? `503` if not |

Example:

```bash
curl -X POST http://127.0.0.1:8000/orders -H 'content-type: application/json' -d '{
  "customer_id": "cust-123",
  "currency": "USD",
  "items": [{"sku": "SKU-1", "quantity": 2, "unit_price": "12.50"}]
}'
```

Details: [`services/orders-svc/README.md`](services/orders-svc/README.md)

### payments-svc (port 8001)

- Reads `OrderCreated` from `payments-q` and simulates a payment.
- **Success rate** is set with `PAYMENT_SUCCESS_RATE`, default `0.9`.
- **Publishes** the result back to the bus.
- **Data:** keeps its own `payments` database, one row per order.
- **Endpoint:** `GET /payments/{order_id}` shows the payment.

### notify-svc (port 8002)

- Reads payment results from `notify-q` and sends one notification per event. For now, a notification is a structured JSON log line.
- **Duplicate protection:** remembers each event ID in Redis for 24 hours, so a redelivered message never notifies twice.

Details: [`services/notify-svc/README.md`](services/notify-svc/README.md)

---

## Reliability patterns

SQS and EventBridge deliver messages **at least once**, and anything can fail mid-step. Each service is designed so that retries and duplicates are harmless:

| Problem | Solution | Service |
|---|---|---|
| The order is saved but the event is lost (crash, EventBridge down) | **Transactional outbox:** the order and its event are written in one transaction; a relay publishes later and retries until it succeeds | orders-svc |
| Two relay replicas send the same event | `SELECT … FOR UPDATE SKIP LOCKED`: each row is locked by one relay at a time | orders-svc |
| `OrderCreated` arrives twice, so the customer is charged twice | **Idempotent by `order_id`:** one payment row per order; a repeat is ignored (the stored result is only published if it wasn't already) | payments-svc |
| A late or duplicate payment result overwrites the status | **Conditional update:** `UPDATE … WHERE status = 'PENDING'`; later results are ignored | orders-svc |
| A payment result arrives twice, so two notifications go out | **Dedupe by event id:** Redis `SET NX`, 24 h TTL | notify-svc |
| A message can never be processed (bad JSON, unknown type) | Left on the queue, then moved to a **DLQ** after 3 attempts | all |
| A worker crashes mid-message | The message is **deleted only after it's fully handled**, so SQS redelivers it | all |
| A dependency is down | `/readyz` returns `503`; consumers retry with backoff instead of crashing | all |

Each pattern was also tested on the running stack (for example by pausing LocalStack and replaying messages on purpose). The results are in [`docs/PROGRESS.md`](docs/PROGRESS.md).

---

## Infrastructure (Terraform)

**Tools:** Terraform ≥ 1.10, AWS provider v6, and the `terraform-aws-modules` community modules.

| Layer | What it creates | Notes |
|---|---|---|
| `bootstrap/` | S3 bucket for Terraform state | Versioned, encrypted, public access blocked, `prevent_destroy`. State locking uses S3 lockfiles (`use_lockfile`), with no DynamoDB table |
| `modules/vpc` | VPC `10.0.0.0/16` across 3 AZs | Public, private and database subnets; the database subnets have no internet route; a single NAT gateway (currently **off**); a free S3 gateway endpoint |
| `modules/eks` | EKS 1.37 cluster | Private and public API endpoint, with public access limited to an admin IP; access-entry auth; add-ons vpc-cni, coredns, kube-proxy, pod-identity-agent; control-plane logs kept 7 days; 2 × `m7i-flex.large` system nodes |
| `envs/dev/karpenter.tf` | Karpenter 1.15.3 autoscaler | IAM via Pod Identity. NodePool: on-demand `m7i-flex.large` / `c7i-flex.large`, max 8 vCPU, scales down empty or underused nodes after 1 min |
| `envs/dev/ecr.tf` | ECR `orders-svc`, `payments-svc`, `notify-svc` | Immutable tags, scan on push, keep the last 10 images |
| `envs/dev/data_stores.tf` | RDS PostgreSQL 16 `db.t4g.micro` (20 GiB gp3), ElastiCache Redis 7.1 `cache.t3.micro` | Database subnets, encrypted, reachable only from the EKS node SG. RDS password managed by RDS in Secrets Manager; Redis requires TLS plus an AUTH token generated by Terraform and stored in Secrets Manager |
| `envs/dev/messaging.tf` | EventBridge `orders-bus`, SQS queues + DLQs | Same rules as the LocalStack init script; SSE-SQS; each queue accepts only its rule, TLS only |
| `envs/dev/pod_identity.tf` | One IAM role per service | Least privilege: each service's own queue, the bus, and only the secrets it needs |

**`enable_eks`** (default `false`) switches EKS, Karpenter, the NAT gateway, the Pod Identity associations and the database ingress rules on and off together. The data stores, queues, ECR and IAM roles don't depend on it.

**Scripts:**

```bash
scripts/up.sh      # rebuild on AWS: two applies (-target=module.vpc -target=module.eks, then the rest)
scripts/down.sh    # destroy everything except the VPC and the state bucket, then NAT off
```

Rebuilding EKS takes two applies because Karpenter's manifests use the kubectl provider, which can't be configured until the cluster endpoint exists. `up.sh` writes `enable_eks = true` to a git-ignored `eks.auto.tfvars`, so a plain `terraform plan` afterwards keeps the cluster. `down.sh` removes it.

> **Current state:** only the VPC exists. NAT is off, so it costs $0.

---

## Run it locally

**You need:** Docker with Compose v2.

```bash
cp .env.example .env              # then replace the change-me passwords
docker compose up -d --build      # builds the 3 services and runs their tests during the build
```

**Services:**

| Service | URL |
|---|---|
| orders-svc | http://127.0.0.1:8000/readyz |
| payments-svc | http://127.0.0.1:8001/readyz |
| notify-svc | http://127.0.0.1:8002/readyz |
| LocalStack (SQS + EventBridge) | http://127.0.0.1:4566 |

All ports are bound to `127.0.0.1` only. Postgres and Redis are not exposed at all.

**Useful commands:**

```bash
docker compose logs -f notify-svc        # watch notifications arrive
docker compose pause localstack          # simulate an AWS outage (keeps state)
docker compose unpause localstack
docker compose down                      # stop everything, keep the database volume
```

> Use `pause`, not `stop`, to simulate an outage. LocalStack keeps no state, so `stop` deletes all queues and rules. They are re-created on start, but events published in the meantime are lost.


### On Kubernetes (kind + Helm)

The same three images run on a local **kind** cluster, deployed with the shared Helm chart in [`charts/microservice`](charts/microservice/README.md):

```bash
docker compose build          # builds orders-svc:local, payments-svc:local, notify-svc:local
deploy/local/up.sh            # cluster + infra + secrets + 3 helm releases (safe to re-run)
kubectl -n apps get pods -o wide
kubectl -n apps port-forward svc/orders-svc 8080:80   # then: curl http://127.0.0.1:8080/readyz
deploy/local/down.sh          # delete the cluster
```

| What | How it's set up |
|---|---|
| Cluster | 1 control plane + 3 workers, labelled `zone-a`, `zone-b`, `zone-c`, so replicas spread like they would across AZs |
| `infra` namespace | Postgres (StatefulSet), Redis, LocalStack 4.14.0 (SQS + EventBridge, created by the same init script as Compose) |
| `apps` namespace | `orders-svc`, `payments-svc` and `notify-svc`, 2 replicas each, one Helm release per service |
| Secrets | Built by `up.sh` from `.env` and passed on stdin; never printed and never in git. The chart only references them |

---

## Tests

Each service's tests run **inside its Docker build** (the `test` stage), so a failing test fails the build. The tests need no real services: they use moto (fake AWS), fakeredis and SQLite.

| Service | Tests | Command |
|---|---|---|
| orders-svc | 54 | `docker build --target test services/orders-svc` |
| payments-svc | 30 | `docker build --target test services/payments-svc` |
| notify-svc | 27 | `docker build --target test services/notify-svc` |
| Helm chart | lint, render assertions, 12 negative tests | `charts/microservice/check.sh` |

---

## CI/CD (GitHub Actions)

| Workflow | Runs on | What it does | AWS access |
|---|---|---|---|
| [`ci.yml`](.github/workflows/ci.yml) | every push and pull request | The 3 test suites (Dockerfile `test` stages). Trivy scan of each runtime image, failing on fixable HIGH/CRITICAL and uploading results to code scanning. Helm `check.sh`. `terraform fmt`/`validate` for both stacks. gitleaks over the full history. shellcheck and actionlint | none |
| [`release.yml`](.github/workflows/release.yml) | push to `main` touching `services/**`, manual | Tests again, then builds each runtime image and pushes `sha-<commit>` to ECR (immutable tags). Skips with a notice when the ECR repos don't exist (stack down) | role `gha-ecr-push` |
| [`terraform-plan.yml`](.github/workflows/terraform-plan.yml) | push to `main` touching `terraform/**`, Mondays, manual | Read-only `terraform plan` of `envs/dev` and `bootstrap`. Prints only the action and address of each change, as a job summary | role `gha-terraform-plan` |

**No AWS keys in GitHub.** Each job that needs AWS gets a short-lived OIDC token from GitHub and swaps it for temporary credentials (1 hour at most). The roles live in [`terraform/bootstrap/github_oidc.tf`](terraform/bootstrap/github_oidc.tf):
- Both trust only this repository's `main` branch (exact `sub` match), so pull requests, forks and other branches can't assume them.
- `gha-ecr-push` can push only to the three service repositories.
- `gha-terraform-plan` has `ReadOnlyAccess`, plus read on the Terraform-generated Redis secret (needed to refresh it). An explicit deny stops it from writing the state bucket. Plans run with `-lock=false`.

**Nothing account-specific in logs.** The repo is public, so:
- The full plan is never printed (it contains ARNs and IPs).
- The account ID, admin CIDRs and state bucket are repo secrets, which GitHub masks wherever they appear in a log.

**Repository secrets** (Settings → Secrets and variables → Actions). Without them, the two AWS workflows skip with a notice:

| Secret | Value |
|---|---|
| `AWS_ACCOUNT_ID` | 12-digit account ID (used for the ECR host, and masked) |
| `AWS_ECR_PUSH_ROLE_ARN` | `terraform -chdir=terraform/bootstrap output -raw github_ecr_push_role_arn` |
| `AWS_TF_PLAN_ROLE_ARN` | `terraform -chdir=terraform/bootstrap output -raw github_terraform_plan_role_arn` |
| `TF_STATE_BUCKET` | the bucket name from `backend.hcl` |
| `TF_ADMIN_CIDRS` | HCL list, as in `terraform.tfvars`, e.g. `["198.51.100.7/32"]` |

**Supply chain:**
- Every action is pinned to a full commit SHA.
- Tools (Trivy, Helm, gitleaks, actionlint) are downloaded from their releases and checked against a SHA-256.
- Tokens are read-only by default, with write scopes only on the jobs that need them.
- [Dependabot](.github/dependabot.yml) opens weekly grouped updates for actions, pip, Docker base images and Terraform providers.

---

## Security and cost guardrails

- **No secrets in git:** passwords live in `.env`; the state-bucket name and admin IP live in `backend.hcl` and `terraform.tfvars`. All of these are git-ignored. History is scanned with **gitleaks** before every push, and again in CI on every push.
- **Hardened containers:**
  - Run as a non-root user (UID 10001).
  - Read-only filesystem, all Linux capabilities dropped, `no-new-privileges`.
  - No pip in the final image.
- **AWS access:** a dedicated IAM admin user instead of the root user; the root access key was deleted.
- **Cost controls:**
  - The AWS Budget `monthly-cost-guard` ($20/month) sends email alerts at 50 % and 80 % of actual spend and 100 % of forecast.
  - Expensive resources (EKS, NAT gateway) are destroyed when not in use.

---

## Roadmap

- Deploy the services to EKS with the Helm chart and Argo CD (GitOps). The chart already runs on a local kind cluster.
- Scale the consumers on queue depth (KEDA) and give them AWS access through EKS Pod Identity.
- Move data to managed AWS services: Aurora (Postgres) and ElastiCache (Redis).
- Observability: metrics, dashboards and alerts (for example, unpublished outbox rows and DLQ depth).
- Load tests (k6) and chaos tests.
