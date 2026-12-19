"""Sentinel Agent as a LangGraph workflow:  observe -> evaluate -> decide -> (act) -> monitor.
Each node is a small, explainable step. 'act' only runs when 'decide' found something to do."""
from typing import TypedDict, Optional
from langgraph.graph import StateGraph, START, END
from . import db, sentinel, notifications

class SentinelState(TypedDict, total=False):
    scope: Optional[int]   # one household id, or None = everyone
    snap: list; assess: list; actions: list; summary: str

def observe(s, config):
    c = config["configurable"]["c"]; ids = [s["scope"]] if s.get("scope") else [r["id"] for r in c.execute("SELECT id FROM households")]
    snap = []
    for hid in ids:
        h = c.execute("SELECT * FROM households WHERE id=?", (hid,)).fetchone()
        last = c.execute("SELECT recorded_at, indoor_temperature FROM temperature_readings WHERE household_id=? ORDER BY recorded_at DESC LIMIT 1", (hid,)).fetchone()
        p = sentinel.latest_pred(c, hid); inc = sentinel._open_incident(c, hid)
        snap.append(dict(hid=hid, ident=h["household_identifier"], temp=last["indoor_temperature"] if last else None,
                         age=(db.now(c) - db.parse(last["recorded_at"])).total_seconds() / 60 if last else None,
                         threshold=h["precautionary_threshold"], est=p["estimated_crossing_time"] if p else None,
                         stored=p["priority"] if p else None, inc=inc["priority"] if inc else None))
    return {"snap": snap}

def evaluate(s, config):
    c = config["configurable"]["c"]; out = []
    for x in s["snap"]:
        reached = x["temp"] is not None and x["temp"] <= x["threshold"]
        pri, why = sentinel.classify(c, x["hid"], x["est"], x["temp"], x["age"], reached); out.append({**x, "pri": pri, "why": why})
    return {"assess": out}

def decide(s, config):
    acts = []
    for x in s["assess"]:
        need_inc = x["pri"] in ("urgent", "high") and (x["inc"] is None or sentinel.rank(x["pri"]) > sentinel.rank(x["inc"]))
        if need_inc or x["pri"] != x["stored"]: acts.append(dict(hid=x["hid"], pri=x["pri"], why="; ".join(x["why"])))
    return {"actions": acts}

def route(s): return "act" if s["actions"] else "monitor"

def act(s, config):
    c = config["configurable"]["c"]
    for a in s["actions"]: sentinel.evaluate(c, a["hid"], "agent")   # open/escalate incident, send/record notification
    sentinel.community_check(c); return {}

def monitor(s, config):
    c = config["configurable"]["c"]; notifications.retry_due(c); sentinel.reminders(c)
    db.set_meta(c, "last_cycle", db.iso(db.now(c))); c.commit()
    return {"summary": f"checked {len(s['snap'])} household(s), {len(s['actions'])} action(s)"}

_g = StateGraph(SentinelState)
for n, f in [("observe", observe), ("evaluate", evaluate), ("decide", decide), ("act", act), ("monitor", monitor)]: _g.add_node(n, f)
_g.add_edge(START, "observe"); _g.add_edge("observe", "evaluate"); _g.add_edge("evaluate", "decide")
_g.add_conditional_edges("decide", route, {"act": "act", "monitor": "monitor"}); _g.add_edge("act", "monitor"); _g.add_edge("monitor", END)
GRAPH = _g.compile()

def run_cycle(c, hid=None):
    return GRAPH.invoke({"scope": hid}, config={"configurable": {"c": c}})
