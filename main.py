"""In-app chat simulator + ops console.

Chat commands:
  /done                 end the contact (records it for the resolved-contacts metric)
  /queue                approval queue (one-click) and handoff queue
  /approve APR-0001     one-click approval    /reject APR-0001
  /ledger               action ledger         /reconcile   nightly ledger vs billing check
  /metrics              resolved contacts, credit $/1000 contacts, alerts
  /phone C100 dispute_charge   log a contact on another channel (7-day repeat check)
  /mode shadow|answers_only|live    /writes on|off    /assistant on|off    /limit 10
  /faults down|timeout|ok           simulate billing outage / timeout
  /quit
"""
import json
import uuid

from langchain_core.messages import HumanMessage

from app import data, handoff, metrics, policy_engine, systems
from app.config import SETTINGS
from app.graph import build_agent
from app.ledger import APPROVALS, LEDGER, entry_dict
from app.reconcile import reconcile


def show(x):
    print(json.dumps(x, indent=2, default=str))


def ops(cmd: str) -> bool:
    parts = cmd.split()
    c = parts[0]
    if c == "/queue":
        show({t: {"why": i["why"], **entry_dict(i["entry"])} for t, i in APPROVALS.items.items()})
        show(handoff.HANDOFF_QUEUE)
    elif c in ("/approve", "/reject") and len(parts) == 2:
        try:
            show(entry_dict(APPROVALS.approve(parts[1], "supervisor")) if c == "/approve"
                 else {"rejected": parts[1]} | {"x": APPROVALS.reject(parts[1], "supervisor")["why"]})
        except KeyError:
            print("No such ticket.")
    elif c == "/ledger":
        show([entry_dict(e) for e in LEDGER.entries.values()])
    elif c == "/reconcile":
        v = reconcile()
        print("reconciliation clean" if not v else "\n".join(v))
    elif c == "/metrics":
        show(metrics.report())
    elif c == "/phone" and len(parts) == 3:
        metrics.record_external_contact(parts[1], parts[2], "phone")
        print("phone contact logged")
    elif c == "/mode" and len(parts) == 2:
        SETTINGS.rollout_mode = parts[1]; print("rollout mode:", parts[1])
    elif c == "/writes" and len(parts) == 2:
        SETTINGS.write_tools_enabled = parts[1] == "on"; print("write tools:", parts[1])
    elif c == "/assistant" and len(parts) == 2:
        SETTINGS.assistant_enabled = parts[1] == "on"; print("assistant:", parts[1])
    elif c == "/limit" and len(parts) == 2:
        SETTINGS.auto_limit = float(parts[1]); print("automatic limit:", SETTINGS.auto_limit)
    elif c == "/faults" and len(parts) == 2:
        systems.reset_faults()
        if parts[1] == "down":
            systems.FAULTS["down"] = True
        elif parts[1] == "timeout":
            systems.FAULTS["timeout_after_apply"] = 1
        print("faults:", systems.FAULTS)
    else:
        return False
    return True


def main():
    print(__doc__)
    while True:
        acct = input("\nSign in as customer (C100 / C200 / C300, or /quit): ").strip()
        if acct == "/quit":
            break
        if acct.startswith("/"):
            ops(acct) or print("unknown command")
            continue
        if acct not in data.DB["crm"]:
            print("Unknown account."); continue
        conv = str(uuid.uuid4())[:8]
        agent = build_agent(acct, conv)        # the account comes from the login, not from chat
        cfg = {"configurable": {"thread_id": conv}, "recursion_limit": 30}
        print(f"[conversation {conv}] You're chatting with an AI assistant. Ask for a person any time.")
        state = {}
        while True:
            text = input("you> ").strip()
            if not text:
                continue
            if text == "/quit":
                show(metrics.report()); return
            if text == "/done":
                fixed = input("Did the customer say the problem was fixed? (y/n) ").lower().startswith("y")
                show(metrics.record_contact(conversation_id=conv, account_id=acct,
                                            intent=state.get("intent", "other"),
                                            handed_off=bool(state.get("handed_off")), customer_said_fixed=fixed))
                break
            if text.startswith("/"):
                ops(text) or print("unknown command")
                continue
            state = agent.invoke({"messages": [HumanMessage(text)]}, cfg)
            tag = "[SHADOW DRAFT - human agent handles this contact] " if SETTINGS.rollout_mode == "shadow" else ""
            print(f"  (route={state.get('intent')} conf={state.get('confidence', 0):.2f}"
                  f"{' HANDED OFF' if state.get('handed_off') else ''})")
            print("assistant>", tag + state["messages"][-1].content)
    show(metrics.report())


if __name__ == "__main__":
    main()
