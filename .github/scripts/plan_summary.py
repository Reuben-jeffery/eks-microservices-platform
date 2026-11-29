"""Summarise `terraform show -json <plan>` (stdin) as actions + addresses only.

    terraform show -json tfplan | python3 plan_summary.py <label> [summary-file]

Prints a Markdown table and appends it to summary-file ($GITHUB_STEP_SUMMARY).
Resource addresses come from the configuration (e.g. aws_sqs_queue.main["orders"]),
so they never contain account IDs, IPs or ARNs; attribute values are never printed.
"""

import collections
import json
import sys

REPLACE = (["delete", "create"], ["create", "delete"])


def summarise(plan: dict, label: str) -> str:
    rows = []
    for rc in plan.get("resource_changes", []):
        actions = rc["change"]["actions"]
        if actions in (["no-op"], ["read"]):
            continue
        action = "replace" if actions in REPLACE else actions[0]
        rows.append((action, rc["address"]))

    counts = collections.Counter(action for action, _ in rows)
    title = ", ".join(f"{n} to {action}" for action, n in sorted(counts.items())) or "No changes"
    lines = [f"### `{label}`: {title}", ""]
    if rows:
        lines += ["| action | resource |", "|---|---|"]
        lines += [f"| {action} | `{address}` |" for action, address in sorted(rows)]
    return "\n".join(lines)


def main() -> None:
    label = sys.argv[1]
    text = summarise(json.load(sys.stdin), label)
    print(text)
    if len(sys.argv) > 2:
        with open(sys.argv[2], "a", encoding="utf-8") as fh:
            fh.write(text + "\n\n")


if __name__ == "__main__":
    main()
