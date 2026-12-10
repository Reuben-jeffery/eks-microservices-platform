# Progress Log

## 2026-11-26 — AWS cost guardrail: `monthly-cost-guard` budget

**What:** Created an AWS Budget to alert on account spend before the EKS work starts costing real money.

| Setting | Value |
|---|---|
| Budget name | `monthly-cost-guard` |
| Type | `COST` |
| Period | `MONTHLY` (resets on the 1st, started 2026-11-01) |
| Limit | $20.00 USD |
| Cost basis | Unblended; includes tax, support and subscriptions; credits and refunds are subtracted |

**Alerts** (all email to <ALERT_EMAIL>):

| Type | Threshold | Fires at |
|---|---|---|
| ACTUAL | > 50% | $10 spent |
| ACTUAL | > 80% | $16 spent |
| FORECASTED | > 100% | Forecast to exceed $20 by month end |

**How:**

1. Got the account ID: `aws sts get-caller-identity --query Account --output text`
2. Created the budget and alerts in one call:
   `aws budgets create-budget --account-id <ACCOUNT_ID> --budget file://budget.json --notifications-with-subscribers file://notifications.json`
3. Verified the budget with `aws budgets describe-budgets`, the alerts with `describe-notifications-for-budget`, and the emails with `describe-subscribers-for-notification`.

**Status:** Verified on 2026-11-26. Spend so far: $0.00 actual, $0.023 forecast.

**Notes:**

- A budget only alerts; it does **not** stop spending.
- Billing data refreshes about 3 times a day, so alerts can arrive 8–24 hours after a threshold is crossed.
- Forecasts need a few weeks of billing history before they're reliable.
- An EKS control plane alone costs about $73/month (~$0.10/hr), so tear clusters down when they're not in use. Raise the limit once the platform runs for long periods.

**Related setup done the same day:**

- IAM group `Admins` (with `AdministratorAccess`) and IAM user `Jeff-admin`. The CLI profile `Jeff-admin` (us-east-1) is the default via `AWS_PROFILE` in `~/.bashrc`.
- The root user has no access keys and MFA is enabled. The root CLI login session was removed from this machine.

## 2026-11-26 — Terraform remote state: bootstrap bucket + dev backend

**What:** Created the S3 bucket that holds Terraform remote state, and pointed the `dev` environment at it.

**Tooling:** Installed Terraform **v1.17.2** to `~/.local/bin/terraform` (needs ≥ 1.10 for S3-native state locking). The download's HashiCorp GPG signature and SHA256 checksum were verified. AWS provider `hashicorp/aws` is `~> 5.0`, locked at **5.100.0** in `terraform/bootstrap/.terraform.lock.hcl`.

