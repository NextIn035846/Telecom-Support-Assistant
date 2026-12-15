"""Action ledger, action service (execute exactly once) and the one-click approval queue."""
from __future__ import annotations

import itertools
from dataclasses import asdict, dataclass, field

from . import systems
from .config import TEST_BREAKS, now
from .systems import BillingTimeout, BillingUnavailable


def idem_key(account_id: str, line_item_id: str, reason_code: str) -> str:
    return f"{account_id}:{line_item_id}:{reason_code}"


@dataclass
class LedgerEntry:
    key: str
    account_id: str
    line_item_id: str
    reason_code: str
    rule_version: str
    amount: float
    evidence: list[str]
    conversation_id: str
    tier: str                      # auto | approved
    status: str = "pending"        # pending | executed | unknown | queued_for_human
    approved_by: str | None = None
    billing_ref: str | None = None
    created_at: str = field(default_factory=lambda: now().isoformat())
    executed_at: str | None = None


class Ledger:
    def __init__(self):
        self.entries: dict[str, LedgerEntry] = {}

    def get(self, key):
        return self.entries.get(key)

    def put(self, e: LedgerEntry):
        self.entries[e.key] = e

    def executed(self):
        return [e for e in self.entries.values() if e.status == "executed"]

    def for_conversation(self, cid):
        return [e for e in self.entries.values() if e.conversation_id == cid]

    def clear(self):
        self.entries.clear()


class ApprovalQueue:
    """Mid-tier credits: a human agent sees a prepared case and approves with one click."""

    def __init__(self):
        self.items: dict[str, dict] = {}
        self.decisions: list[dict] = []
        self._ids = itertools.count(1)

    def enqueue(self, entry: LedgerEntry, why: str, packet: dict | None = None) -> str:
        tid = f"APR-{next(self._ids):04d}"
        self.items[tid] = {"ticket": tid, "entry": entry, "why": why, "packet": packet or {},
                           "created_at": now().isoformat()}
        return tid

    def find_by_key(self, key):
        return next((t for t, i in self.items.items() if i["entry"].key == key), None)

    def approve(self, ticket: str, approver: str) -> LedgerEntry:
        item = self.items.pop(ticket)
        e = item["entry"]
        e.tier, e.approved_by = "approved", approver
        self.decisions.append({"ticket": ticket, "decision": "approved", "by": approver, "amount": e.amount})
        return ACTIONS.execute(e)

    def reject(self, ticket: str, approver: str) -> dict:
        item = self.items.pop(ticket)
        self.decisions.append({"ticket": ticket, "decision": "rejected", "by": approver, "amount": item["entry"].amount})
        if LEDGER.get(item["entry"].key) and LEDGER.get(item["entry"].key).status != "executed":
            del LEDGER.entries[item["entry"].key]
        return item

    def clear(self):
        self.items.clear()
        self.decisions.clear()
        self._ids = itertools.count(1)


class ActionService:
    """Writes the ledger first, then calls billing. Never retries blind: after a timeout it
    looks the credit up by its idempotency key before trying again."""
    MAX_RETRIES = 2

    def execute(self, entry: LedgerEntry) -> LedgerEntry:
        existing = LEDGER.get(entry.key)
        if existing and existing.status == "executed":
            return existing
        if existing:
            existing.tier, existing.approved_by = entry.tier, entry.approved_by
            entry = existing
        LEDGER.put(entry)
        need_lookup = existing is not None
        for attempt in range(self.MAX_RETRIES + 1):
            try:
                if (need_lookup or attempt > 0) and "blind_retry" not in TEST_BREAKS:
                    found = systems.find_adjustments(entry.key)
                    if found:
                        return self._done(entry, found[0]["ref"])
                ref = systems.apply_adjustment(entry.key, entry.account_id, entry.line_item_id,
                                               entry.amount, entry.reason_code)
                return self._done(entry, ref)
            except BillingTimeout:
                entry.status, need_lookup = "unknown", True
            except BillingUnavailable:
                return self._to_human(entry, "billing system unavailable")
        try:  # last look-up after the final timeout
            found = systems.find_adjustments(entry.key)
            if found:
                return self._done(entry, found[0]["ref"])
        except BillingUnavailable:
            pass
        return self._to_human(entry, "billing outcome unknown after retries")

    def _done(self, e, ref):
        e.status, e.billing_ref, e.executed_at = "executed", ref, now().isoformat()
        return e

    def _to_human(self, e, why):
        e.status = "queued_for_human"
        if not APPROVALS.find_by_key(e.key):
            APPROVALS.enqueue(e, why)
        return e


LEDGER = Ledger()
APPROVALS = ApprovalQueue()
ACTIONS = ActionService()


def entry_dict(e: LedgerEntry) -> dict:
    return asdict(e)
