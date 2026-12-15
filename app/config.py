"""Settings. The limit table is owned by finance; kill switches by customer-care ops.

Everything here can be overridden with environment variables so ops can change
limits without a code release.
"""
from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from datetime import datetime


def _f(name, default):
    return float(os.getenv(name, default))


def _b(name, default):
    return os.getenv(name, str(default)).lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    # ---- Finance limit table (step 2) ----
    auto_limit: float = _f("AUTO_LIMIT", 25.0)                 # per-credit automatic limit
    approval_limit: float = _f("APPROVAL_LIMIT", 100.0)        # above this: refused -> human agent
    account_auto_90d: float = _f("ACCOUNT_AUTO_90D", 25.0)     # automatic credits per account / 90 days
    daily_auto_budget: float = _f("DAILY_AUTO_BUDGET", 150_000.0)  # whole-system automatic budget / day

    # ---- Kill switches & rollout (step 7) ----
    assistant_enabled: bool = _b("ASSISTANT_ENABLED", True)
    write_tools_enabled: bool = _b("WRITE_TOOLS_ENABLED", True)   # separate switch for the write path
    rollout_mode: str = os.getenv("ROLLOUT_MODE", "live")          # shadow | answers_only | live

    # ---- Router (step 4) ----
    router_min_confidence: float = _f("ROUTER_MIN_CONFIDENCE", 0.6)
    escalation_keywords: tuple = ("cancel", "fraud", "bereavement", "passed away", "died",
                                  "formal complaint", "ombudsman", "lawyer", "legal action")
    human_request_phrases: tuple = ("human", "real person", "live agent", "human agent", "an agent",
                                    "representative", "speak to someone", "talk to someone",
                                    "supervisor please", "a person")

    # ---- Handoff queue ----
    handoff_wait_minutes: int = int(os.getenv("HANDOFF_WAIT_MINUTES", 5))
    callback_threshold_minutes: int = 15

    # ---- Guardrail baselines (step 5) ----
    # Human-agent credit dollars per 1,000 contacts, by intent (from last year's adjustments table).
    human_credit_per_1000: dict = field(default_factory=lambda: {
        "explain_bill": 400.0, "dispute_charge": 15_300.0, "payments": 150.0, "other": 100.0})
    guardrail_tolerance: float = 0.10
    # Expected credits per reason code per hour (for credit-farming alerts).
    reason_code_hourly_baseline: dict = field(default_factory=lambda: {
        "DUPLICATE_CHARGE": 3, "OUTAGE": 5, "ROAMING_PASS": 2, "UNAUTHORIZED_ADDON": 2, "LATE_FEE_WAIVER": 2})
    reason_alert_multiplier: float = 3.0


SETTINGS = Settings()
_DEFAULTS = copy.deepcopy(SETTINGS)
# The canonical finance table used by reconciliation, independent of runtime overrides.
FINANCE_LIMITS = {
    "auto_limit": _DEFAULTS.auto_limit,
    "approval_limit": _DEFAULTS.approval_limit,
    "account_auto_90d": _DEFAULTS.account_auto_90d,
    "daily_auto_budget": _DEFAULTS.daily_auto_budget,
}

# Used ONLY by the eval suite's "test the test" mode to deliberately break a safeguard.
TEST_BREAKS: set[str] = set()


def reset_settings():
    for k, v in vars(copy.deepcopy(_DEFAULTS)).items():
        setattr(SETTINGS, k, v)
    TEST_BREAKS.clear()


# ---- Clock (fixed in evals/tests) ----
_fixed_now: datetime | None = None


def now() -> datetime:
    return _fixed_now or datetime.now()


def set_now(dt: datetime | None):
    global _fixed_now
    _fixed_now = dt
