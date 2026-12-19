"""Simulation mode. Everything here goes through the real pipeline: readings -> thermal engine -> Sentinel -> notifications.
All simulated households/readings are flagged is_demo=1 / reading_source='simulated'."""
import numpy as np
from datetime import timedelta
from . import db, thermal, sentinel
DEMO = [  # identifier, area, category, indoor, outside, assist, hidden 'true' cooling rate (1/h) - unknown to the predictor
 ("DEMO-N1", "Northfield", "low", 17.5, -8, 1, 0.22), ("DEMO-N2", "Northfield", "low", 18.5, -8, 0, 0.20),
 ("DEMO-N3", "Northfield", "average", 18.0, -8, 1, 0.11), ("DEMO-R1", "Riverside", "high", 21.0, -3, 0, 0.04), ("DEMO-R2", "Riverside", "average", 19.5, -3, 0, 0.09)]
TRUE_K = {d[0]: d[6] for d in DEMO}; rng = np.random.default_rng()
def _pipeline(c, hid): thermal.run_prediction(c, hid); sentinel.evaluate(c, hid, "new_reading")
def reset(c):
    for t in ["notifications", "incident_updates", "incident_households", "incidents", "assistance_requests", "predictions", "temperature_readings", "events", "households", "meta"]: c.execute(f"DELETE FROM {t}")
    now = db.now(c)
    for ident, area, cat, T, To, assist, _ in DEMO:
        cur = c.execute("INSERT INTO households(household_identifier,area,heat_retention_category,current_indoor_temperature,outside_temperature,precautionary_threshold,additional_assistance_needed,is_demo,created_at,updated_at) VALUES(?,?,?,?,?,16,?,1,?,?)", (ident, area, cat, T, To, assist, db.iso(now), db.iso(now)))
        c.execute("INSERT INTO temperature_readings(household_id,indoor_temperature,outside_temperature,reading_source,recorded_at) VALUES(?,?,?,'simulated',?)", (cur.lastrowid, T, To, db.iso(now)))
        db.event(c, "household_registered", f"{ident} registered (simulated)", cur.lastrowid); c.commit(); _pipeline(c, cur.lastrowid)
    db.set_meta(c, "outage", 0); c.commit()
def start_outage(c):
    now = db.iso(db.now(c)); db.set_meta(c, "outage", 1)
    for h in c.execute("SELECT id FROM households WHERE is_demo=1").fetchall(): c.execute("UPDATE households SET outage_started_at=? WHERE id=?", (now, h["id"]))
    db.event(c, "outage_started", "Simulated power outage started"); c.commit()
    for h in c.execute("SELECT id FROM households WHERE is_demo=1").fetchall(): _pipeline(c, h["id"])
def advance(c, minutes):
    outage = db.get_meta(c, "outage", "0") == "1"
    for _ in range(int(minutes // 30) or 1):
        db.set_meta(c, "sim_offset_min", db.sim_offset(c) + min(30, minutes)); c.commit(); now = db.now(c)
        for h in c.execute("SELECT * FROM households WHERE is_demo=1").fetchall():
            last = c.execute("SELECT indoor_temperature, outside_temperature FROM temperature_readings WHERE household_id=? ORDER BY recorded_at DESC LIMIT 1", (h["id"],)).fetchone()
            dt = min(30, minutes) / 60; To = last["outside_temperature"]
            T = To + (last["indoor_temperature"] - To) * np.exp(-TRUE_K[h["household_identifier"]] * dt) + rng.normal(0, 0.15) if outage else min(21.0, last["indoor_temperature"] + 2.0 * dt)
            c.execute("INSERT INTO temperature_readings(household_id,indoor_temperature,outside_temperature,reading_source,recorded_at) VALUES(?,?,?,'simulated',?)", (h["id"], round(float(T), 2), To, db.iso(now)))
            c.execute("UPDATE households SET current_indoor_temperature=?, updated_at=? WHERE id=?", (round(float(T), 2), db.iso(now), h["id"]))
        c.commit()
        for h in c.execute("SELECT id FROM households WHERE is_demo=1").fetchall(): _pipeline(c, h["id"])
        db.event(c, "simulation_advanced", f"Simulation advanced {min(30, minutes)} min")
    sentinel.community_check(c); sentinel.tick(c)
def restore(c):
    db.set_meta(c, "outage", 0)
    for h in c.execute("SELECT id FROM households WHERE is_demo=1").fetchall(): c.execute("UPDATE households SET outage_started_at=NULL WHERE id=?", (h["id"],))
    db.event(c, "power_restored", "Simulated power restored"); c.commit()
