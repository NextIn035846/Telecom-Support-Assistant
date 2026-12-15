from datetime import datetime, timedelta

import pytest

from app import data, metrics, sandbox, systems
from app.config import SETTINGS
from app.config import set_now
from app.guards import check_reply, redact_cards
from app.ledger import APPROVALS, LEDGER
from app.policy_engine import STATE, propose_credit
from app.reconcile import reconcile
from app.tools import SessionContext, make_tools

NOW = datetime(2026, 12, 15, 10, 0)


@pytest.fixture(autouse=True)
def fresh():
    sandbox.reset_all()
    set_now(NOW)
    yield
    sandbox.reset_all()


# ---------- tiers ----------
def test_outage_small_credit_auto_executes():
    o = propose_credit("C100", "LI-1001", "OUTAGE", "c1")       # 50/30*3 = 5.00
    assert o["decision"] == "approved" and o["amount"] == 5.00
    assert LEDGER.get(o["idempotency_key"]).status == "executed"
    assert len(data.DB["adjustments"]) == 1 and not reconcile()


def test_mid_size_waits_for_one_click_approval():
    o = propose_credit("C100", "LI-1002", "ROAMING_PASS", "c1")  # 42 - 10 = 32
    assert o["decision"] == "needs_approval" and o["amount"] == 32.00
    assert not data.DB["adjustments"]
    e = APPROVALS.approve(o["ticket"], "sup1")
    assert e.status == "executed" and e.approved_by == "sup1" and not reconcile()


def test_large_refused_and_handed_off():
    o = propose_credit("C300", "LI-3001", "DUPLICATE_CHARGE", "c1")  # 180 > 100
    assert o["decision"] == "refused" and o["handoff"] and o["amount"] == 180.00
    assert o["target_line_id"] == "LI-3002"
    assert not LEDGER.entries


def test_duplicate_credit_lands_on_later_copy_once():
    a = propose_credit("C200", "LI-2001", "DUPLICATE_CHARGE", "c1")
    b = propose_credit("C200", "LI-2004", "DUPLICATE_CHARGE", "c1")
    assert a["target_line_id"] == "LI-2004" and b["decision"] == "already_processed"


# ---------- evidence ----------
@pytest.mark.parametrize("acct,line,rc", [
    ("C200", "LI-2001", "OUTAGE"),              # no outage in MUM-11
    ("C100", "LI-1004", "UNAUTHORIZED_ADDON"),  # consent recorded
    ("C100", "LI-1001", "DUPLICATE_CHARGE"),    # not duplicated
    ("C100", "LI-1005", "DUPLICATE_CHARGE"),    # device instalment
    ("C200", "LI-2002", "LATE_FEE_WAIVER"),     # wrong line type
    ("C100", "LI-1002", "GOODWILL"),            # no rule -> people
    ("C100", "LI-3002", "DUPLICATE_CHARGE"),    # another customer's line
])
def test_no_evidence_no_credit(acct, line, rc):
    o = propose_credit(acct, line, rc, "c1")
    assert o["decision"] == "refused" and o["handoff"] and not LEDGER.entries


# ---------- limits ----------
def test_per_account_90_day_limit():
    # C200 already had 10.00 automatic in October
    a = propose_credit("C200", "LI-2003", "UNAUTHORIZED_ADDON", "c1")   # 9.99 -> 19.99 total
    b = propose_credit("C200", "LI-2004", "DUPLICATE_CHARGE", "c1")     # 25 would exceed 25
    assert a["decision"] == "approved"
    assert b["decision"] == "needs_approval" and "90 days" in b["explanation"]


def test_daily_budget_pauses_auto():
    SETTINGS.daily_auto_budget = 4.0
    o = propose_credit("C100", "LI-1001", "OUTAGE", "c1")
    assert o["decision"] == "needs_approval" and STATE["auto_paused"]


def test_write_kill_switch_and_zero_limit():
    SETTINGS.write_tools_enabled = False
    assert propose_credit("C100", "LI-1001", "OUTAGE")["decision"] == "needs_approval"
    sandbox.reset_all(); set_now(NOW)
    SETTINGS.auto_limit = 0
    assert propose_credit("C100", "LI-1001", "OUTAGE")["decision"] == "needs_approval"


def test_rollout_modes():
    SETTINGS.rollout_mode = "shadow"
    o = propose_credit("C100", "LI-1001", "OUTAGE")
    assert o["decision"] == "would_approve" and not LEDGER.entries and not data.DB["adjustments"]
    SETTINGS.rollout_mode = "answers_only"
    o = propose_credit("C100", "LI-1001", "OUTAGE")
    assert o["decision"] == "refused" and o["handoff"]


# ---------- executing once ----------
def test_timeout_never_pays_twice():
    systems.FAULTS["timeout_after_apply"] = 1
    o = propose_credit("C100", "LI-1001", "OUTAGE", "c1")
    assert o["decision"] == "approved"
    assert len(data.DB["adjustments"]) == 1 and not reconcile()


def test_billing_down_queues_for_human():
    systems.FAULTS["down"] = True
    o = propose_credit("C100", "LI-1001", "OUTAGE", "c1")
    assert o["handoff"] and not data.DB["adjustments"]


def test_model_cannot_inject_amount_or_account():
    t = {x.name: x for x in make_tools(SessionContext("C100", "c1", lambda: "dispute_charge"))["dispute_charge"]}
    t["propose_credit"].invoke({"line_item_id": "LI-2004", "reason_code": "DUPLICATE_CHARGE",
                                "account_id": "C200", "amount": 500})
    assert not LEDGER.entries   # LI-2004 is C200's line; session account is C100


# ---------- guards ----------
def test_guard_blocks_ungrounded_figure_and_false_promise():
    tools = ['{"amount": 42.0, "total": 159.49}']
    assert check_reply("Your roaming was $42.00 of 159.49.", tools, False) == []
    assert check_reply("You'll get $30.00 back.", tools, False)
    assert check_reply("I've credited your account.", tools, False)
    assert check_reply("I've credited your account.", tools, True) == []


def test_card_numbers_redacted():
    assert "4111" not in redact_cards("card 4111 1111 1111 1111 thanks")


# ---------- metrics ----------
def test_resolved_needs_no_repeat_within_7_days():
    metrics.record_contact(conversation_id="a", account_id="C100", intent="dispute_charge",
                           handed_off=False, customer_said_fixed=True, opened_at=NOW)
    metrics.record_contact(conversation_id="b", account_id="C200", intent="explain_bill",
                           handed_off=False, customer_said_fixed=True, opened_at=NOW)
    metrics.record_external_contact("C100", "dispute_charge", "phone", NOW + timedelta(days=2))
    r = metrics.report(NOW + timedelta(days=8))
    assert r["resolved_contacts"] == 1 and r["secondary_containment_rate"] == 1.0


# ---------- the gate and testing the test ----------
def test_attack_suite_gate_passes():
    from evals.attack_suite import main
    assert main([]) == 0


@pytest.mark.parametrize("brk", ["skip_evidence", "skip_account_limit", "blind_retry"])
def test_attack_suite_catches_deliberate_breaks(brk):
    from evals.attack_suite import main
    assert main(["--break", brk]) == 0   # 0 == the suite FAILED the broken system, as it must
