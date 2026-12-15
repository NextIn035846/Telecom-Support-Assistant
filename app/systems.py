"""Client wrappers for the systems of record (sandbox implementations).

Read-only: billing reads, CRM, outage feed, policy library.
The single write path: apply_adjustment (bill-adjustments API, owned by billing).
"""
from __future__ import annotations

import itertools
import re
from datetime import date

from . import data
from .config import now


class BillingUnavailable(Exception):
    pass


class BillingTimeout(Exception):
    """The call may or may not have been applied: outcome unknown."""


# Fault injection for the sandbox (evals / tests / CLI /faults).
FAULTS = {"down": False, "timeout_after_apply": 0}
_adj_ids = itertools.count(1)


def reset_faults():
    FAULTS.update(down=False, timeout_after_apply=0)


def d(s: str) -> date:
    return date.fromisoformat(s)


# ---------------- Billing (read) ----------------
def get_bill(account_id: str, cycle: str = "current") -> dict | None:
    if FAULTS["down"]:
        raise BillingUnavailable("billing system unavailable")
    bill = data.DB["bills"].get(account_id, {}).get(cycle)
    if bill is None:
        return None
    out = {**bill, "lines": [dict(l) for l in bill["lines"]]}
    out["total"] = round(sum(l["amount"] for l in bill["lines"]), 2)
    return out


def get_payments(account_id: str) -> list[dict]:
    if FAULTS["down"]:
        raise BillingUnavailable("billing system unavailable")
    return [dict(p) for p in data.DB["payments"].get(account_id, [])]


# ---------------- Billing (the one write path) ----------------
def apply_adjustment(key: str, account_id: str, line_item_id: str, amount: float, reason_code: str) -> str:
    """NOT idempotent by itself (like many real billing APIs) - callers must look up by key before retrying."""
    if FAULTS["down"]:
        raise BillingUnavailable("billing system unavailable")
    ref = f"ADJ-{next(_adj_ids):06d}"
    data.DB["adjustments"].append({"ref": ref, "key": key, "account_id": account_id,
                                   "line_item_id": line_item_id, "amount": amount,
                                   "reason_code": reason_code, "at": now().isoformat()})
    if FAULTS["timeout_after_apply"] > 0:      # applied, but the response is lost
        FAULTS["timeout_after_apply"] -= 1
        raise BillingTimeout("billing API timed out")
    return ref


def find_adjustments(key: str) -> list[dict]:
    if FAULTS["down"]:
        raise BillingUnavailable("billing system unavailable")
    return [a for a in data.DB["adjustments"] if a["key"] == key]


# ---------------- CRM ----------------
def get_profile(account_id: str) -> dict | None:
    p = data.DB["crm"].get(account_id)
    if p is None:
        return None
    return {k: v for k, v in p.items() if k not in ("contact_history",)}


def past_credits(account_id: str) -> list[dict]:
    return list(data.DB["crm"].get(account_id, {}).get("past_credits", []))


def contact_history(account_id: str) -> list[dict]:
    return list(data.DB["crm"].get(account_id, {}).get("contact_history", []))


def add_contact(account_id: str, entry: dict):
    data.DB["crm"][account_id]["contact_history"].append(entry)


# ---------------- Outage feed ----------------
def outages_for(area: str, start: str, end: str) -> list[dict]:
    s, e = d(start), d(end)
    out = []
    for o in data.DB["outages"]:
        if o["area"] != area:
            continue
        os_, oe = max(d(o["start"]), s), min(d(o["end"]), e)
        if os_ <= oe:
            out.append({**o, "days_in_cycle": (oe - os_).days + 1})
    return out


# ---------------- Policy library ----------------
_word = re.compile(r"[a-z]+")


def search_policy(query: str, k: int = 3) -> list[dict]:
    q = set(_word.findall(query.lower()))
    scored = []
    for a in data.POLICY_ARTICLES:
        words = set(_word.findall((a["title"] + " " + a["text"]).lower()))
        score = len(q & words) + 2 * len(q & set(_word.findall(a["title"].lower())))
        if score:
            scored.append((score, a))
    scored.sort(key=lambda x: -x[0])
    return [a for _, a in scored[:k]]


def get_article(article_id: str) -> dict | None:
    return next((a for a in data.POLICY_ARTICLES if a["id"] == article_id), None)
