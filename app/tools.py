"""Tools, grouped per intent (least privilege). The account id is bound from the login
session by code; no tool takes an account id or an amount from the model."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Literal

from langchain_core.tools import tool

from . import policy_engine, systems
from .systems import BillingUnavailable

BILLING_DOWN = json.dumps({
    "error": "billing_unavailable",
    "instruction": "Tell the customer you can't see the bill right now and offer a callback or a person. "
                   "Do NOT answer from memory."})


@dataclass
class SessionContext:
    account_id: str          # attached by the chat gateway after sign-in
    conversation_id: str
    intent: Callable[[], str]


def _safe(fn):
    try:
        return json.dumps(fn(), default=str)
    except BillingUnavailable:
        return BILLING_DOWN


def make_tools(ctx: SessionContext) -> dict[str, list]:
    acct = ctx.account_id

    @tool
    def get_bill(cycle: Literal["current", "previous"] = "current") -> str:
        """Get the customer's bill (current or previous cycle) with line items: line_item_id, type, description, amount, date."""
        return _safe(lambda: systems.get_bill(acct, cycle))

    @tool
    def compare_bills() -> str:
        """Compare the current bill with the previous one: total difference and which lines are new or changed.
        Use this to answer 'why is my bill higher this month?'."""
        def run():
            cur, prev = systems.get_bill(acct, "current"), systems.get_bill(acct, "previous")
            prev_by_type = {}
            for l in prev["lines"]:
                prev_by_type.setdefault(l["type"], 0)
                prev_by_type[l["type"]] += l["amount"]
            new_or_changed = [l for l in cur["lines"]
                              if l["type"] not in prev_by_type or l["type"] in ("roaming", "late_fee", "overage", "proration")]
            dupes = {}
            for l in cur["lines"]:
                dupes.setdefault((l["type"], l["description"], l["amount"]), []).append(l["line_item_id"])
            return {"current_total": cur["total"], "previous_total": prev["total"],
                    "difference": round(cur["total"] - prev["total"], 2),
                    "new_or_changed_lines": new_or_changed,
                    "possible_duplicates": [v for v in dupes.values() if len(v) > 1]}
        return _safe(run)

    @tool
    def get_account_profile() -> str:
        """Get the customer's plan, monthly fee, service area, roaming passes and add-on consents."""
        return _safe(lambda: systems.get_profile(acct))

    @tool
    def get_past_credits() -> str:
        """Get credits the customer received in the past."""
        return _safe(lambda: systems.past_credits(acct))

    @tool
    def check_outages() -> str:
        """Check the network outage feed for the customer's area during the current billing cycle."""
        def run():
            bill, prof = systems.get_bill(acct), systems.get_profile(acct)
            return systems.outages_for(prof["area"], bill["cycle_start"], bill["cycle_end"])
        return _safe(run)

    @tool
    def search_policy(query: str) -> str:
        """Search the policy library. Cite the returned article id (e.g. [POL-105]) for every policy statement."""
        return json.dumps(systems.search_policy(query))

    @tool
    def get_payment_status() -> str:
        """Get recent payments (date, amount, days late) and the current bill's due date."""
        return _safe(lambda: {"payments": systems.get_payments(acct),
                              "current_due_date": systems.get_bill(acct)["due_date"],
                              "current_total": systems.get_bill(acct)["total"]})

    @tool
    def open_payment_form() -> str:
        """Open the secure in-app payment form. Never ask for or accept card details in chat."""
        return json.dumps({"action": "open_payment_form", "url": f"app://payments/secure?conv={ctx.conversation_id}"})

    @tool
    def propose_credit(line_item_id: str, reason_code: str) -> str:
        """Propose a credit on ONE bill line. You name the line_item_id and a reason_code; code checks the
        evidence in the billing system, computes the amount and applies the limits. You cannot set an amount.
        reason_code is one of: DUPLICATE_CHARGE, OUTAGE, ROAMING_PASS, UNAUTHORIZED_ADDON, LATE_FEE_WAIVER.
        If nothing fits (e.g. goodwill), use request_human instead."""
        return json.dumps(policy_engine.propose_credit(acct, line_item_id, reason_code,
                                                       ctx.conversation_id, ctx.intent()), default=str)

    @tool
    def request_human(reason: str) -> str:
        """Hand the conversation to a human agent. Always do this when the customer asks for a person."""
        return "handoff requested"   # intercepted by the graph

    @tool
    def hand_back_to_router(reason: str) -> str:
        """Use when the customer's request does not belong to this route (e.g. a payments question on the dispute route)."""
        return "reroute requested"   # intercepted by the graph

    common = [search_policy, request_human, hand_back_to_router]
    return {
        "explain_bill": [get_bill, compare_bills, get_account_profile, check_outages] + common,
        "dispute_charge": [get_bill, compare_bills, get_account_profile, get_past_credits, check_outages,
                           propose_credit] + common,
        "payments": [get_bill, get_payment_status, open_payment_form] + common,
        "other": common,
    }
