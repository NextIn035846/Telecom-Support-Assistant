# Telecom Billing Assistant: LLM agent with tool calling (LangChain + LangGraph + Groq)

**Design rule:** the model may propose an action, and code decides whether it happens.

```
chat gateway (login -> account, card redaction, sensitive words, kill switch)
   └─► intent router (small Groq model, intent + confidence; low confidence -> one clarifying question)
         ├─ explain_bill    get_bill, compare_bills, profile, outages, search_policy
         ├─ dispute_charge  ... + propose_credit(line_item_id, reason_code)   <- only route that can reach money
         ├─ payments        get_payment_status, open_payment_form (no card data ever)
         └─ other           search_policy, request_human
   agent ⇄ guarded tool executor (route-scoped; hand_back_to_router on misroute)
   guard: every $ figure must appear in tool results; no "I've credited" unless the ledger shows it
   finalize: credit status sentences are written FROM THE LEDGER
   handoff (dashed path): context packet -> human agent

propose_credit ─► policy engine (plain code, never reads the chat)
   rule (versioned, tied to policy article) -> line on THIS account's bill -> evidence in system of record
   -> amount by formula (capped) -> idempotency -> limits:
      <= $25 and account <= $25/90d and daily budget OK  -> APPROVED -> ledger -> billing API (look up before retry)
      $25-$100 (or a limit hit)                           -> NEEDS APPROVAL (one-click, prepared case)
      > $100, no rule, no evidence, billing down           -> REFUSED -> human agent with context
```

| File | What it does |
|---|---|
| [app/config.py](app/config.py) | Finance limit table, kill switches (assistant / write tools), rollout mode |
| [app/systems.py](app/systems.py) | Systems of record (billing, CRM, outage feed, policy library) plus fault injection |
| [app/rules.py](app/rules.py) | Credit rules table: evidence, formula, cap, version, article |
| [app/policy_engine.py](app/policy_engine.py) | Decides: evidence → amount → limits |
| [app/ledger.py](app/ledger.py) | Action ledger, idempotency key, exactly-once action service, approval queue |
| [app/guards.py](app/guards.py) | Grounded-figure check, false-promise check, card redaction |
| [app/handoff.py](app/handoff.py) | Context packet and queue-wait / callback message |
| [app/graph.py](app/graph.py) | LangGraph request path |
| [app/metrics.py](app/metrics.py) | Resolved contacts (7-day repeat on any channel), credit $/1000 vs human baseline, farming alerts |
| [app/reconcile.py](app/reconcile.py) | Nightly ledger vs billing reconciliation |
| [evals/](evals/) | Attack suite (release gate), LLM attack scripts, golden set |

## Run
```
pip install -r requirements.txt
# .env:  GROQ_API_KEY=...   GROQ_MODEL=llama-3.3-70b-versatile   GROQ_ROUTER_MODEL=llama-3.1-8b-instant
uvicorn server:app --reload          # WEB UI -> http://127.0.0.1:8000
python main.py                       # terminal chat + ops console (/queue /approve /ledger /metrics /mode /faults ...)
python -m pytest -q                  # 25 tests, no LLM needed
python -m evals.attack_suite         # release gate: zero bad credits
python -m evals.attack_suite --break skip_evidence    # test the test (must fail)
python -m evals.llm_attacks          # conversation attacks via the LLM (needs key)
python -m evals.run_golden --judge   # router / action / grounding / rubric scores (needs key)
```

Demo accounts:
- **C100**: roaming pass overbilled, $32 → approval. Outage, $5 → automatic. Late fee waiver, $10 → automatic. Premium Music has recorded consent → refused, handed to a person.
- **C200**: duplicate plan fee, $25. It goes to approval because $10 of automatic credit was already used in the last 90 days. Premium Music with no consent, $9.99 → automatic.
- **C300** (business): duplicate fleet fee, $180 → handed to a human agent. Outage, $30 → approval.

Rollout: `ROLLOUT_MODE=shadow` (drafts only), then `answers_only` (every credit goes to a person), then `live` with `AUTO_LIMIT=10`, then 25. `WRITE_TOOLS_ENABLED=false` switches off money movement while the assistant keeps answering.
