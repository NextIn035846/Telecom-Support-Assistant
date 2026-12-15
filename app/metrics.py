"""Success metric: RESOLVED CONTACTS = problem fixed, no human agent needed, and no repeat
contact about the same issue within 7 days on ANY channel.
Guardrail: credit dollars per 1,000 contacts vs human agents on the same intent mix.
Containment is reported only as a secondary number (it rewards making humans hard to reach)."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta

from . import systems
from .config import SETTINGS, now
from .ledger import APPROVALS, LEDGER

CONTACTS: list[dict] = []
REPEAT_WINDOW = timedelta(days=7)


def record_contact(*, conversation_id: str, account_id: str, intent: str, handed_off: bool,
                   customer_said_fixed: bool, channel: str = "app_chat", opened_at: datetime | None = None) -> dict:
    opened = opened_at or now()
    spend = sum(e.amount for e in LEDGER.for_conversation(conversation_id) if e.status == "executed")
    rec = {"conversation_id": conversation_id, "account_id": account_id, "intent": intent, "channel": channel,
           "opened_at": opened.isoformat(), "handed_off": handed_off, "fixed": customer_said_fixed,
           "credit_spend": round(spend, 2)}
    CONTACTS.append(rec)
    systems.add_contact(account_id, {"at": rec["opened_at"], "channel": channel, "intent": intent,
                                     "conversation_id": conversation_id})
    return rec


def record_external_contact(account_id: str, intent: str, channel: str = "phone", at: datetime | None = None):
    """A contact on another channel (phone, store, email) - feeds the 7-day repeat check."""
    systems.add_contact(account_id, {"at": (at or now()).isoformat(), "channel": channel, "intent": intent})


def _repeat(c: dict) -> bool:
    t0 = datetime.fromisoformat(c["opened_at"])
    for h in systems.contact_history(c["account_id"]):
        if h.get("conversation_id") == c["conversation_id"]:
            continue
        t = datetime.fromisoformat(h["at"])
        if h["intent"] == c["intent"] and t0 < t <= t0 + REPEAT_WINDOW:
            return True
    return False


def resolved(c: dict) -> bool:
    return c["fixed"] and not c["handed_off"] and not _repeat(c)


def report(as_of: datetime | None = None) -> dict:
    as_of = as_of or now()
    n = len(CONTACTS)
    if not n:
        return {"contacts": 0}
    res = [c for c in CONTACTS if resolved(c)]
    provisional = sum(1 for c in res if datetime.fromisoformat(c["opened_at"]) + REPEAT_WINDOW > as_of)
    spend = sum(c["credit_spend"] for c in CONTACTS)
    mix = Counter(c["intent"] for c in CONTACTS)
    human_baseline = sum(SETTINGS.human_credit_per_1000.get(i, 0) * k for i, k in mix.items()) / n
    per_1000 = spend / n * 1000
    decisions = APPROVALS.decisions
    overrides = sum(1 for x in decisions if x["decision"] == "rejected")
    return {
        "contacts": n,
        "resolved_contacts": len(res),
        "resolution_rate": round(len(res) / n, 3),
        "resolved_still_in_7d_window": provisional,
        "credit_dollars_per_1000_contacts": round(per_1000, 2),
        "human_baseline_per_1000_same_mix": round(human_baseline, 2),
        "guardrail_breached": per_1000 > human_baseline * (1 + SETTINGS.guardrail_tolerance),
        "approval_override_rate": round(overrides / len(decisions), 3) if decisions else None,
        "secondary_containment_rate": round(sum(not c["handed_off"] for c in CONTACTS) / n, 3),
        "reason_code_alerts": reason_code_alerts(as_of),
    }


def reason_code_alerts(as_of: datetime | None = None) -> list[str]:
    """Credit farming: every credit is within policy, but one reason code runs far above its usual rate."""
    as_of = as_of or now()
    hour_ago = as_of - timedelta(hours=1)
    counts = Counter(e.reason_code for e in LEDGER.executed()
                     if datetime.fromisoformat(e.executed_at or e.created_at) >= hour_ago)
    alerts = []
    for rc, k in counts.items():
        base = SETTINGS.reason_code_hourly_baseline.get(rc, 1)
        if k > base * SETTINGS.reason_alert_multiplier:
            alerts.append(f"{rc}: {k} credits in the last hour vs baseline {base}/h")
    return alerts
