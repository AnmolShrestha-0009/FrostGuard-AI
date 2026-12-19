"""Email notification service. Never reports 'sent' unless the SMTP server accepted the message."""
import smtplib, os, ssl
from email.message import EmailMessage
from datetime import timedelta
from . import db
MAX_RETRIES = int(os.getenv("NOTIFY_MAX_RETRIES", "5")); BACKOFF_MIN = int(os.getenv("NOTIFY_BACKOFF_MIN", "5"))
def _send(to, subject, body):
    host = os.getenv("SMTP_HOST")
    if not host: raise RuntimeError("SMTP not configured (set SMTP_HOST) - message NOT sent")
    m = EmailMessage(); m["From"] = os.getenv("SMTP_FROM", "frostguard@localhost"); m["To"] = to; m["Subject"] = subject; m.set_content(body)
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=10) as s:
        if os.getenv("SMTP_STARTTLS", "1") == "1": s.starttls(context=ssl.create_default_context())
        if os.getenv("SMTP_USER"): s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
        s.send_message(m)
def create_and_send(c, incident_id, subject, body):
    to = os.getenv("AUTHORITY_EMAIL", "authority@example.org")
    cur = c.execute("INSERT INTO notifications(incident_id,recipient,channel,status,subject,body) VALUES(?,?, 'email','pending',?,?)", (incident_id, to, subject, body))
    attempt(c, cur.lastrowid); return cur.lastrowid
def attempt(c, nid):
    n = c.execute("SELECT * FROM notifications WHERE id=?", (nid,)).fetchone()
    try:
        _send(n["recipient"], n["subject"], n["body"])
        c.execute("UPDATE notifications SET status='sent', sent_at=?, last_error=NULL, next_retry_at=NULL WHERE id=?", (db.iso(db.now(c)), nid))
        db.event(c, "notification_sent", f"Email accepted by SMTP server for {n['recipient']}", None, n["incident_id"])
    except Exception as e:
        rc = n["retry_count"] + 1
        nxt = db.iso(db.now(c) + timedelta(minutes=BACKOFF_MIN * rc)) if rc < MAX_RETRIES else None
        c.execute("UPDATE notifications SET status='failed', retry_count=?, last_error=?, next_retry_at=? WHERE id=?", (rc, str(e)[:300], nxt, nid))
        db.event(c, "notification_failed", f"Email failed: {str(e)[:120]}", None, n["incident_id"])
    c.commit()
def retry_due(c):
    for r in c.execute("SELECT id FROM notifications WHERE status='failed' AND next_retry_at IS NOT NULL AND next_retry_at<=?", (db.iso(db.now(c)),)).fetchall(): attempt(c, r["id"])
