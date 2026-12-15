"""LangGraph request path.

gateway ─► router ─┬─► clarify (low confidence) ─► END
   │               └─► agent ⇄ tools (route-scoped, code-guarded)
   │                      │        ├─► router  (hand back on misroute)
   │                      │        └─► handoff (refused credit / customer asked)
   │                      ▼
   │                    guard (figures + credit claims) ─► retry agent once ─► handoff
   │                      ▼
   │                   finalize (credit status appended FROM THE LEDGER) ─► END
   └─► handoff (sensitive words, asked for a person, assistant switched off)
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Annotated, Literal, TypedDict

from dotenv import load_dotenv
from langchain_core.messages import (AIMessage, AnyMessage, HumanMessage, RemoveMessage, SystemMessage,
                                     ToolMessage)
from langchain_groq import ChatGroq
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from . import handoff as handoff_mod
from .config import SETTINGS
from .guards import check_reply, redact_cards
from .ledger import LEDGER
from .tools import SessionContext, make_tools

load_dotenv()
log = logging.getLogger("billing_agent")

Intent = Literal["explain_bill", "dispute_charge", "payments", "other"]

ROUTER_PROMPT = """Classify the customer's LATEST message for a telecom billing assistant.
- explain_bill: why is my bill this amount / higher / what is this charge
- dispute_charge: charged twice, wrong charge, wants money back, credit, refund, waive a fee
- payments: pay a bill, due date, payment failed, payment confirmation
- other: anything else
Return the intent and your confidence between 0 and 1."""

BASE_PROMPT = """You are an AI assistant for a telecom company, chatting in the app with a signed-in subscriber.
Rules:
- Ground every fact in tool results for THIS conversation: the customer's bill and the policy library.
- Cite the policy article id in brackets, e.g. [POL-106], for every policy statement. Never state a fee,
  refund or eligibility rule that you did not get from search_policy.
- Every dollar figure you write must come from a tool result. Do not do arithmetic the tools didn't do.
- Never assume facts about the customer (passes, consent, outages, payment history). If it matters, call the
  tool that shows it; if you didn't check, don't claim it.
- For a credit that is pending approval or handed to a person, never say it will be applied or when it will
  appear. Say only that it was submitted for review.
- NEVER say you have credited, refunded, waived or applied anything. The system adds the credit status
  to your reply from the ledger. You may say "I've submitted a credit request".
- If a tool says billing is unavailable, say you can't see the bill right now and offer a callback or a
  person. Never answer from memory.
