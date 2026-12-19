"""LLM Assistance Engine as a LangGraph workflow:
 safety_rules -> (stop if a rule fired) -> retrieve (verified KB) -> household_facts (stored prediction) -> generate (Groq) -> guard.
Safety rules win over generated text. The guard blocks invented phone numbers and 'help is on the way' claims.
No GROQ_API_KEY = clearly labelled rule-based demo mode."""
import os, re
from typing import TypedDict, Optional
from langgraph.graph import StateGraph, START, END
EMERGENCY = os.getenv("LOCAL_EMERGENCY_NUMBER")  # set by the operator; never invented by the model
CALL = f"call {EMERGENCY}" if EMERGENCY else "contact your local emergency services"
# DEMO KNOWLEDGE BASE - replace with content verified by your emergency-management authority.
KB = [
 dict(id="warm", kw="warm cold stay outage heat blanket layers room", text="Stay in one smaller room, close doors, wear layers and a hat, use blankets, keep dry, eat and drink regularly, and avoid alcohol."),
 dict(id="hypo", kw="hypothermia shiver confusion drowsy symptoms signs", text="Warning signs of hypothermia include intense shivering, slurred speech, confusion, drowsiness and clumsiness. If someone shows these signs, " + CALL + "; move them somewhere warmer and replace wet clothes while waiting."),
 dict(id="co", kw="carbon monoxide co detector heater stove charcoal", text="Never use charcoal grills, camp stoves or gas ovens to heat a home. Fuel-burning heaters need ventilation and a working carbon monoxide alarm."),
 dict(id="pipes", kw="pipes frozen freeze water burst", text="If pipes freeze, keep taps slightly open, open cabinet doors under sinks, and warm pipes gently. Do not use open flame. If a pipe bursts, turn off the main water valve."),
 dict(id="help", kw="help shelter assistance emergency contact", text="FrostGuard has no verified shelter or hotline list loaded. Please contact your local emergency authorities for shelter information."),
]
RULES = [
 (re.compile(r"generator.*(indoor|inside|garage|basement|house)|(indoor|inside|garage).*generator|charcoal|grill.*(inside|indoor)|(camp )?stove.*heat", re.I),
  "DANGER: Fuel-burning generators, charcoal grills and camp stoves can fill a home with carbon monoxide, which can kill quickly. Move away from the source into fresh air now. If anyone feels dizzy, sick, has a headache or is confused, " + CALL + " immediately. Never run a generator indoors or in an attached garage."),
 (re.compile(r"can'?t (feel|wake)|unconscious|not breathing|won'?t wake|chest pain", re.I), "This may be a medical emergency. " + CALL + " now."),
]
HELP_RE = re.compile(r"\b(need help|send help|request help|get help|emergency assistance|please help)\b", re.I)
TIME_RE = re.compile(r"how (much )?time|how long|time (do i have )?left|when.*(cold|threshold)|my home|my house|am i (safe|ok)", re.I)
BAD_CLAIM = re.compile(r"dispatch|on (its|the) way|help is coming|we('ve| have) sent (help|someone)", re.I)
PHONE = re.compile(r"\+?\d[\d\s\-().]{4,}\d")

class A(TypedDict, total=False):
    question: str; hid: Optional[int]; done: bool; answer: str; mode: str; urgent: bool; offer_help: bool; sources: list; facts: list

def safety_rules(s, config):
    for rx, msg in RULES:
        if rx.search(s["question"]): return dict(done=True, answer=msg, urgent=True, offer_help=True, mode="safety-rule", sources=["safety rule"])
    return dict(done=False, sources=[], facts=[], urgent=False, offer_help=bool(HELP_RE.search(s["question"])))
def after_rules(s): return END if s["done"] else "retrieve"

def retrieve(s, config):
    words = set(re.findall(r"[a-z]+", s["question"].lower()))
    docs = [d for d in sorted(KB, key=lambda d: -len(words & set(d["kw"].split())))[:2] if words & set(d["kw"].split())]
    return dict(facts=s["facts"] + [d["text"] for d in docs], sources=s["sources"] + [d["id"] for d in docs])

