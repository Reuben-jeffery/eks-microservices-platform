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
