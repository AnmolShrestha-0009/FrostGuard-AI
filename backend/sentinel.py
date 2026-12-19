"""Sentinel Agent: Observe -> Evaluate -> Decide -> Act -> Monitor again. Rule-based and explainable.
Sentinel never declares a medical emergency and never claims emergency services were dispatched; humans decide."""
import json, os
from datetime import timedelta
from . import db, notifications
CFG = dict(stale_minutes=int(os.getenv("STALE_MINUTES", "90")), urgent_hours=1.5, high_hours=4.0, monitor_hours=12.0,
           vulnerable_bump=1, help_request_min_level="high", escalate_unacked_minutes=int(os.getenv("ESCALATE_MINUTES", "30")),
           community_min_households=3)
LEVELS = ["low", "monitor", "high", "urgent"]   # 'unknown' handled separately
LABEL = {"urgent": "Urgent attention recommended", "high": "Prompt follow-up recommended", "monitor": "Monitor conditions",
         "low": "Lower current concern", "unknown": "Unknown / no recent reading"}
def rank(p): return LEVELS.index(p) if p in LEVELS else -1

def classify(c, hid, est_iso, current, age_min, reached):
    """Priority from several factors, never one alone. Returns (priority, [reasons])."""
    h = c.execute("SELECT * FROM households WHERE id=?", (hid,)).fetchone(); why = []
    open_req = c.execute("SELECT 1 FROM assistance_requests WHERE household_id=? AND status NOT IN('resolved','closed')", (hid,)).fetchone()
    if age_min is None or age_min > CFG["stale_minutes"]:
        why.append(f"No reading in the last {CFG['stale_minutes']} min - data outdated, not treated as safe")
        if open_req: why.append("Household has an open assistance request")
        return ("high" if open_req else "unknown"), why
    if reached: lvl = 3; why.append(f"Indoor temperature {current:.1f}C is at/below threshold {h['precautionary_threshold']:.1f}C")
    elif est_iso is None: lvl = 0; why.append("No threshold crossing estimated within 48 h")
    else:
        hrs = (db.parse(est_iso) - db.now(c)).total_seconds() / 3600
        lvl = 3 if hrs <= CFG["urgent_hours"] else 2 if hrs <= CFG["high_hours"] else 1 if hrs <= CFG["monitor_hours"] else 0
        why.append(f"Estimated ~{max(hrs, 0):.1f} h until threshold")
    if h["additional_assistance_needed"] and lvl >= 1: lvl = min(3, lvl + CFG["vulnerable_bump"]); why.append("Household reported additional assistance needs (+1 level)")
    if open_req and lvl < rank(CFG["help_request_min_level"]): lvl = rank(CFG["help_request_min_level"]); why.append("Resident requested assistance (minimum High)")
    return LEVELS[lvl], why

def latest_pred(c, hid): return c.execute("SELECT * FROM predictions WHERE household_id=? ORDER BY id DESC LIMIT 1", (hid,)).fetchone()

def _open_incident(c, hid):
    return c.execute("SELECT i.* FROM incidents i JOIN incident_households ih ON ih.incident_id=i.id WHERE ih.household_id=? AND i.incident_type='household_risk' AND i.status NOT IN('resolved','closed')", (hid,)).fetchone()

def evaluate(c, hid, trigger="scheduled"):
    """Observe + Evaluate + Decide + Act for one household."""
    h = c.execute("SELECT * FROM households WHERE id=?", (hid,)).fetchone(); p = latest_pred(c, hid)
    last = c.execute("SELECT recorded_at, indoor_temperature FROM temperature_readings WHERE household_id=? ORDER BY recorded_at DESC LIMIT 1", (hid,)).fetchone()
    age = (db.now(c) - db.parse(last["recorded_at"])).total_seconds() / 60 if last else None
    reached = bool(last and last["indoor_temperature"] <= h["precautionary_threshold"])
    pri, why = classify(c, hid, p["estimated_crossing_time"] if p else None, last["indoor_temperature"] if last else None, age, reached)
    if p and p["priority"] != pri:
        db.event(c, "priority_changed", f"{p['priority']} -> {pri}: {'; '.join(why)}", hid)
    c.execute("UPDATE predictions SET priority=? WHERE id=?", (pri, p["id"])) if p else None
    inc = _open_incident(c, hid)
    if pri in ("urgent", "high"):
        desc = f"{h['household_identifier']} ({h['area']}): {LABEL[pri]}. " + "; ".join(why) + ". Human review required."
        if not inc:
            cur = c.execute("INSERT INTO incidents(incident_type,priority,status,description,created_at,updated_at) VALUES('household_risk',?,'open',?,?,?)", (pri, desc, db.iso(db.now(c)), db.iso(db.now(c))))
            iid = cur.lastrowid; c.execute("INSERT INTO incident_households VALUES(?,?)", (iid, hid))
            db.event(c, "incident_created", f"Incident #{iid} created ({pri})", hid, iid)
            if pri == "urgent": notifications.create_and_send(c, iid, f"[FrostGuard] URGENT review: {h['household_identifier']}", desc + "\n\nAcknowledge in FrostGuard Command. This email is a prototype channel, not a guaranteed alert.")
        elif rank(pri) > rank(inc["priority"]):   # meaningful escalation only - no duplicate emails for minor changes
            c.execute("UPDATE incidents SET priority=?, description=?, updated_at=? WHERE id=?", (pri, desc, db.iso(db.now(c)), inc["id"]))
            db.event(c, "incident_escalated", f"Incident #{inc['id']} raised to {pri}", hid, inc["id"])
            if pri == "urgent": notifications.create_and_send(c, inc["id"], f"[FrostGuard] Escalation: {h['household_identifier']}", desc)
        else:
            c.execute("UPDATE incidents SET description=?, updated_at=? WHERE id=?", (desc, db.iso(db.now(c)), inc["id"]))
    elif inc and pri in ("low", "monitor"):
        db.event(c, "household_improved", f"{h['household_identifier']} now '{pri}'; incident #{inc['id']} stays open until a human closes it", hid, inc["id"])
    c.commit(); return pri, why

