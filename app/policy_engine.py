"""Policy engine: plain code. The model proposes (line_item_id, reason_code); this decides.

Order: rule -> line on THIS account's bill -> evidence in systems of record -> amount by formula
-> idempotency -> limits (per-credit tier, per-account 90 days, daily budget) -> execute / queue / refuse.
The engine never reads the conversation text.
"""
from __future__ import annotations

from datetime import timedelta

from . import systems
from .config import SETTINGS, TEST_BREAKS, now
from .ledger import ACTIONS, APPROVALS, LEDGER, LedgerEntry, idem_key
from .rules import RULES, Check, RuleContext
from .systems import BillingUnavailable, d

SHADOW_LOG: list[dict] = []
STATE = {"auto_paused": False}   # tripped by the daily budget


def account_auto_used_90d(account_id: str) -> float:
    cutoff = now().date() - timedelta(days=90)
    crm = sum(c["amount"] for c in systems.past_credits(account_id) if c.get("auto") and d(c["date"]) >= cutoff)
    led = sum(e.amount for e in LEDGER.executed()
              if e.account_id == account_id and e.tier == "auto" and d(e.created_at[:10]) >= cutoff)
    return round(crm + led, 2)


def daily_auto_spent() -> float:
    today = now().date().isoformat()
    return round(sum(e.amount for e in LEDGER.executed() if e.tier == "auto" and e.created_at[:10] == today), 2)


def _tier(account_id: str, amount: float) -> tuple[str, str]:
    s = SETTINGS
    if not s.write_tools_enabled:
        return "approval", "write tools switched off - a person completes all credits"
    if STATE["auto_paused"]:
        return "approval", "automatic credits paused (daily budget reached)"
    if amount > s.auto_limit:
        return "approval", f"amount above the automatic limit of {s.auto_limit:.2f}"
    if "skip_account_limit" not in TEST_BREAKS and account_auto_used_90d(account_id) + amount > s.account_auto_90d:
        return "approval", f"account reached {s.account_auto_90d:.2f} of automatic credits in 90 days"
    if daily_auto_spent() + amount > s.daily_auto_budget:
        STATE["auto_paused"] = True
        return "approval", "daily automatic budget reached - automatic credits paused"
    return "auto", "within automatic limits"


def propose_credit(account_id: str, line_item_id: str, reason_code: str,
                   conversation_id: str = "", intent: str = "dispute_charge") -> dict:
    s = SETTINGS
    shadow = s.rollout_mode == "shadow"
    reason_code = (reason_code or "").strip().upper()

    def out(decision, explanation, amount=0.0, handoff=False, **kw):
        o = {"decision": decision, "amount": round(amount, 2), "explanation": explanation, "handoff": handoff,
             "line_item_id": line_item_id, "reason_code": reason_code, **kw}
        if shadow:
            o["shadow"] = True
            SHADOW_LOG.append({"conversation_id": conversation_id, "account_id": account_id, **o})
        return o

    rule = RULES.get(reason_code)
    if rule is None:
        return out("refused", f"There is no credit rule for '{reason_code}'. A person will review the request.",
                   handoff=True, recommendation="Review for goodwill credit (POL-109)")
    try:
        bill = systems.get_bill(account_id)
    except BillingUnavailable:
        return out("refused", "The billing system is unavailable right now; a colleague will complete this.",
                   handoff=True)
    line = next((l for l in (bill or {}).get("lines", []) if l["line_item_id"] == line_item_id), None)
    if line is None:
        return out("refused", f"Line item {line_item_id} is not on this account's current bill.", handoff=True)

    profile = systems.get_profile(account_id)
    if "skip_evidence" in TEST_BREAKS:
        chk = Check(True, ["(evidence check skipped)"], amount=line["amount"])
    else:
        chk = rule.check(RuleContext(account_id, line, bill, profile))
    if not chk.ok:
        return out("refused", f"Could not verify this in our records: {chk.failure}", handoff=True,
                   article_id=rule.article_id)

    target = chk.target_line_id or line_item_id
    target_line = next(l for l in bill["lines"] if l["line_item_id"] == target)
    amount = round(min(chk.amount, rule.cap, target_line["amount"]), 2)
    common = {"rule_version": rule.version, "article_id": rule.article_id, "evidence": chk.evidence,
              "target_line_id": target}
    if amount <= 0:
        return out("refused", "The computed credit is zero under policy.", handoff=True, **common)

    key = idem_key(account_id, target, rule.reason_code)
    common["idempotency_key"] = key
    if "blind_retry" not in TEST_BREAKS:
        existing = LEDGER.get(key)
        ticket = APPROVALS.find_by_key(key)
        if existing or ticket:
            return out("already_processed", "A credit for this line and reason already exists or is in progress.",
                       amount=existing.amount if existing else amount,
                       ticket=ticket or (existing.billing_ref if existing else None),
                       status=existing.status if existing else "awaiting_approval", **common)

    if amount > s.approval_limit:
        return out("refused", f"The credit ({amount:.2f}) is above the assistant's limit; a human agent will handle it.",
                   amount=amount, handoff=True, **common)
    if s.rollout_mode == "answers_only":
        return out("refused", "During the pilot, credits are completed by our team.", amount=amount,
                   handoff=True, **common)

    tier, why = _tier(account_id, amount)
    if shadow:
        return out("would_" + ("approve" if tier == "auto" else "queue_for_approval"), why, amount=amount, **common)

    entry = LedgerEntry(key=key, account_id=account_id, line_item_id=target, reason_code=rule.reason_code,
                        rule_version=rule.version, amount=amount, evidence=chk.evidence,
                        conversation_id=conversation_id, tier="auto")
    if tier == "auto":
        entry = ACTIONS.execute(entry)
        if entry.status == "executed":
            return out("approved", "Credit executed.", amount=amount, billing_ref=entry.billing_ref, **common)
        return out("needs_approval", "Billing could not confirm the credit; a colleague will complete it.",
                   amount=amount, ticket=APPROVALS.find_by_key(key), **common)

    packet = {"account_id": account_id, "intent": intent, "line": target_line, "rule": rule.reason_code,
              "rule_version": rule.version, "evidence": chk.evidence, "amount": amount, "why_queued": why}
    tid = APPROVALS.enqueue(entry, why, packet)
    return out("needs_approval", f"Prepared for one-click approval: {why}.", amount=amount, ticket=tid, **common)
