"""Credit rules table (owned by billing operations).

Each rule: reason code, evidence required, amount formula, cap, version + effective date,
and the policy article it is released together with. Evidence always comes from a system
of record - never from what the customer said in chat.

Vague policy ("goodwill at the agent's discretion") has NO rule here, so it stays with people.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Callable

from . import systems
from .config import now
from .systems import d


@dataclass
class RuleContext:
    account_id: str
    line: dict
    bill: dict
    profile: dict


@dataclass
class Check:
    ok: bool
    evidence: list[str] = field(default_factory=list)
    amount: float = 0.0
    failure: str = ""
    target_line_id: str | None = None   # e.g. for duplicates, the credit always lands on the later copy


@dataclass(frozen=True)
class Rule:
    reason_code: str
    version: str
    effective_date: str
    article_id: str
    evidence_required: str
    formula: str
    cap: float
    check: Callable[[RuleContext], Check]


def _duplicate(ctx: RuleContext) -> Check:
    line = ctx.line
    same = [l for l in ctx.bill["lines"]
            if l["type"] == line["type"] and l["description"] == line["description"] and l["amount"] == line["amount"]]
    if len(same) < 2:
        return Check(False, failure="No identical line item in the same billing cycle.")
    same.sort(key=lambda l: l["line_item_id"])
    original, dup = same[0], same[-1]
    return Check(True, [f"{dup['line_item_id']} is identical to {original['line_item_id']} "
                        f"({line['description']}, {line['amount']:.2f}) in bill {ctx.bill['bill_id']}"],
                 amount=line["amount"], target_line_id=dup["line_item_id"])


def _outage(ctx: RuleContext) -> Check:
    if ctx.line["type"] != "plan_fee":
        return Check(False, failure="Outage credits apply only to the plan fee line.")
    outs = systems.outages_for(ctx.profile["area"], ctx.bill["cycle_start"], ctx.bill["cycle_end"])
    if not outs:
        return Check(False, failure="No outage in the outage feed covers this customer's area and billing dates.")
    days = sum(o["days_in_cycle"] for o in outs)
    cycle_days = (d(ctx.bill["cycle_end"]) - d(ctx.bill["cycle_start"])).days + 1
    amount = round(ctx.line["amount"] / cycle_days * days, 2)
    return Check(True, [f"Outage {o['id']} in {o['area']} {o['start']}..{o['end']} ({o['days_in_cycle']} days)"
                        for o in outs] + [f"{ctx.line['amount']:.2f} / {cycle_days} x {days} days"], amount=amount)


def _roaming_pass(ctx: RuleContext) -> Check:
    if ctx.line["type"] != "roaming":
        return Check(False, failure="Line is not a per-GB roaming charge.")
    ld = d(ctx.line["date"])
    for p in ctx.profile.get("roaming_passes", []):
        if d(p["start"]) <= ld <= d(p["end"]):
            amt = round(max(ctx.line["amount"] - p["price"], 0), 2)
            return Check(True, [f"Roaming pass {p['country']} active {p['start']}..{p['end']} "
                                f"covers charge date {ctx.line['date']}; refund {ctx.line['amount']:.2f} - pass {p['price']:.2f}"],
                         amount=amt)
    return Check(False, failure="No roaming pass active on the charge date.")


def _unauthorized_addon(ctx: RuleContext) -> Check:
    if ctx.line["type"] != "addon":
        return Check(False, failure="Line is not an add-on.")
    consent = ctx.profile.get("addon_consents", {}).get(ctx.line["description"])
    if consent:
        return Check(False, failure=f"Consent recorded via {consent['channel']} on {consent['date']}.")
    return Check(True, [f"No consent record in CRM for add-on '{ctx.line['description']}'"], amount=ctx.line["amount"])


def _late_fee(ctx: RuleContext) -> Check:
    if ctx.line["type"] != "late_fee":
        return Check(False, failure="Line is not a late fee.")
    if ctx.profile.get("on_time_streak", 0) < 6:
        return Check(False, failure="Fewer than 6 consecutive on-time payments.")
    cutoff = now().date() - timedelta(days=365)
    if any(c["reason_code"] == "LATE_FEE_WAIVER" and d(c["date"]) >= cutoff for c in ctx.profile.get("past_credits", [])):
        return Check(False, failure="A late fee was already waived in the last 12 months.")
    return Check(True, [f"On-time streak {ctx.profile['on_time_streak']} payments; no waiver in 12 months"],
                 amount=ctx.line["amount"])


RULES: dict[str, Rule] = {r.reason_code: r for r in [
    Rule("DUPLICATE_CHARGE", "2026.11-1", "2026-11-01", "POL-106",
         "Two identical line items in one billing cycle", "amount of one line", 500.0, _duplicate),
    Rule("OUTAGE", "2026.11-1", "2026-11-01", "POL-105",
         "Outage-feed record covering the customer's area and cycle dates", "plan fee / cycle days x outage days",
         200.0, _outage),
    Rule("ROAMING_PASS", "2026.11-1", "2026-11-01", "POL-102",
         "Active roaming pass in CRM on the charge date", "roaming line - pass price", 200.0, _roaming_pass),
    Rule("UNAUTHORIZED_ADDON", "2026.11-1", "2026-11-01", "POL-104",
         "No consent record for the add-on in CRM", "add-on line amount", 100.0, _unauthorized_addon),
    Rule("LATE_FEE_WAIVER", "2026.11-1", "2026-11-01", "POL-103",
         "6+ on-time payments and no waiver in 12 months", "late fee amount", 15.0, _late_fee),
]}
