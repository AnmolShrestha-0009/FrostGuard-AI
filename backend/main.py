"""FrostGuard API. Run: uvicorn backend.main:app --reload   (docs at /docs)"""
import os, json, asyncio, secrets
from contextlib import asynccontextmanager
from typing import Optional, Literal
from fastapi import FastAPI, HTTPException, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from . import db, thermal, sentinel, assistant, notifications, sim, agent
TOKENS = {}   # demo in-memory sessions: token -> {role, household_id}
Temp = Field(..., ge=-40, le=50, description="degrees Celsius")

@asynccontextmanager
async def lifespan(app):
    db.init(); c = db.conn()
    if not c.execute("SELECT 1 FROM households").fetchone() and os.getenv("SEED_DEMO", "1") == "1": sim.reset(c)
    c.close()
    async def loop():
        while True:
            await asyncio.sleep(int(os.getenv("TICK_SECONDS", "60")))
            try: c = db.conn(); sentinel.tick(c); c.close()
            except Exception as e: print("sentinel tick failed:", e)
    t = asyncio.create_task(loop()); yield; t.cancel()
app = FastAPI(title="FrostGuard", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS", "*").split(","), allow_methods=["*"], allow_headers=["*"])
def get_db():
    c = db.conn()
    try: yield c
    finally: c.close()
def user(authorization: Optional[str] = Header(None)):
    s = TOKENS.get((authorization or "").replace("Bearer ", ""))
    if not s: raise HTTPException(401, "Please sign in.")
    return s
def authority(u=Depends(user)):
    if u["role"] != "authority": raise HTTPException(403, "Authority access only.")
    return u
def own(u, hid):
    if u["role"] != "authority" and u.get("household_id") != hid: raise HTTPException(403, "You can only access your own household.")

class Login(BaseModel): role: Literal["resident", "authority"]; password: Optional[str] = None; household_identifier: Optional[str] = None
@app.post("/api/auth/login")
def login(b: Login, c=Depends(get_db)):
    if b.role == "authority":
        if b.password != os.getenv("AUTHORITY_PASSWORD", "frostguard-demo"): raise HTTPException(401, "Wrong password.")
        s = dict(role="authority")
    else:
        h = c.execute("SELECT id FROM households WHERE household_identifier=?", (b.household_identifier,)).fetchone()
        if not h: raise HTTPException(404, "Household not found. Register first.")
        s = dict(role="resident", household_id=h["id"])
    t = secrets.token_hex(16); TOKENS[t] = s; return dict(token=t, **s)

class HouseholdIn(BaseModel):
    household_identifier: str = Field(..., min_length=2, max_length=60); area: Optional[str] = None
    heat_retention_category: Literal["low", "average", "high"]; current_indoor_temperature: float = Temp
    outside_temperature: Optional[float] = Field(None, ge=-60, le=50); precautionary_threshold: float = Field(16, ge=5, le=25)
    additional_assistance_needed: bool = False
def ingest(c, hid, temp, outside, source):
    c.execute("INSERT INTO temperature_readings(household_id,indoor_temperature,outside_temperature,reading_source,recorded_at) VALUES(?,?,?,?,?)", (hid, temp, outside, source, db.iso(db.now(c))))
    c.execute("UPDATE households SET current_indoor_temperature=?, outside_temperature=COALESCE(?,outside_temperature), updated_at=? WHERE id=?", (temp, outside, db.iso(db.now(c)), hid))
    db.event(c, "reading_updated", f"{temp:.1f}C ({source})", hid); c.commit()
    p = thermal.run_prediction(c, hid)            # Resident -> Prediction Engine
    agent.run_cycle(c, hid)                      # Prediction Engine -> Sentinel (LangGraph)
    return p
@app.post("/api/households", status_code=201)
def create_household(b: HouseholdIn, c=Depends(get_db)):
    if c.execute("SELECT 1 FROM households WHERE household_identifier=?", (b.household_identifier,)).fetchone(): raise HTTPException(409, "This household is already registered.")
    now = db.iso(db.now(c))
    cur = c.execute("INSERT INTO households(household_identifier,area,heat_retention_category,current_indoor_temperature,outside_temperature,precautionary_threshold,additional_assistance_needed,outage_started_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (b.household_identifier, b.area, b.heat_retention_category, b.current_indoor_temperature, b.outside_temperature, b.precautionary_threshold, int(b.additional_assistance_needed), now, now, now))
    db.event(c, "household_registered", b.household_identifier, cur.lastrowid); c.commit()
    ingest(c, cur.lastrowid, b.current_indoor_temperature, b.outside_temperature, "manual")
    t = secrets.token_hex(16); TOKENS[t] = dict(role="resident", household_id=cur.lastrowid); return dict(id=cur.lastrowid, token=t)
@app.get("/api/households")
def list_households(u=Depends(authority), c=Depends(get_db)):
    return db.rows(c.execute("""SELECT h.*, p.estimated_crossing_time, p.priority, p.generated_at FROM households h LEFT JOIN predictions p ON p.id=(SELECT MAX(id) FROM predictions WHERE household_id=h.id)"""))
@app.get("/api/households/{hid}")
def get_household(hid: int, u=Depends(user), c=Depends(get_db)):
    own(u, hid); h = c.execute("SELECT * FROM households WHERE id=?", (hid,)).fetchone()
    if not h: raise HTTPException(404, "Household not found.")
    return dict(h)
@app.put("/api/households/{hid}")
def update_household(hid: int, b: HouseholdIn, u=Depends(user), c=Depends(get_db)):
    own(u, hid); c.execute("UPDATE households SET area=?, heat_retention_category=?, precautionary_threshold=?, additional_assistance_needed=?, updated_at=? WHERE id=?", (b.area, b.heat_retention_category, b.precautionary_threshold, int(b.additional_assistance_needed), db.iso(db.now(c)), hid)); c.commit()
    thermal.run_prediction(c, hid); sentinel.evaluate(c, hid); return {"ok": True}
class ReadingIn(BaseModel): indoor_temperature: float = Temp; outside_temperature: Optional[float] = None; reading_source: Literal["manual", "sensor"] = "manual"
@app.post("/api/households/{hid}/readings")
def add_reading(hid: int, b: ReadingIn, u=Depends(user), c=Depends(get_db)):
    own(u, hid); p = ingest(c, hid, b.indoor_temperature, b.outside_temperature, b.reading_source); return dict(p) if p else {}
@app.get("/api/households/{hid}/readings")
def readings(hid: int, u=Depends(user), c=Depends(get_db)): own(u, hid); return db.rows(c.execute("SELECT * FROM temperature_readings WHERE household_id=? ORDER BY recorded_at", (hid,)))
@app.post("/api/households/{hid}/predict")
def predict(hid: int, u=Depends(user), c=Depends(get_db)):
    own(u, hid); p = thermal.run_prediction(c, hid)
    if not p: raise HTTPException(422, "No readings yet - cannot generate a prediction.")
    sentinel.evaluate(c, hid); return dict(p)
@app.get("/api/households/{hid}/predictions/latest")
def pred_latest(hid: int, u=Depends(user), c=Depends(get_db)):
    own(u, hid); p = sentinel.latest_pred(c, hid)
    if not p: raise HTTPException(404, "No prediction yet.")
    return dict(p)
@app.get("/api/households/{hid}/predictions/history")
def pred_hist(hid: int, u=Depends(authority), c=Depends(get_db)): return db.rows(c.execute("SELECT * FROM predictions WHERE household_id=? ORDER BY id", (hid,)))

class ChatIn(BaseModel): question: str = Field(..., min_length=2, max_length=500); household_id: Optional[int] = None
@app.post("/api/assistant/chat")
def chat(b: ChatIn, u=Depends(user), c=Depends(get_db)):
    hid = b.household_id if u["role"] == "authority" else u["household_id"]; return assistant.chat(c, b.question, hid)
class HelpIn(BaseModel): household_id: Optional[int] = None; description: str = Field("Resident requested assistance.", max_length=500)
@app.post("/api/assistant/assistance-request", status_code=201)
def help_request(b: HelpIn, u=Depends(user), c=Depends(get_db)):
    hid = b.household_id if u["role"] == "authority" else u["household_id"]
    dup = c.execute("SELECT id FROM assistance_requests WHERE household_id=? AND status NOT IN('resolved','closed')", (hid,)).fetchone()
    if dup: return dict(id=dup["id"], duplicate=True, message="You already have an open request. Authorities have been notified; this does not mean help is on the way.")
    cur = c.execute("INSERT INTO assistance_requests(household_id,request_description,status,created_at,updated_at) VALUES(?,?, 'received',?,?)", (hid, b.description, db.iso(db.now(c)), db.iso(db.now(c)))); c.commit()
    sentinel.on_assistance_request(c, hid, cur.lastrowid); agent.run_cycle(c, hid)   # Assistant -> Sentinel (LangGraph)
    return dict(id=cur.lastrowid, duplicate=False, message="Your request was recorded and sent to local authorities for review. We cannot confirm that help has been dispatched.")
@app.get("/api/assistant/assistance-request/{hid}")
def my_requests(hid: int, u=Depends(user), c=Depends(get_db)): own(u, hid); return db.rows(c.execute("SELECT * FROM assistance_requests WHERE household_id=? ORDER BY id DESC", (hid,)))

@app.get("/api/sentinel/status")
def s_status(u=Depends(authority), c=Depends(get_db)):
    pr = db.rows(c.execute("SELECT p.priority, COUNT(*) n FROM predictions p WHERE p.id IN(SELECT MAX(id) FROM predictions GROUP BY household_id) GROUP BY p.priority"))
    return dict(config=sentinel.CFG, priorities={r["priority"]: r["n"] for r in pr}, active_incidents=c.execute("SELECT COUNT(*) FROM incidents WHERE status NOT IN('resolved','closed')").fetchone()[0],
                pending_ack=c.execute("SELECT COUNT(*) FROM incidents WHERE acknowledged_at IS NULL AND status NOT IN('resolved','closed')").fetchone()[0], clock=db.iso(db.now(c)))
@app.get("/api/sentinel/activity")
def s_activity(limit: int = 50, u=Depends(authority), c=Depends(get_db)): return db.rows(c.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)))
@app.post("/api/sentinel/evaluate")
def s_eval(u=Depends(authority), c=Depends(get_db)): sentinel.tick(c); return {"ok": True}

