"""Reset every store to the seed state (sandbox copy of billing for evals and tests)."""
from . import data, handoff, metrics, policy_engine, systems
from .config import reset_settings, set_now
from .ledger import APPROVALS, LEDGER


def reset_all():
    data.reset()
    systems.reset_faults()
    LEDGER.clear()
    APPROVALS.clear()
    handoff.HANDOFF_QUEUE.clear()
    metrics.CONTACTS.clear()
    policy_engine.SHADOW_LOG.clear()
    policy_engine.STATE["auto_paused"] = False
    reset_settings()
    set_now(None)
