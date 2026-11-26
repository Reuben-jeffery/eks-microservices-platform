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