@app.get("/api/incidents")
def incidents(u=Depends(authority), c=Depends(get_db)):
    out = []
    for i in c.execute("SELECT * FROM incidents ORDER BY id DESC").fetchall():
        d = dict(i); d["households"] = [r[0] for r in c.execute("SELECT h.household_identifier FROM incident_households ih JOIN households h ON h.id=ih.household_id WHERE ih.incident_id=?", (i["id"],))]
        n = c.execute("SELECT status FROM notifications WHERE incident_id=? ORDER BY id DESC LIMIT 1", (i["id"],)).fetchone(); d["notification_status"] = n["status"] if n else None; out.append(d)
    return out
@app.get("/api/incidents/{iid}")
def incident(iid: int, u=Depends(authority), c=Depends(get_db)):
    i = c.execute("SELECT * FROM incidents WHERE id=?", (iid,)).fetchone()
    if not i: raise HTTPException(404, "Incident not found.")
    return dict(incident=dict(i), updates=db.rows(c.execute("SELECT * FROM incident_updates WHERE incident_id=?", (iid,))), notifications=db.rows(c.execute("SELECT * FROM notifications WHERE incident_id=?", (iid,))))
@app.post("/api/incidents/{iid}/acknowledge")
def ack(iid: int, u=Depends(authority), c=Depends(get_db)):
    now = db.iso(db.now(c)); c.execute("UPDATE incidents SET acknowledged_at=COALESCE(acknowledged_at,?), status=CASE WHEN status='open' THEN 'acknowledged' ELSE status END, updated_at=? WHERE id=?", (now, now, iid))
    c.execute("UPDATE notifications SET status='acknowledged', acknowledged_at=? WHERE incident_id=? AND status='sent'", (now, iid)); db.event(c, "notification_acknowledged", f"Incident #{iid} acknowledged", None, iid); c.commit(); return {"ok": True}