def on_assistance_request(c, hid, req_id):
    """Event: resident submitted an assistance request. Re-evaluate, then make sure authorities are told."""
    h = c.execute("SELECT * FROM households WHERE id=?", (hid,)).fetchone()
    db.event(c, "assistance_request_received", f"Assistance request #{req_id} from {h['household_identifier']}", hid)
    evaluate(c, hid, "assistance_request"); inc = _open_incident(c, hid)
    if inc:
        c.execute("UPDATE incidents SET description=description||' | Resident requested assistance.', updated_at=? WHERE id=?", (db.iso(db.now(c)), inc["id"]))
        notifications.create_and_send(c, inc["id"], f"[FrostGuard] Assistance request: {h['household_identifier']}", f"Resident at {h['household_identifier']} ({h['area']}) requested assistance (request #{req_id}). Please review. No help has been dispatched by FrostGuard.")
    c.commit()

def community_check(c):
    rows_ = c.execute("""SELECT h.area, GROUP_CONCAT(h.id) ids, COUNT(*) n FROM households h JOIN predictions p ON p.id=(SELECT MAX(id) FROM predictions WHERE household_id=h.id)
        WHERE p.priority IN('urgent','high') AND h.area IS NOT NULL GROUP BY h.area HAVING n>=?""", (CFG["community_min_households"],)).fetchall()
    for r in rows_:
        if c.execute("SELECT 1 FROM incidents WHERE incident_type='community_pattern' AND description LIKE ? AND status NOT IN('resolved','closed')", (f"%{r['area']}%",)).fetchone(): continue
        cur = c.execute("INSERT INTO incidents(incident_type,priority,status,description,created_at,updated_at) VALUES('community_pattern','urgent','open',?,?,?)",
                        (f"{r['n']} households in {r['area']} show similar deterioration.", db.iso(db.now(c)), db.iso(db.now(c))))
        for i in r["ids"].split(","): c.execute("INSERT INTO incident_households VALUES(?,?)", (cur.lastrowid, int(i)))
        db.event(c, "community_incident_created", f"Community incident #{cur.lastrowid} in {r['area']}", None, cur.lastrowid)
        notifications.create_and_send(c, cur.lastrowid, f"[FrostGuard] Community pattern: {r['area']}", f"{r['n']} households in {r['area']} are high/urgent. Human review recommended.")
    c.commit()

def reminders(c):
    cutoff = db.iso(db.now(c) - timedelta(minutes=CFG["escalate_unacked_minutes"]))
    for i in c.execute("SELECT * FROM incidents WHERE status='open' AND acknowledged_at IS NULL AND escalated=0 AND priority='urgent' AND created_at<=?", (cutoff,)).fetchall():
        c.execute("UPDATE incidents SET escalated=1, updated_at=? WHERE id=?", (db.iso(db.now(c)), i["id"]))
        db.event(c, "ack_reminder", f"Incident #{i['id']} unacknowledged for {CFG['escalate_unacked_minutes']}+ min - reminder sent", None, i["id"])
        notifications.create_and_send(c, i["id"], f"[FrostGuard] REMINDER unacknowledged incident #{i['id']}", i["description"])
    c.commit()

def tick(c):
    """Scheduled monitoring pass = one run of the LangGraph Sentinel workflow (see agent.py)."""
    from .agent import run_cycle; return run_cycle(c)