**`terraform/bootstrap`** (keeps its own state locally; it can't be stored in the bucket it creates):

| Resource | Setting |
|---|---|
| `aws_s3_bucket.tfstate` | `eks-platform-tfstate-<ACCOUNT_ID>` (us-east-1), `lifecycle { prevent_destroy = true }` |
| `aws_s3_bucket_versioning` | `Enabled`, so every past state version is kept |
| `aws_s3_bucket_server_side_encryption_configuration` | SSE-S3 (`AES256`) |
| `aws_s3_bucket_public_access_block` | All four blocks `true` |

The account ID comes from `data.aws_caller_identity` rather than being hard-coded.

**How:** `terraform init` → `fmt -check` → `validate` → `plan -out=tfplan` (reviewed: 4 to add, 0 to change, 0 to destroy) → `apply tfplan`.

**Verified:**
- AWS CLI shows versioning `Enabled`, encryption `AES256`, and all public-access blocks `true`.
- A follow-up `terraform plan -detailed-exitcode` returned 0 (no drift).

**`terraform/envs/dev/backend.tf`:** S3 backend using that bucket, key `dev/terraform.tfstate`, region `us-east-1`, `use_lockfile = true` (S3 lock file, no DynamoDB table), `encrypt = true`. `terraform init` in `envs/dev` configured the backend successfully. No state has been written yet.

**Notes:**
- The bootstrap state started out local (`terraform/bootstrap/terraform.tfstate`, git-ignored). It was migrated into the bucket later the same day; see the next entry.
- `.gitignore` now also excludes saved plan files (`tfplan`, `*.tfplan`).
- To actually delete the bucket you must first remove `prevent_destroy`, then empty every object version.

## 2026-11-26 — Bootstrap state migrated into S3

**What:** Moved the `terraform/bootstrap` state from a local file into the bucket it manages, so it's versioned, encrypted and not tied to one machine.

**How:**

1. Backed up the local state and recorded what it tracked (serial 5, 4 resources plus the caller-identity data source).
2. Added an S3 backend to `terraform/bootstrap/versions.tf`: bucket `eks-platform-tfstate-<ACCOUNT_ID>`, key `bootstrap/terraform.tfstate`, region `us-east-1`, `use_lockfile = true`, `encrypt = true`.
3. Ran `terraform init -migrate-state -force-copy`.

**Verified before deleting anything local:**

- `s3://eks-platform-tfstate-<ACCOUNT_ID>/bootstrap/terraform.tfstate` exists: 6,472 bytes, SSE `AES256`, versioned. No stale lock file was left.
- `.terraform/terraform.tfstate` shows backend `s3` with the expected bucket and key, and `terraform state list` shows the same 5 entries.
- Apart from `lineage` and `serial`, the S3 state is identical to the original local state. Terraform wrote it as a new state history (serial 1, new lineage); resources and attributes are unchanged.
- `terraform plan -detailed-exitcode` returned 0 (no changes).

**Cleanup:** Deleted the local `terraform.tfstate` (emptied by the migration) and `terraform.tfstate.backup`. `plan` and `output` still work from S3 alone.

**State layout in the bucket now:**

| Key | Stack |
|---|---|
| `bootstrap/terraform.tfstate` | `terraform/bootstrap` (the bucket itself) |
| `dev/terraform.tfstate` | `terraform/envs/dev` (backend configured; nothing written until the first apply) |

**Notes:**

- The bootstrap stack now depends on the bucket it manages. If the bucket is ever lost: remove the `backend "s3"` block, recreate the bucket with local state, then migrate again.
- To roll back a bad state write, restore an earlier object version in S3 (versioning is on).

## 2026-11-26 — Dev VPC (`terraform/modules/vpc` + `envs/dev`)

**What:** A reusable VPC module wrapping `terraform-aws-modules/vpc/aws` (`~> 5.0`, resolved to **5.21.0**), applied in `terraform/envs/dev` as `eks-platform-dev` (`10.0.0.0/16`, us-east-1a/b/c).

**Module inputs:** `name`, `cidr` (validated as a /16), `azs` (validated as exactly 3), `enable_nat` (bool, default `true`).
**Outputs:** `vpc_id`, `vpc_cidr_block`, `public_subnet_ids`, `private_subnet_ids`, `database_subnet_ids`, `database_subnet_group_name`, `s3_gateway_endpoint_id`.

**Subnet layout** (calculated from `cidr` with `cidrsubnet`):

| Tier | 1a | 1b | 1c | Route table | Tags |
|---|---|---|---|---|---|
| Private (/20) | 10.0.0.0/20 | 10.0.16.0/20 | 10.0.32.0/20 | `eks-platform-dev-private`: local, `0.0.0.0/0` → NAT, S3 prefix list → endpoint | `kubernetes.io/role/internal-elb=1`, `karpenter.sh/discovery=eks-platform-dev` |
| Public (/24) | 10.0.48.0/24 | 10.0.49.0/24 | 10.0.50.0/24 | `eks-platform-dev-public`: local, `0.0.0.0/0` → IGW | `kubernetes.io/role/elb=1` |
| Database (/24) | 10.0.52.0/24 | 10.0.53.0/24 | 10.0.54.0/24 | `eks-platform-dev-db`: **local only, no internet route** | — |

The private subnets are /20s because the EKS VPC CNI gives each pod a real VPC IP. 10.0.55.0 – 10.0.255.255 is free for later.

**Other settings:**
- DNS hostnames and DNS support are on.
- One NAT gateway (`single_nat_gateway = true`, controlled by `enable_nat`), in the us-east-1a public subnet with an Elastic IP.
- DB subnet group `eks-platform-dev` spans the 3 database subnets.
- `create_database_subnet_route_table = true`, with the internet-gateway and NAT routes for DB subnets explicitly off.
- S3 **gateway** VPC endpoint (`com.amazonaws.us-east-1.s3`) attached to the private route table.
- The module manages the VPC's default route table, NACL and security group. The default security group has no rules.
- Default tags: `Project=eks-platform`, `Env=dev`, `ManagedBy=terraform`.

**How:**
1. `terraform init` → `fmt -check -recursive` → `validate` → `plan` (30 resources, reviewed).
2. Changed before applying: added the DB route table and the S3 endpoint. Re-plan diff: +2 resources (`aws_route_table.database`, `aws_vpc_endpoint.s3`), nothing else changed.
3. `terraform apply tfplan`: **32 added, 0 changed, 0 destroyed.**

**Verified with the AWS CLI:**
- DNS hostnames and support are `true`.
- Each subnet's route table and routes match the table above. The DB subnets only have `10.0.0.0/16 → local`.
- The S3 endpoint is `available`, type Gateway, attached to the private route table.
- The NAT gateway is `available` in the us-east-1a public subnet.
- The DB subnet group status is `Complete` with all 3 subnets.
- The state is at `s3://eks-platform-tfstate-<ACCOUNT_ID>/dev/terraform.tfstate` (AES256), and no lock file was left behind.
- A follow-up `terraform plan -detailed-exitcode` returned 0 (no drift).

**IDs:**

| Resource | ID |
|---|---|
| VPC | `vpc-006a77bf6234374dd` |
| NAT gateway | `nat-0132451d1456f322d` |
| S3 endpoint | `vpce-00bc17c099e6ddebc` |

**Cost (us-east-1):** about **$36.50/month** fixed:
- NAT gateway: $0.045/hr ≈ $32.85
- Elastic IP: $0.005/hr ≈ $3.65
- Everything else, including the S3 gateway endpoint: free

Traffic adds $0.045/GB processed by NAT, plus $0.01/GB each way for cross-AZ traffic from 1b/1c to the NAT in 1a. S3 traffic from the private subnets skips NAT through the endpoint.

⚠️ This is above the $20 `monthly-cost-guard` budget: expect the 50% alert after about 8 days. To pause the cost, set `enable_nat = false` in `envs/dev/main.tf` and apply. That removes the NAT gateway and EIP; the rest of the VPC is free.

**Notes:**
- A single NAT gateway is a single point of failure (us-east-1a). That's fine for dev; prod should use one per AZ.
- Next cost saver to consider: ECR interface endpoints. They're not free (~$7.30/month per AZ each), so they're only worth it once image pulls through NAT get large.

## 2026-11-26 — Dev EKS cluster (`terraform/modules/eks` + `envs/dev`)

**What:** A reusable EKS module wrapping `terraform-aws-modules/eks/aws` (`~> 21.0`, resolved to **21.30.2**, the latest major), applied in `envs/dev` as cluster **`eks-platform-dev`** on Kubernetes **1.37**, using the dev VPC's private subnets.

**Provider upgrade (required by EKS v21, which needs `aws >= 6.59`):**
- AWS provider `~> 5.0` → `~> 6.0` (locked at **6.74.0**) in `envs/dev`, `modules/vpc` and `modules/eks`.
- VPC module `~> 5.0` → `~> 6.0` (**6.9.0**). `data.aws_region.current.name` → `.region` (fixes a deprecation warning).
- A plan-only test on a copy first confirmed **0 changes** to the live VPC. The real plan then showed all 32 VPC resources as no-op.
- `terraform/bootstrap` stays on `~> 5.0`; it's a separate stack and unaffected.

**Cluster settings (verified with `aws eks describe-cluster`):**

| Setting | Value |
|---|---|
| Version / upgrade policy | 1.37 (standard support until 2027-12-01) / `STANDARD`: AWS auto-upgrades instead of moving to paid extended support ($0.60/hr) |
| Subnets | 3 private subnets, for both the control plane and the nodes |
| API endpoint | Private ✅; public ✅ only from the admin IP `/32` (`var.admin_cidrs`, set in git-ignored `terraform.tfvars`; see `terraform.tfvars.example`) |
| Auth | `authentication_mode = API`, no `aws-auth` ConfigMap (confirmed `NotFound`). `enable_cluster_creator_admin_permissions = false` |
| Admin access | Access entry `user/Jeff-admin` → `AmazonEKSClusterAdminPolicy`, cluster scope |
| Control plane logs | api, audit, authenticator → `/aws/eks/eks-platform-dev/cluster`, **7-day** retention |
| Secrets encryption | Customer-managed KMS key (module default) |
| IRSA | IAM OIDC provider created (module default). Pod Identity agent also installed |
| Node SG tag | `karpenter.sh/discovery=eks-platform-dev` |

**Add-ons** (all `ACTIVE`):

| Add-on | Version |
|---|---|
| vpc-cni | v1.23.3-eksbuild.2 (installed before nodes) |
| eks-pod-identity-agent | v1.5.0-eksbuild.3 (installed before nodes) |
| coredns | v1.14.7-eksbuild.35 |
| kube-proxy | v1.37.0-eksbuild.39 |

**Node group `system`:**
- 2× **m7i-flex.large** (2 vCPU / 8 GiB), ON_DEMAND, min 2 / max 2 / desired 2.
- Label `role=system`, Amazon Linux 2023, IMDSv2 required (hop limit 1).
- Nodes are in us-east-1b (10.0.27.101) and us-east-1c (10.0.41.1).

**How it went:**
1. `init -upgrade` → `fmt` → `validate` → `plan` (37 to add, VPC no-op). Added `upgrade_policy = STANDARD`; re-plan diff: only `aws_eks_cluster.upgrade_policy` changed.
2. First apply: the cluster, add-ons, IAM and security groups were created (control plane took 11m42s). **The node group got stuck in `CREATING`.** The ASG reported: `InvalidParameterCombination - The specified instance type is not eligible for Free Tier.`
3. Cause: the account is on the **AWS Free plan** (`aws freetier get-account-plan-state`), which only allows free-tier-eligible types: t3/t4g/t8i/t9g micro and small, c7i-flex.large, m7i-flex.large. t3.medium is blocked.
4. Decision: stay on the Free plan and switch to **m7i-flex.large**, min 2 / max 2. Interrupted the stuck apply with SIGINT; the lock was released and the node group was marked tainted.
5. Re-plan: replace the node group (`replace_because_tainted`, t3.medium → m7i-flex.large, max 3 → 2), plus the remaining coredns and kube-proxy add-ons. Apply: **3 added, 0 changed, 1 destroyed**. The new node group took 1m41s; deleting the old one took 14m14s.

**Verified:**
- `aws eks update-kubeconfig --region us-east-1 --name eks-platform-dev`, then `kubectl get nodes`: **both nodes `Ready`**, v1.37.1-eks, `role=system`, m7i-flex.large.
- `kubectl auth whoami` shows Jeff-admin's principal ID.
- All 8 kube-system pods are `Running`: aws-node, coredns, eks-pod-identity-agent and kube-proxy, two of each.
- State has no tainted or deposed objects and no lock file left. `terraform plan -detailed-exitcode` returned 0.

**Tooling:** Installed `kubectl` **v1.37.3** to `~/.local/bin` (SHA256 verified against dl.k8s.io).

**Cost (us-east-1, on-demand):**

| Item | Rate | ≈ Monthly |
|---|---|---|
| EKS control plane | $0.10/hr | $73.00 |
| 2× m7i-flex.large | ~$0.096/hr each | ~$70.00 |
| Node root disks | 2× 20 GB gp3 | ~$3.20 |
| KMS key | | ~$1.00 |
| Control plane logs | $0.50/GB ingested | ~$0.50–2.50 |
| **EKS subtotal** | | **≈ $148** |
| **With the VPC (NAT + EIP ≈ $36.50)** | ≈ $0.25/hr | **≈ $184** (~$6/day) |

**⚠️ Account notes:**
- **AWS Free plan:** $131.46 credits left (as of this entry); the **plan expires 2026-12-13**. At about $6/day, the credits cover roughly 3 weeks, but the plan ends first. AWS closes Free-plan accounts when the plan expires or credits run out, unless the account is upgraded to the paid plan.
- **The `monthly-cost-guard` budget won't alert while credits cover the spend:** it uses `IncludeCredit: true`, so net spend shows about $0. Watch remaining credits with `aws freetier get-account-plan-state`, or change the budget to exclude credits.
- To stop the spend, destroy the EKS module (`terraform destroy -target=module.eks`) and/or set `enable_nat = false`.
- The `modules/eks` default instance type is still `t3.medium`, which this account can't launch. `envs/dev` overrides it.
- The public endpoint only allows the current admin IP. If that IP changes, update `terraform.tfvars` and apply.

## 2026-11-26 — Karpenter autoscaling (`envs/dev/karpenter.tf`)

**What:** Karpenter **1.15.3** (the line that supports Kubernetes 1.37, per karpenter.sh's compatibility table) on `eks-platform-dev`, using **EKS Pod Identity** (no IRSA).

**AWS side:** `terraform-aws-modules/eks/aws//modules/karpenter`, with the same `~> 21.0` constraint as the EKS module (both resolve to **21.30.2**).

| Piece | Details |
|---|---|
| Controller IAM role | `KarpenterController-…`, bound to `kube-system/karpenter` via `aws_eks_pod_identity_association` |
| Controller policy | **Inline** (`enable_inline_policy = true`); see the fix below |
| Node IAM role | `Karpenter-eks-platform-dev-…` with AmazonEKSWorkerNodePolicy, AmazonEKS_CNI_Policy, AmazonEC2ContainerRegistryPullOnly and **AmazonSSMManagedInstanceCore**, plus an EKS access entry (type `EC2_LINUX`) |
| Interruption handling | SQS `Karpenter-eks-platform-dev` (SSE, 5-minute retention). EventBridge rules for spot interruption, rebalance, instance state change, AWS Health and capacity-reservation interruption |

**Controller:**
- `helm_release` from `oci://public.ecr.aws/karpenter/karpenter` 1.15.3 in `kube-system`.
- Values: `nodeSelector: role=system`, `settings.clusterName`, `settings.interruptionQueue`, `serviceAccount.name=karpenter`.
- 2 replicas, one on each system node.

**What it launches** (`alekc/kubectl` `kubectl_manifest`, which can plan custom resources before their definitions are installed):

- **EC2NodeClass `default`:**
  - `amiSelectorTerms: alias al2023@latest`
  - Subnets and security groups found by tag `karpenter.sh/discovery=eks-platform-dev`, which resolves to the 3 private subnets and the node SG `sg-0da53dd0a569acd12`
  - Instances tagged Project/Env and `ManagedBy=karpenter`
- **NodePool `default`:**
  - `capacity-type In [on-demand]`
  - `instance-type In [m7i-flex.large, c7i-flex.large]` (Free plan eligible)
  - `limits.cpu: 8`
  - `consolidationPolicy: WhenEmptyOrUnderutilized`, `consolidateAfter: 1m`

**Providers added to `envs/dev`:** `hashicorp/helm` `~> 3.0` (3.3.0) and `alekc/kubectl` `~> 3.0` (3.0.1). Both sign in with `aws eks get-token` (the Jeff-admin profile), so no long-lived credentials are stored.

**How it went:**
1. Plan: 25 to add, all 69 existing resources no-op. Approved, with `inflate` pinned to the Karpenter pool.
2. First apply: 20 resources created. Then **`aws_iam_policy.controller` hung at `Creating...`**. CloudTrail showed `CreatePolicy` failing with `LimitExceededException: Cannot exceed quota for PolicySize: 6144`: the generated policy is **6,194 characters**, and the provider retries that error forever. Meanwhile the chart installed and the controller crash-looped (`UnauthorizedOperation: ec2:DescribeInstanceTypes`), because its role had no policy.
3. Fix: set `enable_inline_policy = true` (inline role policies allow 10,240 characters). Stopped the apply with SIGINT (lock released) and deleted the failed Helm release record (`sh.helm.release.v1.karpenter.v1`, status `failed`; it wasn't in state).
4. Re-plan: 4 to add (inline policy, helm_release, EC2NodeClass, NodePool); the never-created managed policy and its attachment were dropped. Applied: **4 added, 0 changed, 0 destroyed**. Recreated the crash-looping pods so they picked up the new permissions straight away. The controller then had 2/2 `Running` and 0 errors.

**Verified:**
- EC2NodeClass `Ready=True`: subnets, security groups, AMIs and instance profile all resolved. NodePool `Ready=True`.
- A follow-up `terraform plan -detailed-exitcode` returned 0.

**Scale test** (`tests/karpenter/inflate.yaml`: `registry.k8s.io/pause:3.10`, 1 CPU request, `nodeSelector karpenter.sh/nodepool=default`):

| Step | Result |
|---|---|
| Scale to 5 | 4 NodeClaims within **10 s**, all **c7i-flex.large on-demand** in us-east-1c. All 4 nodes `Ready` by **~38 s**. 4 pods `Running` (one per node, none on the system nodes) |
| 5th pod | Stayed `Pending`: *"all available instance types exceed limits for nodepool"*. That's the `cpu: 8` limit (4 × 2 vCPU), working as intended |
| Scale to 0 | Empty nodes consolidated one at a time (default 10% disruption budget). All 4 nodes and NodeClaims gone in **157 s**, and the 4 EC2 instances `terminated` |
| Cleanup | Deleted the `inflate` deployment. Cluster is back to the 2 system nodes |

**Cost:**
- Karpenter itself is about **$0/month**:
  - IAM, Pod Identity and EventBridge are free.
  - SQS long-polling uses about 130k requests/month, within the 1M free tier.
  - The controller runs on the existing system nodes.
- Nodes are billed only while they run:
  - c7i-flex.large ≈ $0.085/hr
  - m7i-flex.large ≈ $0.096/hr
  - plus a 20 GiB gp3 root disk each
- Worst case at the `cpu: 8` cap is 4 nodes ≈ $0.39/hr. The test itself cost about $0.03.

**Notes:**
- The on-demand vCPU quota is 16: 4 for the system nodes plus at most 8 from Karpenter.
- Karpenter preferred c7i-flex.large (cheapest) and packed everything into one AZ (us-east-1c). Add a topology spread constraint to workloads if they need to be spread across AZs.
- The controller has no CPU/memory requests (chart default). Consider setting requests once more workloads share the system nodes.

## 2026-11-26 — Teardown to save credits: EKS + Karpenter destroyed, NAT off

**Why:** The account is on the AWS Free plan ($131.46 credits, expires 2026-12-13). With EKS running, the dev environment cost about $6/day. It's now back to the free VPC only.

**How:**

1. Pre-checks: 0 Karpenter NodeClaims, 0 Karpenter EC2 instances and 0 `LoadBalancer` services, so nothing would be stranded once the controller was gone.
2. `terraform plan -destroy -target=module.karpenter -target=module.eks -out=destroy.tfplan`:

   | Group | To destroy |
   |---|---|
   | `module.karpenter` | 21 |
   | `module.eks` | 37 |
   | Dependent root resources: `helm_release.karpenter` and both `kubectl_manifest`s | 3 |
   | **Total** | **61** (0 add/change, VPC untouched) |

3. Applied it, in dependency order: NodePool/EC2NodeClass → Helm release → Karpenter AWS resources → add-ons → node group (8m10s) → cluster (2m55s) → security groups. Result: **0 added, 0 changed, 61 destroyed**.
4. Set `enable_nat = false` in `envs/dev/main.tf`.
5. `terraform plan -target=module.vpc`: 3 to destroy (`aws_route.private_nat_gateway`, `aws_nat_gateway.this`, `aws_eip.nat`). An untargeted plan would have shown **59 to add**, re-creating EKS.
6. Applied it: **0 added, 0 changed, 3 destroyed** (NAT gateway took 1m2s).

**Verified:**

| Check | Result |
|---|---|
| EC2 instances (not terminated), all regions | 0 |
| NAT gateways (active), all regions | 0 (`nat-0132451d1456f322d` is `deleted`) |
| Elastic IPs, all regions | 0 |
| EKS clusters, all regions | 0 |
| EBS volumes / ALB-NLB / classic ELB (us-east-1) | 0 / 0 / 0 |
| Public IPv4 addresses in the VPC | 0 |
| Leftover Karpenter instance profile / IAM roles / ENIs | none |
| KMS key (EKS secrets) | `PendingDeletion`, deletes 2026-12-26 (not billed while pending) |

- **Left in `vpc-006a77bf6234374dd` (all free):** 9 subnets, 4 route tables, the IGW, the S3 gateway endpoint, DB subnet group `eks-platform-dev`, and the default SG.
- The private route table now has only `10.0.0.0/16 → local` and S3 prefix list → `vpce-00bc17c099e6ddebc`, so private subnets have no internet egress.
- Terraform state holds 30 VPC resources and nothing else. `terraform plan -target=module.vpc -detailed-exitcode` returned 0.

**Cost now:** about **$0/day**. Remaining credits showed $131.46 right after the teardown; billing lags several hours, so the day's EKS usage hadn't been deducted yet.

**⚠️ Before the next apply in `envs/dev`:** the config still declares `module.eks` and `module.karpenter`, so a plain `terraform apply` re-creates the cluster (~59 resources).
- **While EKS should stay off:** use `terraform plan/apply -target=module.vpc` for VPC changes.
- **To bring EKS back:**
  1. Set `enable_nat = true` (nodes need egress to pull images and reach AWS APIs).
  2. `terraform apply -target=module.vpc`.
  3. `terraform apply` to re-create EKS and Karpenter.
  4. `aws eks update-kubeconfig --region us-east-1 --name eks-platform-dev`.
  5. Check that `admin_cidrs` in `terraform.tfvars` still matches your current IP.
- **Possible follow-up:** an `enable_eks` toggle so teardown and re-create is a single variable.

## 2026-11-26 — Pre-publish secret scan and redaction

**Scan** (full history, before the first push):
- `gitleaks git` 8.30.1 over all 8 commits: **no leaks found**.
- Manual `git log -p` checks found:
  - **None:** AWS access/secret keys, private keys or tokens, committed `.tfstate`/`.tfvars`/plans/`.terraform/`, or the admin IP.
  - **Personal or account details:** the AWS account ID (6 places) and the budget alert email (1 place).

**Redaction:**
- Rewrote all 8 commits with `git filter-branch`: account ID → `<ACCOUNT_ID>`, alert email → `<ALERT_EMAIL>`. Neither appeared in any commit message.
- Removed the old refs, expired the reflog and ran `gc --prune=now`. A pre-rewrite backup bundle was kept outside the repo.

**Backend partial config** (keeps the account-ID-bearing bucket name out of git):
- `terraform/envs/dev/backend.tf` and `terraform/bootstrap/versions.tf` no longer set `bucket`.
- Each stack reads it from a git-ignored `backend.hcl`. `backend.hcl.example` is committed and `.gitignore` has `backend.hcl` added.
- Usage: `cp backend.hcl.example backend.hcl` (fill in the account ID), then `terraform init -backend-config=backend.hcl`.
- Verified: both stacks re-initialized against their existing state with no migration. The `bootstrap` plan and the `envs/dev` VPC plan both return no changes.

**Still public by design:** the commit author email, the AWS resource IDs in this log (not reachable from outside the account), and the `Jeff-admin` IAM user name.

## 2026-11-26 — `orders-svc`: FastAPI service + local Docker Compose stack

**What:** The first microservice, `services/orders-svc`: Python **3.12**, FastAPI, SQLAlchemy **2.0 async** (asyncpg) on Postgres, and a Redis read cache. All config comes from env vars.

**Endpoints:**

| Endpoint | Behaviour |
|---|---|
| `POST /orders` | Pydantic validation: `customer_id`; 1–50 items with `sku`, `quantity` 1–1000 and `unit_price` > 0 (2 dp); ISO currency; unknown fields such as `status` are rejected. Server computes `total`, stores `status=PENDING`, returns **201** |
| `GET /orders/{id}` | Cache-aside Redis read, key `orders:v1:<id>`, **60 s TTL**, `X-Cache: HIT/MISS`. **404** if unknown, **422** if not a UUID. **Falls back to Postgres if Redis is down** |
| `GET /healthz` | Liveness: process only, so an outage in a dependency never triggers a restart |
| `GET /readyz` | `SELECT 1` + Redis `PING`, each with a timeout. **503** with per-check detail |

**Config:**
- Required: `DATABASE_URL`, `REDIS_URL`. The service fails at startup if either is missing.
- Optional: `CACHE_TTL_SECONDS` (60), `READINESS_TIMEOUT_SECONDS` (2), `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` (5/5), `LOG_LEVEL`.
- Runs as an app factory with `uvicorn --factory app.main:create_app`.

**Tests:** 21 pytest tests (SQLite/aiosqlite + fakeredis, so no services needed), run in the Dockerfile `test` stage on **Python 3.12.16**: **21 passed**, with warnings treated as errors. They cover:
- create + computed total, plus 9 invalid-payload cases
- cache MISS → HIT with TTL ≤ 60, 404, 422
- Redis-down fallback, `/healthz`
- `/readyz` ok / Redis down / DB down
- env config and fail-fast

**Dependencies:** pinned with `uv pip compile --python-version 3.12` in `requirements.txt` (runtime) and `requirements-dev.txt` (tests only). Starlette 1.10 deprecates `httpx` for `TestClient`, so the tests use **`httpx2`**.

**Image** (`services/orders-svc/Dockerfile`), multi-stage `builder → test → venv → runtime`:
- Base `python:3.12-slim`, with a virtualenv holding only runtime dependencies. No pytest, fakeredis, aiosqlite or httpx2, and **no pip** (uninstalled in the `venv` stage).
- Runs as non-root **UID/GID 10001**.
- `HEALTHCHECK` calls `/healthz` via the stdlib (slim has no curl).
- **Image size: 208 MB** (base 119 MB + venv 91 MB; it was 219 MB before pip was removed).

**`docker-compose.yml`** (repo root) runs `orders-svc` + `postgres:16` + `redis:7`:
- Credentials come from git-ignored **`.env`** (random 48-hex passwords, mode 600). **`.env.example`** is committed.
- Postgres and Redis publish **no host ports**. The app binds to `127.0.0.1:8000` only.
- The app starts only after Postgres (`pg_isready`) and Redis (`redis-cli ping`) are healthy.
- The app container is `read_only` with a tmpfs `/tmp`, `cap_drop: ALL` and `no-new-privileges`.
- Redis uses `requirepass`, with `REDISCLI_AUTH` so the health check can authenticate.

**Verified with `docker compose up` + curl** (real Postgres/Redis):

| # | Request | Result |
|---|---|---|
| 1 | `GET /healthz` | 200 `{"status":"ok"}` |
| 2 | `GET /readyz` | 200, database ok, redis ok |
| 3 | `POST /orders` (2 items) | **201**, `total "30.00"`, `status PENDING` |
| 4 | `POST /orders` with empty items | 422 `too_short` |
| 5 | `POST /orders` with negative price + `status` | 422 `greater_than` + `extra_forbidden` |
| 6 | `GET /orders/{id}` | 200, **X-Cache: MISS** |
| 7 | `GET /orders/{id}` again | 200, **X-Cache: HIT** |
| 8 | Redis `TTL orders:v1:<id>` | **60 s** |
| 9 | Postgres row | `PENDING`, total 30.00 |
| 10 | Unknown ID | 404 |
| 11 | Non-UUID ID | 422 |
| 12 | Redis stopped | `/readyz` **503** (redis error), `/healthz` 200, `GET` falls back to Postgres: 200 MISS |
| 13 | Redis back | `/readyz` 200 |
| 14 | Postgres stopped | `/readyz` **503** (database error), `/healthz` 200 |
| 15 | Postgres back | `/readyz` 200, the pool reconnected |

The app container had **0 restarts** throughout. It runs as `uid=10001(app)`, and writing to `/app` fails with `Read-only file system`.

**Fix found during testing:** the Redis client timeouts (2 s) matched the readiness budget (2 s). They're now `min(1 s, readiness/2)`, so during a Redis outage `/readyz` answers in about 1.0 s and cache-miss reads in about 2.0 s.

**Known, harmless log noise:** when the Redis *hostname* stops resolving (its container is stopped), asyncio may log `Future exception was never retrieved … gaierror`. A timed-out connect inside redis-py leaves its `getaddrinfo` lookup running. Responses are unaffected, so this is documented rather than suppressed.

**Tooling installed** (each checksum-verified, in `~/.docker/cli-plugins` or `~/.local/bin`):

| Tool | Version | Note |
|---|---|---|
| Docker Compose plugin | v5.8.0 | |
| gitleaks | 8.30.1 | |
| gh | 2.106.0 | |
| buildx | v0.39.1 | Installed after the first builds, which used the legacy builder (`DOCKER_BUILDKIT=0`). `docker compose build` then built the same 208 MB image with BuildKit, and the stack passed the smoke test again |

**Secrets:**
- `.env` is git-ignored. `gitleaks dir` findings are only in ignored files: `.env` and examples in third-party Terraform modules.
- The staged changes were checked with `gitleaks git --staged --pre-commit` before committing.

**Next:**
- Alembic migrations (the schema currently uses `create_all`).
- An outbox/event to `payments-svc` when an order is created.
- Kubernetes manifests (probes map to `/healthz` and `/readyz`).

## 2026-11-26 — Event-driven order flow: LocalStack (SQS + EventBridge), `payments-svc`, order status consumer

**What:** Orders now get paid asynchronously. `orders-svc` publishes `OrderCreated`; the new `payments-svc` simulates the charge and publishes the result; `orders-svc` consumes the result and moves the order `PENDING → PAID | FAILED`.

```
orders-svc --OrderCreated--> orders-bus --[order-created]--> payments-q --> payments-svc
payments-svc --PaymentSucceeded|PaymentFailed--> orders-bus --[payment-result]--> notify-q
                                                                              \-> orders-status-q --> orders-svc
```

**LocalStack** (`localstack/localstack:4.14.0`, `SERVICES=sqs,events`):
- **Version pin:** `latest` (2026.11.0) exits with `License activation failed ... set LOCALSTACK_AUTH_TOKEN`. 4.14.0 is the last release that runs without an account, so it's pinned. To use a newer image, put a token in `.env` (see `.env.example`) and change the tag.
- **Init hook** `localstack/init/ready.d/01-orders-messaging.sh` (safe to re-run):

  | Resource | Details |
  |---|---|
  | Bus | `orders-bus` |
  | Queues | `payments-q`, `notify-q`, `orders-status-q`, each with `<name>-dlq` (redrive `maxReceiveCount 3`, DLQ retention 14 days) |
  | Queue policies | Allow `events.amazonaws.com` to `sqs:SendMessage`, only from the matching rule ARN (as in real AWS) |
  | Rule `order-created` | `{source: orders-svc, detail-type: OrderCreated}` → `payments-q` |
  | Rule `payment-result` | `{source: payments-svc, detail-type: PaymentSucceeded \| PaymentFailed}` → `notify-q` + `orders-status-q` |

- **Health check** passes only once `/_localstack/init/ready` reports the script `SUCCESSFUL`, and both apps wait for it.
- `LOCALSTACK_HOST=localstack:4566` + `SQS_ENDPOINT_STRATEGY=path` make queue URLs `http://localstack:4566/queue/us-east-1/000000000000/<name>`, which resolve from the app containers.

**`orders-svc` changes:**
- `POST /orders` publishes `OrderCreated` (`{order_id, customer_id, total, currency}`) **after the commit**, using boto3 in `asyncio.to_thread`. The endpoint comes from `AWS_ENDPOINT_URL`. If publishing fails, the error is logged and the order is still saved (201).
- A background consumer (started and stopped in the lifespan) long-polls `orders-status-q`. For each message:
  1. Run a conditional `UPDATE ... WHERE id=:id AND status='PENDING'`. Duplicates and late conflicting events become no-ops.
  2. Delete the Redis key `orders:v1:<id>`.
  3. Delete the message.

  Unknown orders and malformed messages are left on the queue, so they reach the DLQ.
- New statuses `PAID` and `FAILED` (non-native enum, so no schema migration is needed). New env vars: `AWS_ENDPOINT_URL`, `AWS_REGION`, `EVENT_BUS_NAME`, `ORDERS_STATUS_QUEUE_NAME`, `CONSUMER_ENABLED`, `POLL_WAIT_SECONDS`, `VISIBILITY_TIMEOUT_SECONDS`.

**New `services/payments-svc`** (FastAPI, Python 3.12, same Dockerfile pattern):
- Long-polls `payments-q` and simulates a payment (`PAYMENT_SUCCESS_RATE`, default **0.9**; `PAYMENT_PROCESSING_DELAY_SECONDS`, set to 2 in compose). Publishes `PaymentSucceeded` or `PaymentFailed` with `{order_id, payment_id, amount, currency, reason}`.
- **Idempotent by `order_id`:** the `payments` table's primary key is `order_id`. Order of operations: store the result → publish → set `event_published` → **only then delete the message**. Redelivery reuses the stored row, so there's no second charge, and it re-publishes only if the event wasn't sent yet. A concurrent duplicate hits the primary key and reuses the winning row.
- Has its own **`payments` database** on the same Postgres server. A one-shot `db-init` compose service creates it if missing; unlike `docker-entrypoint-initdb.d`, that also works on the existing volume.
- Endpoints: `/healthz`, `/readyz` (DB + `GetQueueAttributes` + `DescribeEventBus`), `GET /payments/{order_id}`.

**Tests** (in the Docker `test` stage, Python 3.12.16, warnings as errors):

| Service | Result | Coverage |
|---|---|---|
| `orders-svc` | **31 passed** (21 existing + 10 new) | Publishes `OrderCreated`; order saved even if publishing fails; PAID/FAILED + cache invalidation; duplicate result is idempotent; a terminal status isn't overwritten; unknown order is retried; poison messages are kept for the DLQ; a cache-invalidation failure still acknowledges the message |
| `payments-svc` | **17 passed** | Success/failure; configurable rate; duplicate delivery charges once and publishes once; publish failure keeps the message and the retry reuses the same `payment_id`; poison messages; readiness (DB down, bus missing); config validation |

Both use moto with real rule → SQS delivery. Two problems surfaced along the way:
- moto's EventBridge needs `moto[events,sqs]`, because of `jsonpath-ng`.
- `AsyncEngine` can't be monkeypatched, so the tests swap in a stub engine.

**Images:**

| Image | Size | Notes |
|---|---|---|
| `orders-svc` | **235 MB** | +27 MB for boto3/botocore |
| `payments-svc` | **228 MB** | Runtime deps only, no pip, UID 10001, HEALTHCHECK |

**Verified on the running stack** (`docker compose up`, 6 services):
- **`PENDING → FAILED` (first order, a simulated decline):** `PENDING` with X-Cache `MISS` then `HIT` for about 2 s, then `FAILED` with X-Cache `MISS` (the cache was invalidated). Payment `reason: card_declined (simulated)`.
- **`PENDING → PAID`** (order `09430c31…`):

  | Time | Service | Event |
  |---|---|---|
  | 17:50:52.534 | orders-svc | order created |
  | .541 | orders-svc | `OrderCreated` published |
  | 17:50:54.555 | payments-svc | payment SUCCEEDED (after the 2 s delay) |
  | .568 | payments-svc | `PaymentSucceeded` published |
  | .579 | orders-svc | `PENDING -> PAID` |

  `GET /orders/{id}` went `PENDING` (MISS, then HIT×3) → **`PAID`** (MISS) at about 2.3 s.
- **Success rate:** a batch of 20 orders settled in 40 s with **19 PAID / 1 FAILED**. A 10k-draw RNG check gave 90.2%. The payments DB has 23 rows, all `event_published = true`.
- **Fan-out:** `notify-q` received all 3 results. No consumer yet; it's ready for `notify-svc`. **Done in the `notify-svc` entry below.**
- **Queues:** all other queues empty, with **0 messages in every DLQ**.
- **Live idempotency:** replayed `OrderCreated` twice into `payments-q` for the PAID order. Logged "already processed (SUCCEEDED); duplicate delivery, nothing to do" both times, with the same `payment_id`, 1 payment row, both replays deleted, and the order still `PAID`.
- **Errors:** 0 ERROR lines from the running app containers. Errors seen earlier (503, connection refused, `QueueDoesNotExist`) all came from a LocalStack restart during setup. The consumers retried with backoff and never crashed.

**Notes / next:**
- **Transactional outbox:** publishing happens after the commit but isn't atomic with it. The 2 orders created before this change are still `PENDING` because they were never published. **Done in the next entry: both are now `PAID`.**
- `notify-svc` should consume `notify-q`. **Done: see the `notify-svc` entry below.**
- Re-resolve the queue URL on `QueueDoesNotExist`. LocalStack keeps no state, so a restart re-creates the queues; with stable path URLs, the consumers recover through their retries.
- Kubernetes: run the consumers with SQS-based KEDA scaling, and map IAM via Pod Identity.

## 2026-11-26 — Transactional outbox in `orders-svc` (Alembic, relay, backfill)

**What:** `OrderCreated` is no longer sent to EventBridge on the request path. The order and its event are written atomically, and a relay publishes the event.

**Schema, now owned by Alembic** (`services/orders-svc/migrations/`):

| Revision | Change |
|---|---|
| `0001` | Baseline `orders`. A no-op on the existing database, which adopted the table `create_all` had made |
| `0002` | `outbox_events(id uuid PK, aggregate_id uuid, event_type varchar(64), payload jsonb, created_at timestamptz default now(), published_at timestamptz NULL)` + index on `aggregate_id` + **partial index** `ix_outbox_events_unpublished (created_at) WHERE published_at IS NULL` |
| `0003` | **Backfill:** an `OrderCreated` row for every `PENDING` order without one. Re-publishing an order that's mid-payment is safe, because both consumers are idempotent |

- `env.py` is async (asyncpg), reads `DATABASE_URL` from the environment and takes a **Postgres advisory lock**, so concurrent `alembic upgrade` runs are serialized.
- **Compose:** a new **`orders-migrate`** one-shot (same image, `alembic upgrade head`) runs before `orders-svc`, which waits for `service_completed_successfully`. The Kubernetes equivalent is a Job or initContainer.
- The app no longer runs `create_all`. `DB_AUTO_CREATE_SCHEMA` exists for the SQLite-based tests only.
- On re-runs at head, the migrator applies nothing and exits 0.

**Write path:** `POST /orders` assigns the order ID up front and adds the `Order` + `OutboxEvent(OrderCreated, payload {order_id, customer_id, total, currency})` → **one `COMMIT`**. EventBridge is never called.

**Relay** (`app/outbox.py`, a background task):
- **Each tick (1 s):**
  1. `SELECT … WHERE published_at IS NULL ORDER BY created_at LIMIT 10 FOR UPDATE SKIP LOCKED`.
  2. One `PutEvents` call with up to 10 entries.
  3. Set `published_at` for the entries EventBridge **accepted**; rejected entries wait for the next tick.
  4. `COMMIT`.
- **Draining:** a full batch triggers the next poll immediately.
- **On failure:** the transaction rolls back, the rows stay unpublished, and the relay logs a WARNING and backs off 1 → 2 → 4 → … up to 10 s.
- **Delivery is at-least-once.** A crash between `PutEvents` and `COMMIT`, or a client retry of a hung call, re-sends events; `payments-svc` (idempotent by `order_id`) and the conditional status update absorb them.
- **EventBridge client timeout:** the client now has its own **5 s read timeout**. It used to share SQS's 15 s long-poll timeout, which kept the relay's transaction and row locks open while EventBridge hung.

**Tests: 37 passed** (Python 3.12.16). The 8 new ones in `tests/test_outbox.py`:

| Test | Checks |
|---|---|
| POST writes order + outbox row, no EventBridge call | |
| Relay publishes + marks the row | Second poll sends nothing |
| 12 orders → batches of 10, then 2, then 0 | Each order published exactly once |
| **Publish failure keeps the row unpublished and retries** | EventBridge raises twice: still 201, row unpublished; once it's back, published exactly once |
| Partially rejected batch | Only accepted rows are marked |
| **Crash before commit leaves no order and no event** | `AsyncSession.commit` raises, giving 0 orders and 0 outbox rows; the relay sends nothing |
| Failure building the event rolls back the order | No order without its event |
| End-to-end | Relay → `PaymentSucceeded` → consumer → `PAID` |

**Verified on the running stack:**

1. **Migration + backfill:**
   - `orders-migrate`: `0001 → 0002 → 0003`, printing `backfilled 2 OrderCreated outbox row(s) for PENDING orders`; `alembic_version = 0003`.
   - **The 2 old `PENDING` orders** (`f93e1aec…` cust-123 $30.00, `20b6444c…` cust-buildkit $6.00):
     - Backfilled at 18:49:50.
     - Published in one batch at 18:49:52.828 (the relay's first poll).
     - Payments `SUCCEEDED`, then **`PENDING → PAID`** at 18:49:54.9 and 18:49:56.9.
2. **`docker compose stop localstack`** (as requested):
   - 3 orders POSTed during the outage: **201 in 9–19 ms**, with 3 outbox rows unpublished. The relay logged `EndpointConnectionError … rows stay unpublished` with backoff.
   - `/readyz` was 200 for orders-svc (it doesn't need EventBridge to take orders) and 503 for payments-svc.
   - On restart, the relay published all 3 at 18:51:17, **but they never arrived.**
   - **Root cause:**
     - LocalStack keeps no state, so `stop` deletes the bus, rules and queues. Its init hook took until 18:51:19 to re-create `orders-bus` and until 18:52:09 to re-create the rules.
     - **LocalStack 4.14.0 accepts `PutEvents` to a bus that doesn't exist**: it returns an `EventId` with `FailedEntryCount: 0` and drops the event. Real EventBridge rejects the entry instead.
     - So this was really "AWS resources deleted", not an outage.
   - **Recovery with no code change:** an outbox **replay** (`UPDATE outbox_events SET published_at = NULL WHERE aggregate_id IN (…)`). Republished in one batch at 18:54:52, giving 2 `PAID` and 1 `FAILED` (a simulated decline).
3. **`docker compose pause localstack`** (an outage that keeps state, like a real EventBridge outage):
   - 3 orders POSTed: **201 in about 11 ms**, outbox rows unpublished for 25 s.
   - On unpause, all 3 were published at 18:55:47 and all **`PAID`**, with no manual steps.
   - **At-least-once in action:** each `OrderCreated` arrived twice (likely the hung `PutEvents` plus botocore's retry). `payments-svc` logged "already processed … duplicate delivery" ×3, so there was still one charge per order.
   - One order's status update landed 30 s late: a receive that started before the pause lost its response, so the message waited out the 30 s visibility timeout.
4. **After rebuilding with the 5 s EventBridge timeout:** a new order went to `PAID`.

**End state:**
- Orders: **28 `PAID`, 4 `FAILED`, 0 `PENDING`**. Outbox: **0 unpublished**.
- Payments: 28 `SUCCEEDED` + 4 `FAILED`, all `event_published`.
- **All 3 DLQs empty.**
- The only ERROR lines are `payments-svc` consumer poll failures during the two deliberate LocalStack outages; it recovered each time.

**Notes / next:**
- **LocalStack restart risk:** stopping it loses all AWS resources. To simulate an outage, use `docker compose pause`. After a LocalStack restart, replay any outbox rows published during the init window (between the restart and `/_localstack/init/ready` reporting completed).
- **Outbox housekeeping:** purge or partition old published rows. The partial index keeps the relay's scan cheap regardless.
- **Relay metrics:** unpublished count and oldest-unpublished age are good alerting signals.

## 2026-11-27 — `notify-svc`: idempotent order notifications from `notify-q`

**What:** a new service, `services/notify-svc`, consumes `notify-q` (`PaymentSucceeded` / `PaymentFailed`, fanned out by the `payment-result` rule) and sends **one notification per event**:

| Event | Notification (log line) |
|---|---|
| `PaymentSucceeded` | `Order {id} confirmed` (INFO) |
| `PaymentFailed` | `Order {id} payment failed` (WARNING, with `reason`) |

It's built with FastAPI on Python 3.12 using the same multi-stage Dockerfile pattern (runtime image **195 MB**, UID 10001, no pip, `HEALTHCHECK`), with `/healthz` (process only) and `/readyz` (Redis `PING` + `GetQueueAttributes` on `notify-q`, 503 with per-check detail).

**How:**
- **Idempotent by EventBridge event `id`** (Redis, in compose DB 1, separate from the orders cache in DB 0):
  1. `SET notify:v1:event:<id> processing NX EX <visibility timeout>`. If the key already says `done`, it's a duplicate: skip and delete. If it says `processing`, another replica has it: leave the message.
  2. Send the notification. On failure, `DEL` the claim and keep the message.
  3. `SET … done EX 86400` (24 h).
  4. `DeleteMessage`, **only after handling**.
- **Failure handling:**
  - Redis down: nothing is sent and the message stays on the queue.
  - Delete fails: the redelivery is deduped.
  - Malformed messages are left for `notify-q-dlq`.
- **Structured JSON logs:** one object per line on stdout. Fields passed with `extra=` (`order_id`, `event_id`, `detail_type`, `reason`, `message_id`, `receive_count`, `event`) become top-level keys. uvicorn runs with `--log-config app/log_config.json`, so its own startup and access lines are JSON as well. The first build printed 2 plain-text uvicorn lines before the lifespan ran; that's fixed.
- **Compose:** `notify-svc` on `127.0.0.1:8002`, with the same hardening as the other services (read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`). `.env.example` gains `NOTIFY_DEDUPE_TTL_SECONDS`.

**Tests: 21 passed** (moto SQS + fakeredis, in the Dockerfile `test` stage):
- Both event types send one notification with the right text, level and `order_id`/`event_id` fields, and the message is deleted.
- The key is `done` with a TTL of about 24 h.
- **The same event delivered twice gives 1 notification**, and both messages are deleted.
- **A redelivery after a failed delete is deduped.**
- Two distinct events for the same order give 2 notifications (dedupe is per event, as specified).
- If another worker holds the claim, the message stays on the queue.
- Redis down gives no notification and keeps the message, then sends once Redis is back.
- A send failure releases the claim, keeps the message, and the retry sends exactly once.
- 4 kinds of poison message are left for the DLQ.
- Probes return 200 and 503.
- The JSON formatter is tested, as is the uvicorn log config with an idempotent `setup_logging`.
- Settings fail at startup without `REDIS_URL`.

**Verified on the running stack:**
1. **Backlog:** on first start, `notify-q` held 7 undelivered results from the outbox run. All 7 were notified once each (7 sent, 7 distinct orders).
2. **5 new orders POSTed** (all 201): `98d73540`, `8554ac7c`, `61e52a20`, `536e84d6` went **PAID**, and `6327bd3b` went **FAILED**. notify-svc logged **exactly 5 `notification_sent`**, one per order, between 07:24:48 and 07:24:56: 4 × "confirmed" and 1 × "payment failed". For example:
   ```json
   {"ts": "2026-11-27T07:24:54.800Z", "level": "WARNING", "logger": "notify-svc.notifications", "message": "Order 6327bd3b-4751-4fb4-b064-fc4734c29f74 payment failed", "event": "notification_sent", "order_id": "6327bd3b-4751-4fb4-b064-fc4734c29f74", "event_id": "7a8959f2-1d38-43bd-b3ad-3f364d07e8b6", "detail_type": "PaymentFailed", "reason": "card_declined (simulated)"}
   ```
3. **Deliberate redelivery:**
   - I rebuilt the original EventBridge envelopes (same event `id`, with payment details from `payments-svc`'s `GET /payments/{order_id}`) and sent them back to `notify-q` with `awslocal sqs send-message`: **2 copies** of `98d73540`'s `PaymentSucceeded` event and **1 copy** of `6327bd3b`'s `PaymentFailed` event.
   - Result: 3 × `duplicate_skipped` ("duplicate event … already notified"), **no new notifications**, and all 3 messages deleted.
   - Per order: `98d73540` sent=1 / skipped=2, `6327bd3b` sent=1 / skipped=1, and the other three sent=1 / skipped=0.
4. **Redis:** all 5 keys `notify:v1:event:<id>` = `done`, TTL about 86 360 s. `notify-q` and `notify-q-dlq` are empty. notify-svc logged **0 ERROR lines** and **0 non-JSON lines**.

**Notes / next:**
- **At-least-once gap:** a crash after sending but before `SET done` lets the claim expire, and the next delivery sends again. A real email or SMS channel should also pass the event id as the provider's idempotency key.
- **Dedupe is per event, not per order:** this was the requirement. It holds because `payments-svc` publishes one result per order (`event_published` flag). If that publish were retried after a timeout, it would create a new event id and therefore a second notification. To rule that out, also key on `(order_id, detail-type)`.
- **Next:** a real channel (SES), and metrics for `notification_sent`, `duplicate_skipped` and DLQ depth.
- **No `jq` locally:** the README's `jq` one-liner needs it installed (`sudo apt install jq`).

## 2026-11-27 — Root README: human-readable project guide

**What:** `README.md` was only a title. It now explains the whole repo:
- **How it works:** a Mermaid diagram of the event flow and a step-by-step table.
- **Layout:** an annotated folder tree, plus a table of what each service's files do.
- **Services:** endpoints and ports for all three services.
- **Reliability:** a table of each failure, its fix, and which service handles it.
- **Infrastructure:** what each Terraform layer creates.
- **Running and testing:** local run commands and test commands.
- **Guardrails and roadmap:** security and cost guardrails, and planned work.

**How:** documentation only, with no code changes. The event-flow comment at the top of `docker-compose.yml` was rewritten as numbered steps.

**Verified:** `docker compose config -q` passes. Every fact in the README was checked against the code: ports, test counts (37 / 17 / 21), Terraform versions, subnets, NodePool settings, and the current state (VPC only, NAT off). It contains no account ID, email address or IP.

## 2026-11-27 — Helm chart for all services + local kind cluster

**What:**
- **One reusable chart, `charts/microservice`**, used by all three services. Each service has a values file: `deploy/orders.yaml`, `deploy/payments.yaml`, `deploy/notify.yaml`.
- **A local kind cluster** (`deploy/local/`) running Postgres, Redis and LocalStack, with the 3 services installed with `helm install`.
- **Tools:** kind 0.33.0 and Helm 4.3.2, checksums verified, installed in `~/.local/bin`. Kubernetes 1.37.0 (kind's default node image).

**Chart** (templates: `deployment`, `service`, `serviceaccount`, `pdb`, `configmap`, `NOTES.txt`, plus `values.schema.json`):

| Requirement | How |
|---|---|
| Probes | liveness `GET /healthz` (process only); readiness `GET /readyz` (dependencies) |
| Requests and limits | orders and payments: 50m/128Mi requests, 500m/256Mi limits. notify: 25m/96Mi, 250m/192Mi. The init container gets the same |
| Non-root | Pod: `runAsNonRoot`, UID/GID 10001, `RuntimeDefault` seccomp. Container: `allowPrivilegeEscalation: false`, read-only root filesystem (writable `/tmp` emptyDir), `drop: [ALL]`. `automountServiceAccountToken: false` |
| Topology spread | `topology.kubernetes.io/zone`, then `kubernetes.io/hostname`; `maxSkew 1`, `ScheduleAnyway`; the selector is the release's selector labels |
| PodDisruptionBudget | `maxUnavailable: 1` and `unhealthyPodEvictionPolicy: AlwaysAllow` (never blocks a drain); `minAvailable` is supported |
| Service / ServiceAccount | ClusterIP 80 → `http` (8000); one SA per service, with `annotations` available for IRSA |
| Config / secrets | `config:` → ConfigMap → `envFrom`; `secret.name` + `secret.env: {VAR: key}` → `secretKeyRef`. The chart never contains secret values |
| Migrations | `migration.command` runs as an init container (orders-svc: `alembic upgrade head`) |
| Other | `maxUnavailable: 0` rolling update; a config checksum annotation restarts pods when config changes |

**kind setup** (`deploy/local/`):
- **`kind-cluster.yaml`:** 1 control plane + 3 workers labelled `zone-a`, `zone-b`, `zone-c`.
- **`infra.yaml`:**
  - Postgres 16 StatefulSet with a 1 Gi PVC: non-root, read-only root filesystem, and an init SQL that creates the `payments` DB.
  - Redis 7: non-root, read-only root filesystem.
  - LocalStack 4.14.0: the same init script, via a ConfigMap; Ready only once the init script succeeds.
- **`kind.yaml` overlay:** `image.tag: local`, the LocalStack endpoint, and its documented dummy credentials.
- **`up.sh`** (idempotent; the re-run took 9 s): creates the cluster, loads the 3 images, builds the infra and app Secrets **from `.env`** (piped on stdin, so they never appear on a command line, on disk or in git), applies the infra, then runs `helm upgrade --install --wait` for each service.
- **`down.sh`:** deletes the cluster.
- **Compose:** I stopped the Compose stack (`docker compose stop`, containers and volume kept) to free memory. The machine has about 8 GB of RAM.

**Checks: `charts/microservice/check.sh --server kind-eks-platform` → ALL CHECKS PASSED**
1. `helm lint --strict`: 6/6 (each service, with and without the kind overlay). Linting the chart's bare defaults is *meant* to fail: the schema requires `image.repository`.
2. `helm template` + `check_manifests.py`: 3/3 services. It asserts probes, resources on every container, non-root and locked-down security contexts, a zone spread selecting the pods, ≥ 2 replicas, the PDB and Service selectors, the ConfigMap `envFrom`, and that secret vars come **only** from `secretKeyRef` (never in the ConfigMap, no `user:pass@` URLs).
3. **Negative tests: 10/10.** Rejected: missing image, both PDB fields, `secret.env` without a name, `runAsNonRoot: false`, privilege escalation, an unknown top-level key, a bad env var name, migration without a command, a probe path without `/`. Accepted: switching the PDB to `minAvailable`.
   - **This found a chart bug:** `required` doesn't reject an empty list, so `migration.enabled` without a command rendered an init container with no command. It's now an explicit `fail`.
4. Server-side dry run against kind: 5/5 objects valid for each service.

**Verified on kind:**
- **Pods:** all 6 app pods `1/1 Ready`. Each service's 2 replicas are in **different zones**: orders b+c, payments b+c, notify a+c. All 3 infra pods are Ready.
- **Releases and probes:** the 3 Helm releases are `deployed`; the PDBs show `allowedDisruptions=1`; `/readyz` through each Service returns `ready` (orders: database + redis; payments: database + queue + event_bus; notify: redis + queue).
- **Live security:** inside a pod, `uid=10001`, `touch /x` fails with *Read-only file system*, `CapEff: 0`, `NoNewPrivs: 1`.
- **Migrations:** with 2 orders-svc replicas, one ran `0001 → 0002 → 0003`, and the other waited on the advisory lock, then found nothing to do.
- **Order `8b0fdb1b`** (`POST` through `kubectl port-forward svc/orders-svc`): HTTP 201 **`PENDING`** → **`PAID`** at +3.0 s. Traced across pods:
  - 08:39:08.928 orders-svc created the order plus its outbox row;
  - 09.075 the relay published `OrderCreated`;
  - 11.213 payments-svc `SUCCEEDED` 22.50 USD (2 s simulated delay);
  - 11.242 `PaymentSucceeded` published;
  - 11.250 notify-svc: "Order 8b0fdb1b… confirmed";
  - 11.285 orders-svc `PENDING -> PAID`.
- All 3 DLQs are empty.

**Bugs found by running on Kubernetes:**
1. **payments-svc startup race:**
   - **Symptom:** on a fresh database, both replicas ran `create_all` at once. One crashed with `UniqueViolationError … pg_type_typname_nsp_index (payments)` and was restarted. Compose never showed this because it runs one replica.
   - **Fix:** `create_schema` takes `pg_advisory_xact_lock(727002)` before `create_all` (Postgres only), plus a unit test, so payments-svc now has 18 tests.
   - **Re-verified 5 times:** each time I dropped the schema and deleted both pods at once. Both containers started in the same second, 2/2 became Ready with **0 restarts**, and the logs had no `UniqueViolation`.
2. **LocalStack ran its init script twice:**
   - **Cause:** a ConfigMap *directory* mount also contains `..data/<file>`, and LocalStack picked up both.
   - **Fix:** mount the one file with `subPath`. `/_localstack/init/ready` now lists 1 script, and the log shows 1 `done`.

**Notes / next:**
- **On EKS:** drop the kind overlay. Use ECR images, Pod Identity for AWS credentials (no `AWS_*` keys), and External Secrets for `*-svc-secrets`. Swap the infra for Aurora, ElastiCache, SQS and EventBridge.
- **Argo CD:** an Application per service pointing at `charts/microservice` + `deploy/<svc>.yaml`.
- **Topology spread:** use `whenUnsatisfiable: DoNotSchedule` for zones once the cluster has at least 3 AZs of capacity.
- **The kind cluster is still running** (`deploy/local/down.sh` removes it). `docker compose start` brings the Compose stack back.

## 2026-11-27 — AWS app infrastructure in Terraform (planned, not applied) + TLS/secrets in the apps

**What:** Terraform in `terraform/envs/dev` for:
- ECR, RDS PostgreSQL 16, ElastiCache Redis 7.1, the EventBridge bus with SQS queues and DLQs, and per-service Pod Identity roles.

App changes so the services can use them:
- TLS and Secrets Manager credentials, both off by default.
- A Helm hook that bootstraps the payments database.

Scripts for rebuilding and tearing down the environment. **Nothing has been applied**; the plan is saved, not run.

**How:**
- **`enable_eks` switch** (default `false`):
  - `module.eks` and `module.karpenter` (plus the Karpenter Helm release and manifests) now use `count`.
  - The same switch controls the NAT gateway (`enable_nat = var.enable_eks`), the Pod Identity associations, and the database ingress rules from the node SG.
  - Why not `-target`: the new resources reference the cluster, so `-target` would have pulled EKS back into the plan.
  - State had no EKS resources left, so no `moved` blocks were needed.
  - With EKS off, the `alekc/kubectl` provider gets a placeholder host, because it refuses an empty one even when unused.
- **`ecr.tf`:** `orders-svc`, `payments-svc`, `notify-svc`. Immutable tags, scan on push, lifecycle keeps the last 10 images, `force_delete` (dev).
- **`data_stores.tf`:**
  - **RDS PostgreSQL 16 `db.t4g.micro`:**
    - 20 GiB gp3, single-AZ, encrypted, not public, 1-day backups.
    - `manage_master_user_password`, so the password is in Secrets Manager and never in Terraform.
    - `deletion_protection = false` and `skip_final_snapshot = true` (dev).
  - **ElastiCache Redis 7.1 `cache.t3.micro`:**
    - A 1-node replication group, transit encryption `required`, at-rest encryption.
    - An **AUTH token** from `random_password` (32 alphanumeric characters), stored in Secrets Manager `eks-platform-dev/redis-auth` as `{auth_token, host, port}`.
    - `auth_token_update_strategy = "ROTATE"`.
  - **Placement and access:**
    - Both are in the **database subnets**, which are private and whose route table has only the local route.
    - Their SGs allow 5432 / 6379 **only from the EKS node SG** (every pod uses it, including on Karpenter nodes), and have no egress rules.
- **`messaging.tf`:**
  - `orders-bus`; `payments-q`, `notify-q`, `orders-status-q`, each with a `-dlq` (`maxReceiveCount 3`, 14-day DLQ retention). SSE-SQS on all 6 queues.
  - Rules `order-created` and `payment-result` with the same patterns as the LocalStack script.
  - Queue policies allow `sqs:SendMessage` only from the one rule that targets that queue (`aws:SourceArn`), and deny non-TLS access.
  - Each DLQ accepts dead letters only from its source queue.
- **`pod_identity.tf`:** one role per service. The trust is `pods.eks.amazonaws.com`, limited to this account and the dev cluster ARN.

  | Role | Permissions |
  |---|---|
  | orders-svc | `events:PutEvents` on the bus; consume `orders-status-q`; `GetSecretValue` on the RDS secret and the Redis secret |
  | payments-svc | consume `payments-q`; `PutEvents` + `DescribeEventBus` (its `/readyz` uses it); `GetSecretValue` on the RDS secret |
  | notify-svc | consume `notify-q`; `GetSecretValue` on the Redis secret (its dedupe store is Redis) |

  - "Consume" means `GetQueueUrl`, `GetQueueAttributes`, `ReceiveMessage`, `DeleteMessage`, `ChangeMessageVisibility`.
  - With `enable_eks = true`, associations bind each role to `apps/<svc>-svc`, and `apps/payments-svc-db-bootstrap` to the payments role.
- **App TLS + secrets** (`app/connections.py` in each service; all off by default, so Compose and kind are unchanged):
  - **Postgres:** `DB_SSL_MODE` = `disable` / `require` (asyncpg `ssl="require"`) / `verify-full` (`DB_SSL_ROOT_CERT`). `DATABASE_SECRET_ARN` fills the credentials into `DATABASE_URL` from the RDS secret. orders-svc's Alembic `env.py` uses the same settings.
  - **Redis:** `REDIS_TLS=true` switches to `rediss://`; `REDIS_AUTH_SECRET_ARN` makes the secret's `auth_token` the Redis password. Secrets are read once at startup with boto3.
- **Database bootstrap hook** (`dbBootstrap` in the chart; enabled for payments):
  - A **pre-install/pre-upgrade** Job that runs `python -m app.bootstrap_db`.
  - It runs under its own hook ServiceAccount `payments-svc-db-bootstrap`, created first (weight -10).
  - Config is inline env, because the release's ConfigMap doesn't exist yet during pre-install. Same securityContext and resources as the app.
  - The script creates the role named in `DATABASE_URL` or re-syncs its password, then `GRANT <role> TO CURRENT_USER` (RDS's master user isn't a superuser), then `CREATE DATABASE … OWNER` and `REVOKE ALL … FROM PUBLIC`, only if missing.
  - Postgres quotes everything via `format('%I'/'%L')`, and the password is never logged.
  - **kind:** payments-svc now uses its own `payments_app` role. `up.sh` builds `database-url` and `admin-database-url`, and the Postgres init SQL that created `payments` was removed, since the hook does it now.
- **`scripts/up.sh`:** writes `enable_eks = true` to a git-ignored `eks.auto.tfvars` (so later plain plans keep the cluster), then:
  1. `apply -target=module.vpc -target=module.eks` (NAT + cluster + nodes);
  2. a full `apply` (Karpenter, data stores, the rest);
  3. `update-kubeconfig` and `kubectl get nodes`.
  - It takes **two applies** because the kubectl provider (used by Karpenter's manifests) can't be configured until the cluster endpoint is known.
- **`scripts/down.sh`:**
  - Collects every top-level resource and module in state **except `module.vpc` and data sources**, and runs `terraform destroy -target=…` on them. The state bucket is in its own stack and is never touched.
  - Then removes `eks.auto.tfvars` and runs `apply -target=module.vpc` to turn NAT off.

**Verified:**
- **Tests:** orders-svc **54 passed** (+17: TLS modes, URL/credential handling, rediss client, startup wiring); payments-svc **30 passed** (+12: bootstrap logic incl. idempotency and quoting, TLS, secrets); notify-svc **27 passed** (+6).
  - The first payments run had 1 failing test, a bug in the test: patching `asyncio.sleep` with a lambda that calls `asyncio.sleep` recursed. Fixed.
- **Bootstrap against real Postgres** (the Compose Postgres container, started briefly, then stopped again):
  - Run 1 created the role and database. Run 2 only re-synced the password, i.e. idempotent.
  - The new role logs in and owns its database, and `PUBLIC` has no privileges (`{role=CTc/role}`).
  - `DB_SSL_MODE=require` against this non-TLS server was refused with "rejected SSL upgrade", so the toggle really reaches asyncpg.
  - The test database and role were dropped afterwards.
- **Chart:** `charts/microservice/check.sh`: ALL CHECKS PASSED.
  - Lint 6/6 and render assertions 3/3, now including the hook: types, weights, its ServiceAccount, inline config, secrets only via `secretKeyRef`.
  - Negative tests 12/12, including the 2 new `dbBootstrap` ones.
- **Terraform:** `fmt` clean and `validate` OK.
  - **`plan` (enable_eks = false): 38 to add, 0 to change, 0 to destroy.** `module.vpc` shows no changes. There are no `module.eks`/`module.karpenter`/Helm/kubectl resources, no Pod Identity associations, and no SG ingress rules in the plan.
  - **Rebuild step 1 plan** (`-var enable_eks=true -target=module.vpc -target=module.eks`): 40 to add (EKS + NAT gateway, EIP, NAT route), exit 0.
- **Free plan check:**
  - EC2 API `free-tier-eligible` lists m7i-flex.large and c7i-flex.large, among others.
  - [AWS's free database page](https://aws.amazon.com/free/database/) lists RDS db.t3.micro / db.t4g.micro for PostgreSQL.
  - For ElastiCache, AWS publishes no Free plan node list; cache.t3.micro is the type it has documented as free-tier ([ElastiCache pricing](https://www.aws.amazon.com/elasticache/pricing/)). It's the one class that could still be rejected at apply time.
  - Account: Free plan ACTIVE, **$130.74 credits, expires 2026-12-13**.

**Cost** (us-east-1 on-demand prices from the AWS Pricing API, 730 h/month):

| Resource | $/hour | $/day |
|---|---|---|
| RDS db.t4g.micro | 0.0160 | 0.384 |
| RDS 20 GiB gp3 ($0.115/GB-mo) | 0.0032 | 0.076 |
| Secrets Manager: RDS + Redis secrets ($0.40/mo each) | 0.0011 | 0.026 |
| ElastiCache cache.t3.micro | 0.0170 | 0.408 |
| ECR, EventBridge, SQS, IAM, SGs (idle) | ~0 | ~0 |
| **Subtotal: what this plan creates (enable_eks = false)** | **0.0372** | **0.894** (~$27/mo) |
| EKS control plane | 0.1000 | 2.400 |
| 2 × m7i-flex.large system nodes ($0.09576 each) | 0.1915 | 4.596 |
| Node root volumes, 2 × 20 GiB gp3 (assumed AMI default; $0.08/GB-mo) | 0.0044 | 0.105 |
| NAT gateway | 0.0450 | 1.080 |
| NAT public IPv4 | 0.0050 | 0.120 |
| KMS key for EKS secrets ($1/mo) | 0.0014 | 0.033 |
| **Subtotal: EKS side (enable_eks = true)** | **0.3473** | **8.335** |
| **Full stack** | **0.3845** | **9.23** (~$281/mo) |

- **Usage-based on top:**
  - NAT data $0.045/GB; control-plane logs $0.50/GB ingested.
  - SQS $0.40/M requests after 1M/month: 6 long-polling pods are about 52k requests/day, about $0.02/day.
  - EventBridge $1/M events; ECR $0.10/GB-month.
  - Each extra Karpenter node: m7i-flex.large $0.0958/h, c7i-flex.large $0.0848/h.
- **Budget:** the full stack uses up the $130.74 credits in about **14 days**, before the Free plan ends on 2026-12-13. The $20 `monthly-cost-guard` budget includes credits, so it won't alert while credits cover the spend.

**Notes / next:**
- **Apply:** `terraform apply` of the saved plan (38 resources, about $0.89/day) once approved; for EKS, `scripts/up.sh`.
- **Deploy to EKS:** push images to ECR and add EKS values. ECR image URLs and the secret ARNs contain the account ID, so they need an untracked values file or `--set`. Values to set: `DB_SSL_MODE=require`, `DATABASE_SECRET_ARN`, `REDIS_TLS=true`, `REDIS_AUTH_SECRET_ARN`, and for payments `dbBootstrap.env BOOTSTRAP_ADMIN_SECRET_ARN`.
- **Database users:** orders-svc and payments-svc's bootstrap use the RDS master user. Per-service database users for orders are next.
- **Token in state:** the Redis AUTH token is in Terraform state, which is in the encrypted, versioned, private state bucket. Rotate it with `terraform apply -replace=random_password.redis_auth`; `ROTATE` keeps the old token valid in the meantime.

## 2026-11-28 — CI/CD with GitHub Actions (OIDC, no AWS keys)

**What:** three workflows plus Dependabot, and the GitHub OIDC provider and two roles in `terraform/bootstrap`.
- `ci.yml` runs on every push and PR: tests, image scans, chart checks, Terraform static checks, gitleaks, shellcheck and actionlint.
- `release.yml` pushes images to ECR from `main`.
- `terraform-plan.yml` runs a read-only plan from `main` and on a weekly schedule.

**How:**
- **`ci.yml`** has no AWS access and a read-only token:
  - `test`: matrix over the 3 services, `docker build --target test`, with the same suites as locally and a buildx GHA cache per service.
  - `image-scan`: builds `runtime`, scans it with Trivy (`--ignore-unfixed`, HIGH/CRITICAL) and uploads SARIF to code scanning (skipped on fork PRs). A second Trivy pass with `--exit-code 1` is the gate.
  - `chart`: `charts/microservice/check.sh` with a pinned Helm 4.3.2 and PyYAML in a venv.
  - `terraform-static`: `fmt -check`, `init -backend=false`, `validate` for `envs/dev` and `bootstrap`.
  - `gitleaks`: full history (`fetch-depth: 0`). `lint`: shellcheck and actionlint.
- **`release.yml`**:
  - Assumes `gha-ecr-push`, re-runs the test stage, then pushes `sha-<12 chars>`.
  - It skips with a notice when the secrets aren't set, when the ECR repo doesn't exist (stack down), or when the tag is already there (tags are IMMUTABLE).
- **`terraform-plan.yml`**:
  - Assumes `gha-terraform-plan`, writes `backend.hcl` from a secret, runs `plan -lock=false -detailed-exitcode`.
  - Plan output goes to a file that is never printed. Only `.github/scripts/plan_summary.py` output (action + address) reaches the log and the job summary. On error, only the `Error` blocks are printed.
- **`terraform/bootstrap/github_oidc.tf`**:
  - The OIDC provider has no thumbprint (AWS validates GitHub's certificate itself).
  - The trust is `aud = sts.amazonaws.com` and an exact `sub = repo:<repo>:ref:refs/heads/main`.
  - `gha-ecr-push`: `GetAuthorizationToken` plus push/describe actions on the 3 repository ARNs only.
  - `gha-terraform-plan`: `ReadOnlyAccess`, `GetSecretValue` on `eks-platform-dev/redis-auth-*` (the refresh of `aws_secretsmanager_secret_version` needs it), and an explicit Deny on writes to the state bucket.
- **Masking:** the account ID, admin CIDRs and state bucket are repo secrets referenced in each AWS job's `env`, so the runner masks them in every log line. `configure-aws-credentials` also has `mask-aws-account-id: true`.
- **Supply chain:**
  - Actions are pinned to commit SHAs (checkout v7.0.1, buildx v4.4.1, build-push v7.4.0, configure-aws-credentials v6.3.1, ecr-login v2.2.0, setup-terraform v4.0.1, codeql upload-sarif v4.39.5).
  - Trivy 0.76.2, Helm 4.3.2, gitleaks 8.30.1 and actionlint 1.7.12 are release binaries with SHA-256 checks. There's no Trivy wrapper action.
  - Dependabot: weekly grouped updates for actions, pip, docker and terraform.

**Verified:**
- `actionlint` 1.7.12 clean, `shellcheck` 0.11.0 clean, `terraform fmt`/`validate` clean.
- `gitleaks git --redact` over the full history: no leaks.
- **Bootstrap plan:** 6 to add (OIDC provider, 2 roles, 2 inline policies, 1 attachment), 0 to change, 0 to destroy. No existing GitHub OIDC provider in the account.
- **Plan summary script** on a fresh `envs/dev` plan: `38 to create`, 38 rows, 0 matches for 12-digit numbers or IPv4 addresses.
- **Trivy 0.76.2 locally** (the same flags as CI, on freshly built `runtime` images): **the gate fails for all 3 images** because of one finding.
  - **libzstd1 `1.5.7+dfsg-1`**, CVE-2026-124851 (HIGH), fixed in `1.5.7+dfsg-1+deb13u1`. It's in the Debian 13.8 base layer of `python:3.12-slim`.
  - Python dependencies: no fixable HIGH/CRITICAL findings.
  - Docker Hub's current `python:3.12-slim` (amd64 image built 2026-11-24) is the same image as the local one, so CI would fail the same way until the base image is rebuilt or the Dockerfiles pick up Debian's security updates.
- **Fix:** each Dockerfile's `runtime` stage now runs `apt-get update && apt-get upgrade -y`, then clears the package lists. The text is identical in all three, so they share one cached layer.
  - `ARG SECURITY_UPDATES_DATE` is set to today's UTC date by `ci.yml` (image-scan) and `release.yml`, so the GHA build cache can't keep serving an old, unpatched apt layer. Locally it's empty and cached as usual.
- **Re-scan after the fix** (Trivy DB from 2026-11-29 19:07 UTC, same flags): **gate passes for all 3 images, 0 fixable HIGH/CRITICAL**.
  - `libzstd1` is `1.5.7+dfsg-1+deb13u1` in every image; the upgrade also updated `login.defs` and `passwd`.
  - Smoke test: each image imports `app.main` and runs as UID 10001. Sizes: orders 242 MB, payments 232 MB, notify 199 MB.
  - `actionlint` clean after the workflow changes.

**Notes / next:**
- **Cost of the apt upgrade layer:** builds are a little less reproducible (package versions depend on the build day) and take about 20 s longer. In return, Debian fixes ship without waiting for Docker Hub.
- **Apply the bootstrap plan** (free IAM only), then set the 5 repo secrets with `gh secret set` (see README "CI/CD"). Until then the two AWS workflows skip with a notice. *(Done, then torn down with the account: see 2026-12-10.)*
- **First real ECR push** happens in the AWS deploy session, when `envs/dev` is applied and the repos exist.
- **`ReadOnlyAccess` is broad** (it can read any S3 object in the account, for example). It's fine for a single-purpose dev account; a narrower custom policy is possible later.

## 2026-12-10 — Bootstrap applied, then the old AWS account torn down

**What:** the CI/CD bootstrap (GitHub OIDC provider and the two roles) was applied and the 5 repo secrets were set. The AWS credits were about to expire, so everything this project created in that account was then destroyed. The project continues in a new AWS account.

**How:**
- **Bootstrap apply:** `terraform apply` of the reviewed plan in `terraform/bootstrap` (6 added). The 5 secrets were piped straight into `gh secret set`, so no value was printed.
- **Teardown (2026-12-09):**
  - `terraform destroy` in `envs/dev` (29 resources: VPC, subnets, endpoints, KMS key and the rest of the dev stack).
  - `terraform destroy` of the OIDC provider and roles in `bootstrap` (6 resources).
  - The versioned state bucket was emptied (all object versions and delete markers) and deleted.
  - An unrelated, empty console-created VPC was deleted too.

**Verified:**
- `gh secret list` showed all 5 secrets before the teardown.
- An AWS CLI inventory over all 17 enabled regions (EC2, EBS, EIPs, NAT gateways, load balancers, EKS, RDS, ElastiCache, ECR, S3, Secrets Manager, CloudWatch Logs and more) came back empty for billable resources.
- What's left is free: the admin IAM user, the `monthly-cost-guard` budget, AWS-managed KMS keys, and the project's customer-managed KMS key in its pending-deletion window.

**Notes / next:**
- **The 5 GitHub secrets are stale:** they point at the deleted account and roles. Until they're replaced, `release.yml` and `terraform-plan.yml` fail at `configure-aws-credentials`; `ci.yml` needs no AWS and is unaffected.
- **New account setup:** create the state bucket via `terraform/bootstrap` (new bucket name in `backend.hcl`), apply the OIDC roles, then re-set the 5 secrets.
- **Not pushed yet:** the CI/CD commits are still local. Pushing workflow files needs the `workflow` scope on the GitHub CLI token (`gh auth refresh -h github.com -s workflow`).