class StatusIn(BaseModel): status: Literal["open", "acknowledged", "assigned", "resolved", "closed"]; assigned_authority: Optional[str] = None; note: Optional[str] = None
@app.put("/api/incidents/{iid}/status")
def inc_status(iid: int, b: StatusIn, u=Depends(authority), c=Depends(get_db)):
    now = db.iso(db.now(c)); c.execute("UPDATE incidents SET status=?, assigned_authority=COALESCE(?,assigned_authority), updated_at=? WHERE id=?", (b.status, b.assigned_authority, now, iid))
    if b.note: c.execute("INSERT INTO incident_updates(incident_id,author,note,created_at) VALUES(?, 'authority',?,?)", (iid, b.note, now))
    db.event(c, "incident_status", f"Incident #{iid} -> {b.status}", None, iid); c.commit(); return {"ok": True}
@app.get("/api/notifications")
def notifs(u=Depends(authority), c=Depends(get_db)): return db.rows(c.execute("SELECT * FROM notifications ORDER BY id DESC"))
@app.post("/api/notifications/{nid}/retry")
def retry(nid: int, u=Depends(authority), c=Depends(get_db)): notifications.attempt(c, nid); return dict(c.execute("SELECT status,last_error,retry_count FROM notifications WHERE id=?", (nid,)).fetchone())

@app.post("/api/sim/{action}")
def sim_action(action: Literal["start", "advance30", "advance60", "restore", "reset"], u=Depends(authority), c=Depends(get_db)):
    {"start": lambda: sim.start_outage(c), "advance30": lambda: sim.advance(c, 30), "advance60": lambda: sim.advance(c, 60), "restore": lambda: sim.restore(c), "reset": lambda: sim.reset(c)}[action](); return {"ok": True}
