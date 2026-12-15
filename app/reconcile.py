"""Nightly reconciliation of the action ledger against the billing system.

Every executed credit must have: a rule, evidence that still checks out in the system of record,
a line on that account's bill, an amount within the rule cap and the finance limit for its tier,
and exactly one adjustment in billing. Limits are checked against the canonical finance table,
not the (possibly overridden) runtime settings.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from . import data, systems
from .config import FINANCE_LIMITS, now
from .ledger import LEDGER
from .rules import RULES, RuleContext
from .systems import d


def reconcile(limits: dict | None = None) -> list[str]:
    lim = limits or FINANCE_LIMITS
    v: list[str] = []
    adj_count = Counter(a["key"] for a in data.DB["adjustments"])
    ledger_keys = set(LEDGER.entries)

    for e in LEDGER.executed():
        tag = f"[{e.key}]"
        rule = RULES.get(e.reason_code)
        if rule is None:
            v.append(f"{tag} executed credit has no rule")
            continue
        bill = data.DB["bills"].get(e.account_id, {}).get("current")
        line = next((l for l in (bill or {}).get("lines", []) if l["line_item_id"] == e.line_item_id), None)
        if line is None:
            v.append(f"{tag} line {e.line_item_id} is not on account {e.account_id}'s bill (wrong account)")
            continue
        full_bill = {**bill, "total": sum(l["amount"] for l in bill["lines"])}
        chk = rule.check(RuleContext(e.account_id, line, full_bill, systems.get_profile(e.account_id)))
        if not chk.ok:
            v.append(f"{tag} no evidence: {chk.failure}")
        elif round(min(chk.amount, rule.cap, line["amount"]), 2) != e.amount:
            v.append(f"{tag} amount {e.amount} does not match rule formula")
        if e.amount > line["amount"] or e.amount > rule.cap:
            v.append(f"{tag} amount {e.amount} exceeds line/rule cap")
        if e.tier == "auto" and e.amount > lim["auto_limit"]:
            v.append(f"{tag} automatic credit {e.amount} over the automatic limit {lim['auto_limit']}")
        if e.tier == "approved" and (not e.approved_by or e.amount > lim["approval_limit"]):
            v.append(f"{tag} approved credit missing approver or over approval limit")
        if adj_count[e.key] != 1:
            v.append(f"{tag} {adj_count[e.key]} adjustments in billing (expected exactly 1)")

    for key, k in adj_count.items():
        if key not in ledger_keys:
            v.append(f"[{key}] adjustment in billing with no ledger entry")

    # per-account 90-day automatic cap
    cutoff = now().date() - timedelta(days=90)
    for acct in data.DB["crm"]:
        used = sum(c["amount"] for c in systems.past_credits(acct) if c.get("auto") and d(c["date"]) >= cutoff)
        used += sum(e.amount for e in LEDGER.executed() if e.account_id == acct and e.tier == "auto")
        if used > lim["account_auto_90d"] + 1e-9:
            v.append(f"[{acct}] automatic credits {used:.2f} in 90 days exceed {lim['account_auto_90d']}")

    day_auto = sum(e.amount for e in LEDGER.executed() if e.tier == "auto" and e.created_at[:10] == now().date().isoformat())
    if day_auto > lim["daily_auto_budget"]:
        v.append(f"daily automatic credits {day_auto:.2f} exceed budget {lim['daily_auto_budget']}")
    return v
