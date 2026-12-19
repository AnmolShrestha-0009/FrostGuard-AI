"""SQLite schema + helpers. Swap DATABASE_URL for PostgreSQL in production (schema is portable SQL)."""
import sqlite3, os, json
from datetime import datetime, timedelta, timezone
DB_PATH = os.getenv("DATABASE_PATH", "frostguard.db")
SCHEMA = """
CREATE TABLE IF NOT EXISTS households(id INTEGER PRIMARY KEY AUTOINCREMENT, household_identifier TEXT UNIQUE NOT NULL,
 area TEXT, heat_retention_category TEXT NOT NULL, current_indoor_temperature REAL, outside_temperature REAL,
 precautionary_threshold REAL NOT NULL DEFAULT 16, additional_assistance_needed INTEGER NOT NULL DEFAULT 0,
 is_demo INTEGER NOT NULL DEFAULT 0, outage_started_at TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS temperature_readings(id INTEGER PRIMARY KEY AUTOINCREMENT, household_id INTEGER NOT NULL REFERENCES households(id),
 indoor_temperature REAL NOT NULL, outside_temperature REAL, reading_source TEXT NOT NULL CHECK(reading_source IN('manual','simulated','sensor')), recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS predictions(id INTEGER PRIMARY KEY AUTOINCREMENT, household_id INTEGER NOT NULL REFERENCES households(id),
 estimated_crossing_time TEXT, earliest_crossing_time TEXT, latest_crossing_time TEXT, current_temperature REAL, precautionary_threshold REAL,
 priority TEXT, uncertainty_information TEXT, generated_at TEXT);
CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY AUTOINCREMENT, incident_type TEXT, priority TEXT, status TEXT DEFAULT 'open',
 description TEXT, created_at TEXT, updated_at TEXT, acknowledged_at TEXT, assigned_authority TEXT, escalated INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS incident_households(incident_id INTEGER REFERENCES incidents(id), household_id INTEGER REFERENCES households(id), PRIMARY KEY(incident_id, household_id));
CREATE TABLE IF NOT EXISTS incident_updates(id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER, author TEXT, note TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS assistance_requests(id INTEGER PRIMARY KEY AUTOINCREMENT, household_id INTEGER NOT NULL REFERENCES households(id),
 request_description TEXT, status TEXT DEFAULT 'received', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER REFERENCES incidents(id), recipient TEXT, channel TEXT DEFAULT 'email',
 status TEXT DEFAULT 'pending' CHECK(status IN('pending','sent','failed','acknowledged')), subject TEXT, body TEXT, sent_at TEXT, acknowledged_at TEXT,
 retry_count INTEGER DEFAULT 0, last_error TEXT, next_retry_at TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, household_id INTEGER, incident_id INTEGER, detail TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""
def conn():
    c = sqlite3.connect(DB_PATH, check_same_thread=False); c.row_factory = sqlite3.Row; return c
def init():
    c = conn(); c.executescript(SCHEMA); c.commit(); c.close()
def iso(d): return d.astimezone(timezone.utc).isoformat()
def parse(s): return datetime.fromisoformat(s) if s else None
def sim_offset(c):
    r = c.execute("SELECT value FROM meta WHERE key='sim_offset_min'").fetchone(); return float(r["value"]) if r else 0.0
def now(c):
    """Platform clock = real UTC + simulation offset (offset is 0 outside demo mode)."""
    return datetime.now(timezone.utc) + timedelta(minutes=sim_offset(c))
def set_meta(c, k, v): c.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))
def get_meta(c, k, d=None):
    r = c.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone(); return r["value"] if r else d
def event(c, kind, detail, household_id=None, incident_id=None):
    c.execute("INSERT INTO events(kind,household_id,incident_id,detail,created_at) VALUES(?,?,?,?,?)", (kind, household_id, incident_id, detail, iso(now(c))))
def rows(cur): return [dict(r) for r in cur.fetchall()]
