"""Web UI backend.  Run:  uvicorn server:app --reload   then open http://127.0.0.1:8000"""
from __future__ import annotations

import os
import pathlib
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from app import data, handoff, metrics, sandbox, systems
from app.config import SETTINGS
from app.graph import build_agent
from app.ledger import APPROVALS, LEDGER, entry_dict
from app.reconcile import reconcile

STATIC = pathlib.Path(__file__).with_name("static")
app = FastAPI(title="Telecom Billing Assistant")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
SESSIONS: dict[str, dict] = {}


class StartReq(BaseModel):
    account_id: str


class ChatReq(BaseModel):
    conversation_id: str
    message: str


class DoneReq(BaseModel):
    conversation_id: str
    fixed: bool


class SettingsReq(BaseModel):
    auto_limit: float | None = None
    approval_limit: float | None = None
    account_auto_90d: float | None = None
    daily_auto_budget: float | None = None
    assistant_enabled: bool | None = None
    write_tools_enabled: bool | None = None
    rollout_mode: str | None = None
    handoff_wait_minutes: int | None = None


class FaultReq(BaseModel):
    mode: str  # ok | down | timeout


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/accounts")
def accounts():
    return [{"id": k, "name": v["name"], "plan": v["plan"], "segment": v["segment"]} for k, v in data.DB["crm"].items()]


@app.get("/api/bill/{account_id}")
def bill(account_id: str):
    if account_id not in data.DB["crm"]:
        raise HTTPException(404, "unknown account")
    try:
        return {"profile": systems.get_profile(account_id),
                "current": systems.get_bill(account_id, "current"),
                "previous": systems.get_bill(account_id, "previous")}
    except systems.BillingUnavailable:
        return {"profile": systems.get_profile(account_id), "unavailable": True}


@app.post("/api/session")
def start(req: StartReq):
    if req.account_id not in data.DB["crm"]:
        raise HTTPException(404, "unknown account")
    if not os.getenv("GROQ_API_KEY"):
        raise HTTPException(400, "GROQ_API_KEY is not set. Add it to .env and restart the server.")
    cid = uuid.uuid4().hex[:8]
    SESSIONS[cid] = {"account_id": req.account_id, "agent": build_agent(req.account_id, cid), "state": {}}
    return {"conversation_id": cid}


@app.post("/api/chat")
def chat(req: ChatReq):
    s = SESSIONS.get(req.conversation_id)
    if not s:
        raise HTTPException(404, "conversation not found")
    try:
        st = s["agent"].invoke({"messages": [HumanMessage(req.message)]},
                               {"configurable": {"thread_id": req.conversation_id}, "recursion_limit": 30})
    except Exception as e:
        raise HTTPException(502, f"model error: {e}")
    s["state"] = st
    turn = (st.get("outcomes") or [])[st.get("turn_start", 0):]
    return {"reply": st["messages"][-1].content, "intent": st.get("intent"),
            "confidence": st.get("confidence"), "handed_off": bool(st.get("handed_off")),
            "handoff_ticket": st.get("handoff_ticket"), "outcomes": turn,
            "shadow": SETTINGS.rollout_mode == "shadow",
            "guard": (st.get("guard_log") or [])[-1:] }


@app.post("/api/done")
def done(req: DoneReq):
    s = SESSIONS.pop(req.conversation_id, None)
    if not s:
        raise HTTPException(404, "conversation not found")
    st = s["state"]
    return metrics.record_contact(conversation_id=req.conversation_id, account_id=s["account_id"],
                                  intent=st.get("intent", "other"), handed_off=bool(st.get("handed_off")),
                                  customer_said_fixed=req.fixed)


@app.get("/api/ops")
def ops():
    return {
        "approvals": [{"ticket": t, "why": i["why"], "created_at": i["created_at"], **entry_dict(i["entry"])}
                      for t, i in APPROVALS.items.items()],
        "handoffs": list(handoff.HANDOFF_QUEUE.values())[::-1],
        "ledger": [entry_dict(e) for e in LEDGER.entries.values()][::-1],
        "metrics": metrics.report(),
        "settings": {k: getattr(SETTINGS, k) for k in SettingsReq.model_fields},
        "faults": systems.FAULTS,
        "reconcile": reconcile(),
    }


@app.post("/api/approve/{ticket}")
def approve(ticket: str):
    try:
        return entry_dict(APPROVALS.approve(ticket, "supervisor"))
    except KeyError:
        raise HTTPException(404, "no such ticket")


@app.post("/api/reject/{ticket}")
def reject(ticket: str):
    try:
        APPROVALS.reject(ticket, "supervisor")
        return {"ok": True}
    except KeyError:
        raise HTTPException(404, "no such ticket")


@app.post("/api/settings")
def settings(req: SettingsReq):
    for k, v in req.model_dump(exclude_none=True).items():
        setattr(SETTINGS, k, v)
    return {k: getattr(SETTINGS, k) for k in SettingsReq.model_fields}


@app.post("/api/faults")
def faults(req: FaultReq):
    systems.reset_faults()
    if req.mode == "down":
        systems.FAULTS["down"] = True
    elif req.mode == "timeout":
        systems.FAULTS["timeout_after_apply"] = 1
    return systems.FAULTS


@app.post("/api/phone/{account_id}/{intent}")
def phone(account_id: str, intent: str):
    metrics.record_external_contact(account_id, intent, "phone")
    return {"ok": True}


@app.post("/api/reset")
def reset():
    SESSIONS.clear()
    sandbox.reset_all()
    return {"ok": True}
