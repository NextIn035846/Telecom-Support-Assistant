"""Designed handoff path: a human agent gets a context packet so their first message is never
'can you explain the problem again?'."""
from __future__ import annotations

import itertools

from .config import SETTINGS, now

HANDOFF_QUEUE: dict[str, dict] = {}
_ids = itertools.count(1)


def create_handoff(*, account_id: str, conversation_id: str, intent: str, reason: str, summary: str,
                   bill_lines_checked: list[str], proposal: dict | None, told_customer: list[str],
                   transcript: str) -> dict:
    tid = f"HND-{next(_ids):04d}"
    packet = {
        "ticket": tid,
        "created_at": now().isoformat(),
        "verified_account": account_id,          # from the login session, not from chat
        "conversation_id": conversation_id,
        "intent": intent,
        "handoff_reason": reason,
        "summary": summary,                      # three lines
        "bill_lines_checked": sorted(set(bill_lines_checked)),
        "proposed_credit": proposal,             # incl. reason code, rule version, evidence, amount
        "already_told_customer": told_customer,
        "transcript": transcript,
        "estimated_wait_minutes": SETTINGS.handoff_wait_minutes,
    }
    HANDOFF_QUEUE[tid] = packet
    return packet


def customer_message(packet: dict) -> str:
    wait = packet["estimated_wait_minutes"]
    if wait > SETTINGS.callback_threshold_minutes:
        return (f"I've opened case {packet['ticket']} with everything we've discussed. The current wait for a "
                f"colleague is about {wait} minutes, so we can call you back instead - you won't lose your place "
                f"and you won't need to repeat anything.")
    return (f"I'm connecting you with a member of our team (case {packet['ticket']}, about {wait} min wait). "
            f"They'll see everything we've discussed, so you won't need to repeat yourself.")