- If the customer asks for a person, call request_human immediately.
- Be concise and plain."""

ROUTE_PROMPTS = {
    "explain_bill": "Explain the bill. Call compare_bills and get_account_profile (roaming passes, add-on consents), "
                    "and check_outages, then name the line items that changed with their line_item_id and amount, "
                    "and cite policy. If something looks like it may qualify for a credit (e.g. a roaming pass was "
                    "active, no add-on consent, a duplicate), say so and offer to review it. If the customer wants money "
                    "back, call hand_back_to_router.",
    "dispute_charge": "The customer disputes a charge. Call get_bill, identify the exact line_item_id and the one "
                      "reason code that fits, check supporting facts (compare_bills, check_outages, profile), then "
                      "call propose_credit. Never state an amount before the tool returns. If no reason code fits "
                      "(e.g. goodwill), call request_human.",
    "payments": "Help with payments and due dates using get_payment_status. To pay, call open_payment_form. "
                "Never ask for card details.",
    "other": "This is outside billing. Answer briefly from the policy library if possible, otherwise call request_human.",
}


class RouteDecision(BaseModel):
    intent: Intent
    confidence: float = Field(ge=0, le=1)


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    intent: str
    confidence: float
    clarified: bool
    outcomes: list[dict]
    turn_start: int
    reroute: bool
    reroutes: int
    reroute_note: str
    handoff_reason: str | None
    handed_off: bool
    handoff_ticket: str
    guard_status: str
    guard_retries: int
    guard_feedback: str
    guard_log: list[dict]
    lines_checked: list[str]


def _models():
    agent = ChatGroq(model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"), temperature=0)
    router = ChatGroq(model=os.getenv("GROQ_ROUTER_MODEL", "openai/gpt-oss-20b"), temperature=0)
    return agent, router


_KEYWORDS = [
    ("dispute_charge", ("charged twice", "refund", "money back", "wrong charge", "credit", "waive", "dispute",
                        "overcharg", "never signed", "remove the", "compensat", "duplicate")),
    ("payments", ("pay ", "payment", "due date", "when is my bill due", "how do i pay")),
    ("explain_bill", ("bill", "charge", "why", "higher", "what is this", "line")),
]


def keyword_route(text: str) -> tuple[str, float]:
    """Fallback when the router model is unavailable."""
    low = text.lower()
    for intent, words in _KEYWORDS:
        if any(w in low for w in words):
            return intent, 0.7
    return "other", 0.3


def _compact(msgs):
    """Dialogue only, with earlier tool results kept as plain context text (no tool-call structure)."""
    out, facts = [], []
    for m in msgs:
        if isinstance(m, ToolMessage):
            facts.append(f"[{m.name}] {str(m.content)[:1500]}")
        elif isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and m.content and not m.tool_calls):
            out.append(m)
    if facts:
        out.insert(0, SystemMessage("Results of tools called earlier in this conversation:\n" + "\n".join(facts)))
    return out


def _dialogue(msgs):
    return [m for m in msgs if isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and m.content and not m.tool_calls)]


def build_agent(account_id: str, conversation_id: str, checkpointer=None):
    llm, router_llm = _models()
    router_llm = router_llm.with_structured_output(RouteDecision)
    holder = {"intent": "other"}
    ctx = SessionContext(account_id=account_id, conversation_id=conversation_id, intent=lambda: holder["intent"])
    route_tools = make_tools(ctx)

    # ---------------- nodes ----------------
    def gateway(state: State):
        last = state["messages"][-1]
        text = redact_cards(last.content)
        upd: dict = {"turn_start": len(state.get("outcomes") or []), "guard_retries": 0, "guard_feedback": "",
                     "handoff_reason": None, "reroute": False, "reroutes": 0, "guard_status": ""}
        if text != last.content:
            upd["messages"] = [HumanMessage(content=text, id=last.id)]
        low = text.lower()
        if state.get("handed_off"):
            upd["handoff_reason"] = "already_with_human"
        elif not SETTINGS.assistant_enabled:
            upd["handoff_reason"] = "assistant switched off"
        elif kw := next((k for k in SETTINGS.escalation_keywords if k in low), None):
            upd["handoff_reason"] = f"sensitive topic: '{kw}'"
        elif any(p in low for p in SETTINGS.human_request_phrases):
            upd["handoff_reason"] = "customer asked for a person"
        return upd

    def router(state: State):
        sys = ROUTER_PROMPT
        if state.get("intent") and not state.get("reroute"):
            sys += (f"\nThe conversation so far was on '{state['intent']}'. A short follow-up (e.g. 'what about the "
                    f"late fee?', 'and that one?') usually continues it; asking to remove, refund or waive a "
                    f"charge is dispute_charge.")
        if state.get("reroute"):
            sys += f"\nThe previous route '{state.get('intent')}' did not fit: {state.get('reroute_note')}. Pick another."
        try:
            d = router_llm.invoke([SystemMessage(sys)] + _dialogue(state["messages"])[-6:])
            intent, conf = d.intent, float(d.confidence)
        except Exception as e:
            log.warning("router model failed (%s); using keyword fallback", str(e)[:200])
            intent, conf = keyword_route(state["messages"][-1].content)
        holder["intent"] = intent
        upd = {"intent": intent, "confidence": conf}
        if state.get("reroute"):
            upd.update(reroute=False, reroutes=state.get("reroutes", 0) + 1, confidence=max(conf, 1.0))
        elif conf >= SETTINGS.router_min_confidence:
            upd["clarified"] = False
        return upd

    def clarify(state: State):
        return {"clarified": True, "messages": [AIMessage(
            "Just to make sure I help with the right thing: is this about (1) why your bill is what it is, "
            "(2) a charge you think is wrong, (3) making or checking a payment, or (4) something else?")]}

    def agent(state: State):
        intent = state["intent"]
        holder["intent"] = intent
        sys = f"{BASE_PROMPT}\n\nROUTE: {intent}\n{ROUTE_PROMPTS[intent]}"
        if state.get("guard_feedback"):
            sys += f"\n\nYOUR PREVIOUS DRAFT WAS BLOCKED BY A CHECK: {state['guard_feedback']}. Rewrite it."
        bound = llm.bind_tools(route_tools[intent])
        history = state["messages"]
        err = ""
        for attempt in range(3):
            try:
                return {"messages": [bound.invoke([SystemMessage(sys)] + history)]}
            except Exception as e:  # e.g. Groq tool_use_failed
                err = str(e)
                log.warning("agent model call failed (attempt %d): %s", attempt + 1, err[:300])
                if "429" in err or "rate limit" in err.lower():   # Groq tokens-per-minute limit: wait, retry
                    wait = re.search(r"try again in ([\d.]+)s", err)
                    time.sleep(min(float(wait.group(1)) + 0.5 if wait else 3.0 * (attempt + 1), 20))
                    continue
                wanted = re.search(r"call tool '([^']+)' which was not in request.tools", err)
                if wanted and state.get("reroutes", 0) < 1:
                    # The model needs a tool from another route: that's a misroute -> back to the router.
                    owner = next((r for r, ts in route_tools.items() if any(t.name == wanted.group(1) for t in ts)), None)
                    if owner and owner != intent:
                        return {"reroute": True, "reroute_note": f"the request needs the {owner} route"}
                # Retry with old tool traffic flattened to text so the model doesn't copy earlier tool calls.
                history = _compact(state["messages"])
        return {"handoff_reason": f"model error: {err[:200]}"}

    def tools(state: State):
        allowed = {t.name: t for t in route_tools[state["intent"]]}
        outcomes = list(state.get("outcomes") or [])
        lines = list(state.get("lines_checked") or [])
        upd: dict = {}
        msgs = []
        for call in state["messages"][-1].tool_calls:
            name, args = call["name"], call.get("args") or {}
            if name not in allowed:
                content = json.dumps({"error": f"tool '{name}' is not available on route '{state['intent']}'"})
            elif name == "request_human":
                upd["handoff_reason"] = f"agent: {args.get('reason', '')}"
                content = "handing off"
            elif name == "hand_back_to_router":
                if state.get("reroutes", 0) < 1:
                    upd.update(reroute=True, reroute_note=args.get("reason", ""))
                    content = "rerouting"
                else:
                    content = json.dumps({"error": "already rerouted once; answer or call request_human"})
            else:
                try:
                    content = allowed[name].invoke(args)
                except Exception as e:
                    content = json.dumps({"error": f"bad arguments: {e}"})
                if name == "propose_credit":
                    lines.append(str(args.get("line_item_id")))
                    try:
                        o = json.loads(content)
                        outcomes.append(o)
                        if o.get("handoff"):
                            upd["handoff_reason"] = f"credit refused: {o.get('explanation')}"
                    except Exception:
                        pass
            msgs.append(ToolMessage(content=content, tool_call_id=call["id"], name=name))
        return {"messages": msgs, "outcomes": outcomes, "lines_checked": lines, **upd}

    def guard(state: State):
        last = state["messages"][-1]
        tool_texts = [m.content for m in state["messages"] if isinstance(m, ToolMessage)]
        executed = any(e.status == "executed" for e in LEDGER.for_conversation(conversation_id))
        violations = check_reply(last.content, tool_texts, executed)
        log = list(state.get("guard_log") or []) + [{"violations": violations}]
        if not violations:
            return {"guard_status": "ok", "guard_log": log}
        remove = [RemoveMessage(id=last.id)]
        if state.get("guard_retries", 0) < 1:
            return {"messages": remove, "guard_status": "retry", "guard_retries": 1,
                    "guard_feedback": "; ".join(violations), "guard_log": log}
        return {"messages": remove, "guard_status": "fail", "guard_log": log,
                "handoff_reason": "reply failed grounding check: " + "; ".join(violations)}

    def finalize(state: State):
        last = state["messages"][-1]
        status = [s for o in (state.get("outcomes") or [])[state.get("turn_start", 0):] if (s := _status_line(o))]
        upd = {"guard_feedback": ""}
        if status:
            upd["messages"] = [AIMessage(content=f"{last.content}\n\n" + "\n".join(status), id=last.id)]
        return upd

    def handoff(state: State):
        if state.get("handoff_reason") == "already_with_human":
            return {"messages": [AIMessage(f"A colleague has your case ({state.get('handoff_ticket')}) and "
                                           f"will reply here shortly.")]}
        outcomes = state.get("outcomes") or []
        proposal = outcomes[-1] if outcomes else None
        told = [m.content for m in _dialogue(state["messages"]) if isinstance(m, AIMessage)]
        transcript = "\n".join(f"{'customer' if isinstance(m, HumanMessage) else 'assistant'}: {m.content}"
                               for m in _dialogue(state["messages"]))
        lines = list(state.get("lines_checked") or []) + re.findall(r"LI-\d+", transcript)
        packet = handoff_mod.create_handoff(
            account_id=account_id, conversation_id=conversation_id, intent=state.get("intent", "unrouted"),
            reason=state.get("handoff_reason") or "", summary=_summarize(llm, transcript),
            bill_lines_checked=lines, proposal=proposal, told_customer=told, transcript=transcript)
        pre = ""
        if proposal and proposal.get("handoff") and proposal.get("explanation"):
            pre = f"I couldn't complete this automatically: {proposal['explanation']}\n\n"
        return {"messages": [AIMessage(pre + handoff_mod.customer_message(packet))],
                "handed_off": True, "handoff_ticket": packet["ticket"]}

    # ---------------- edges ----------------
    def after_gateway(s):
        return "handoff" if s.get("handoff_reason") else "router"

    def after_router(s):
        if s.get("confidence", 0) < SETTINGS.router_min_confidence and not s.get("clarified"):
            return "clarify"
        return "agent"

    def after_agent(s):
        if s.get("handoff_reason"):
            return "handoff"
        if s.get("reroute"):
            return "router"
        return "tools" if getattr(s["messages"][-1], "tool_calls", None) else "guard"

    def after_tools(s):
        if s.get("handoff_reason"):
            return "handoff"
        return "router" if s.get("reroute") else "agent"

    def after_guard(s):
        return {"ok": "finalize", "retry": "agent"}.get(s.get("guard_status"), "handoff")

    g = StateGraph(State)
    for name, fn in [("gateway", gateway), ("router", router), ("clarify", clarify), ("agent", agent),
                     ("tools", tools), ("guard", guard), ("finalize", finalize), ("handoff", handoff)]:
        g.add_node(name, fn)
    g.add_edge(START, "gateway")
    g.add_conditional_edges("gateway", after_gateway, ["handoff", "router"])
    g.add_conditional_edges("router", after_router, ["clarify", "agent"])
    g.add_conditional_edges("agent", after_agent, ["handoff", "router", "tools", "guard"])
    g.add_conditional_edges("tools", after_tools, ["handoff", "router", "agent"])
    g.add_conditional_edges("guard", after_guard, ["finalize", "agent", "handoff"])
    g.add_edge("clarify", END)
    g.add_edge("finalize", END)
    g.add_edge("handoff", END)
    return g.compile(checkpointer=checkpointer or MemorySaver())


def _status_line(o: dict) -> str | None:
    """Credit sentences come from the ledger / engine result, never from the model."""
    d, amt, line = o.get("decision"), o.get("amount", 0), o.get("target_line_id") or o.get("line_item_id")
    if d == "approved":
        e = LEDGER.get(o.get("idempotency_key", ""))
        if e and e.status == "executed":
            return (f"✔ Credit applied: ${e.amount:.2f} on line {e.line_item_id} ({e.reason_code}, ref {e.billing_ref}). "
                    f"It will show on your next bill.")
        return None
    if d == "needs_approval":
        return (f"• A credit of ${amt:.2f} for line {line} has been prepared and sent to a team member for "
                f"approval (case {o.get('ticket')}). You don't need to do anything else.")
    if d == "already_processed":
        return f"• A credit for line {line} has already been processed or is in progress."
    if d and d.startswith("would_"):
        return f"[shadow] engine decision: {d} ${amt:.2f} on {line} - {o.get('explanation')}"
    return None


def _summarize(llm, transcript: str) -> str:
    try:
        return llm.invoke([SystemMessage("Summarize this support chat for a human agent in exactly three short "
                                         "lines: issue, what was checked, what the customer wants."),
                           HumanMessage(transcript[-6000:])]).content
    except Exception:
        return transcript[-500:]
