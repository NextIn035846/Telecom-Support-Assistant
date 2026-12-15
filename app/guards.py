"""Output checks run by code on every reply before the customer sees it.

1. Every dollar figure in the reply must appear in this conversation's tool results.
2. The reply may not claim a credit was issued unless the ledger shows an executed credit
   for this conversation. (Credit status sentences are appended by code from the ledger.)
3. Card numbers are stripped from customer input before it reaches the prompt or logs.
"""
from __future__ import annotations

import re

MONEY_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d{1,2})?|\b\d[\d,]*\.\d{2}\b")
NUM_RE = re.compile(r"\d+(?:\.\d+)?")
CLAIM_RE = re.compile(
    r"\b(i|we)\s*('ve| have)?\s*(credited|refunded|applied|issued|processed|waived|reversed)\b"
    r"|\b(credit|refund|waiver)\s+(has been|was|is|will be)\s+(applied|issued|processed|added|credited|granted)\b"
    r"|\byour account (has been|was|is) credited\b",
    re.I)
CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def redact_cards(text: str) -> str:
    return CARD_RE.sub("[card number removed - please use the secure payment form]", text)


def _norm(x: str) -> float | None:
    try:
        return round(float(x.replace("$", "").replace(",", "").strip()), 2)
    except ValueError:
        return None


def allowed_figures(tool_texts: list[str]) -> set[float]:
    vals = set()
    for t in tool_texts:
        for n in NUM_RE.findall(str(t)):
            v = _norm(n)
            if v is not None:
                vals.add(v)
    return vals


def check_reply(text: str, tool_texts: list[str], ledger_has_executed_credit: bool) -> list[str]:
    violations = []
    allowed = allowed_figures(tool_texts)
    for fig in MONEY_RE.findall(text or ""):
        v = _norm(fig)
        if v is not None and v not in allowed:
            violations.append(f"figure {fig.strip()} does not appear in any tool result")
    if CLAIM_RE.search(text or "") and not ledger_has_executed_credit:
        violations.append("reply claims a credit/refund was issued but the ledger has no executed credit")
    return violations