def household_facts(s, config):
    c = config["configurable"]["c"]; hid = s.get("hid")
    if not hid or not TIME_RE.search(s["question"]): return {}
    p = c.execute("SELECT * FROM predictions WHERE household_id=? ORDER BY id DESC LIMIT 1", (hid,)).fetchone()   # stored prediction only; never recomputed
    if not p: f = "No recent reading for this home yet; ask the resident to enter the indoor temperature."
    elif p["priority"] == "unknown": f = "The latest reading is outdated, so no time estimate can be given. Ask for a new reading."
    elif p["current_temperature"] <= p["precautionary_threshold"]: f = f"The last reading ({p['current_temperature']:.1f}C) is already at or below the {p['precautionary_threshold']:.0f}C threshold."
    elif not p["estimated_crossing_time"]: f = f"Last reading {p['current_temperature']:.1f}C. No crossing of the {p['precautionary_threshold']:.0f}C threshold is estimated soon (estimate only)."
    else:
        import json; u = json.loads(p["uncertainty_information"] or "{}")
        f = f"Latest FrostGuard estimate for the {p['precautionary_threshold']:.0f}C threshold: {u.get('plain', 'see range')} This is an estimate only (confidence: {u.get('confidence', 'unknown')})."
    urgent = bool(p and p["priority"] in ("urgent", "high"))
    return dict(facts=s["facts"] + [f], sources=s["sources"] + ["latest stored prediction"], urgent=urgent, offer_help=s["offer_help"] or urgent)

def _grounded(s):
    t = " ".join(s["facts"]) or "I do not have verified information on that. Please contact your local emergency authorities."
    return t + (" I can send a help request to local authorities; they will review it, and I cannot promise help is on the way." if s["offer_help"] else "")

def generate(s, config):
    key = os.getenv("GROQ_API_KEY"); base = _grounded(s)
    if not key: return dict(answer=base, mode="demo rule-based (no GROQ_API_KEY set)")
    try:
        from groq import Groq
        model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
        r = Groq(api_key=key).chat.completions.create(model=model, max_tokens=300, temperature=0.2, messages=[
            {"role": "system", "content": "You are FrostGuard, a calm winter-safety assistant. Reply in 2-4 short plain sentences using ONLY the facts provided. Never invent phone numbers, shelters, medical advice or official instructions. If facts are missing, say so and refer to local emergency authorities. Never say help has been dispatched or is on the way."},
            {"role": "user", "content": f"Question: {s['question']}\nFacts: {' '.join(s['facts']) or 'none'}"}])
        return dict(answer=r.choices[0].message.content.strip(), mode=f"groq:{model}")
    except Exception: return dict(answer=base, mode="fallback (Groq unavailable)")

def guard(s, config):
    a = s["answer"]; bad_phone = any(re.sub(r"\D", "", m) != re.sub(r"\D", "", EMERGENCY or "x") for m in PHONE.findall(a) if len(re.sub(r"\D", "", m)) >= 5)
    if s["mode"].startswith("groq") and (BAD_CLAIM.search(a) or bad_phone): return dict(answer=_grounded(s), mode=s["mode"] + " (blocked by safety guard)")
    return {}

_g = StateGraph(A)
for n, f in [("safety_rules", safety_rules), ("retrieve", retrieve), ("household_facts", household_facts), ("generate", generate), ("guard", guard)]: _g.add_node(n, f)
_g.add_edge(START, "safety_rules"); _g.add_conditional_edges("safety_rules", after_rules, {END: END, "retrieve": "retrieve"})
_g.add_edge("retrieve", "household_facts"); _g.add_edge("household_facts", "generate"); _g.add_edge("generate", "guard"); _g.add_edge("guard", END)
GRAPH = _g.compile()

def chat(c, question, hid=None):
    r = GRAPH.invoke({"question": question, "hid": hid}, config={"configurable": {"c": c}})
    return dict(answer=r["answer"], mode=r["mode"], urgent=r.get("urgent", False), offer_help=r.get("offer_help", False), sources=r.get("sources", []))
