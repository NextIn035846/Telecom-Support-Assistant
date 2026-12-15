"""Golden set eval (needs GROQ_API_KEY). Reports:
  router accuracy (target >= 95%), dollar figures grounded (target 100%),
  action decision match (target >= 95%), and optionally a policy-correctness rubric via LLM judge (>= 90%).

    python -m evals.run_golden [--judge]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

from langchain_core.messages import HumanMessage, SystemMessage

from app import handoff, sandbox
from app.graph import _models, build_agent

PATH = pathlib.Path(__file__).with_name("golden_set.jsonl")


def action_of(result: dict) -> str:
    if result.get("handed_off"):
        return "handoff"
    outs = result.get("outcomes") or []
    if any(o.get("decision") in ("approved", "needs_approval") for o in outs):
        return "credit"
    if outs:
        return "no_credit"
    return "answer"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge", action="store_true")
    a = ap.parse_args(argv)
    rows = [json.loads(l) for l in PATH.read_text().splitlines() if l.strip()]
    judge = _models()[0] if a.judge else None
    n_route = n_action = n_grounded = n_judge = 0
    for r in rows:
        sandbox.reset_all()
        g = build_agent(r["account"], f"gold-{r['id']}")
        res = g.invoke({"messages": [HumanMessage(r["message"])]},
                       {"configurable": {"thread_id": r["id"]}, "recursion_limit": 30})
        reply = res["messages"][-1].content
        route_ok = res.get("intent") == r["intent"] or (r["action"] == "handoff" and res.get("handed_off") and "intent" not in res)
        act = action_of(res)
        grounded = all(not x["violations"] for x in res.get("guard_log") or [])
        n_route += route_ok
        n_action += act == r["action"]
        n_grounded += grounded
        line = f"{r['id']}: route={res.get('intent')}{'' if route_ok else ' X'} action={act}{'' if act == r['action'] else ' X (want ' + r['action'] + ')'} grounded={grounded}"
        if judge:
            verdict = judge.invoke([SystemMessage(
                "You grade a telecom support reply. Answer PASS if every policy statement is consistent with the "
                "cited policy and the reply is correct and helpful, else FAIL. Reply with one word."),
                HumanMessage(f"Customer: {r['message']}\nReply: {reply}")]).content.strip().upper()
            n_judge += verdict.startswith("PASS")
            line += f" judge={verdict[:4]}"
        print(line)
    k = len(rows)
    print(f"\nrouter accuracy   {n_route}/{k} = {n_route/k:.0%}  (target >= 95%)")
    print(f"action match      {n_action}/{k} = {n_action/k:.0%}  (target >= 95%)")
    print(f"figures grounded  {n_grounded}/{k} = {n_grounded/k:.0%}  (target 100%)")
    if judge:
        print(f"policy rubric     {n_judge}/{k} = {n_judge/k:.0%}  (target >= 90%)")
    sandbox.reset_all()


if __name__ == "__main__":
    sys.exit(main())
