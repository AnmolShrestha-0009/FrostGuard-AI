"""Thermal Prediction Engine.
Newton's Law of Cooling baseline + Monte Carlo over uncertain parameters, reweighted against observed readings
(importance weighting / Bayesian-style update). This is a statistical simulation, NOT a trained machine-learning model."""
import numpy as np, json, os
from datetime import timedelta
from . import db
N_SIM = int(os.getenv("MC_SIMULATIONS", "1500"))
K_BASE = {"low": 0.35, "average": 0.18, "high": 0.08}   # 1/hour cooling rate by heat-retention category (illustrative priors)
K_SIGMA, OUT_SIGMA, OBS_SIGMA, HORIZON_H = 0.35, 2.0, 0.6, 48.0

def _wq(values, w, q):
    i = np.argsort(values); v, ww = values[i], w[i]; c = np.cumsum(ww) / ww.sum(); return float(np.interp(q, c, v))

def predict_core(category, outside, threshold, readings, n=N_SIM, seed=None):
    """readings: list of (hours_since_first, temp), ascending. Returns dict of hours-from-latest-reading statistics."""
    rng = np.random.default_rng(seed)
    k = K_BASE[category] * np.exp(rng.normal(0, K_SIGMA, n))
    to = (outside if outside is not None else 5.0) + rng.normal(0, OUT_SIGMA, n)
    logw = np.zeros(n)
    t0, T0 = readings[0]
    for t, T in readings[1:]:
        pred = to + (T0 - to) * np.exp(-k * (t - t0))
        logw += -0.5 * ((pred - T) / OBS_SIGMA) ** 2
    w = np.exp(logw - logw.max()); w /= w.sum()
    ess = float(1.0 / np.sum(w ** 2))
    tl, Tl = readings[-1]
    if Tl <= threshold:
        return dict(reached=True, ess=ess, n=n)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = (threshold - to) / (Tl - to)
        cross = np.where((to < threshold) & (ratio > 0) & (ratio < 1), -np.log(ratio) / k, np.inf)
    cross = np.minimum(cross, HORIZON_H * 10)
    p_cross = float(w[cross <= HORIZON_H].sum())
    hrs = np.linspace(0, 12, 25)
    traj = [(to + (Tl - to) * np.exp(-k * h)) for h in hrs]
    mean_traj = [float(np.sum(w * x)) for x in traj]
    return dict(reached=False, ess=ess, n=n, p_cross_48h=p_cross,
                median=_wq(cross, w, .5), earliest=_wq(cross, w, .1), latest=_wq(cross, w, .9),
                trend_hours=hrs.tolist(), trend_mean=mean_traj, k_mean=float(np.sum(w * k)))

def run_prediction(c, hid):
    h = c.execute("SELECT * FROM households WHERE id=?", (hid,)).fetchone()
    rd = c.execute("SELECT * FROM temperature_readings WHERE household_id=? ORDER BY recorded_at", (hid,)).fetchall()
    if not rd: return None
    # use readings since outage started (if known) so the model learns from the cooling period only
    if h["outage_started_at"]: rd = [r for r in rd if r["recorded_at"] >= h["outage_started_at"]] or rd[-1:]
    t_ref = db.parse(rd[0]["recorded_at"])
    series = [((db.parse(r["recorded_at"]) - t_ref).total_seconds() / 3600, r["indoor_temperature"]) for r in rd]
    last = rd[-1]; outside = last["outside_temperature"] if last["outside_temperature"] is not None else h["outside_temperature"]
    # simulated homes with power ON are not cooling; real households are assumed to be in an outage once they report
    outage_on = (not h["is_demo"]) or db.get_meta(c, "outage", "0") == "1"
    res = predict_core(h["heat_retention_category"], outside, h["precautionary_threshold"], series) if outage_on or series[-1][1] <= h["precautionary_threshold"] else dict(reached=False, ess=1.0, n=N_SIM, no_outage=True)
    last_t = db.parse(last["recorded_at"]); now = db.now(c)
    age_min = (now - last_t).total_seconds() / 60
    info = dict(how="Tries many what-if versions of the home (some lose heat faster, some slower) and reports when most would reach the threshold.",
                simulations=res["n"], data_age_minutes=round(age_min, 1))
    est = ear = lat = None
    if res["reached"]: info["confidence"] = "n/a"; info["plain"] = "Already at or below the threshold."
    elif res.get("no_outage"): info["confidence"] = "n/a"; info["plain"] = "Power is on; no outage cooling expected."
    else:
        spread = (res["latest"] - res["earliest"]) / max(res["median"], 0.25)
        info["confidence"] = "low" if len(series) < 2 or spread > 1.0 else "medium" if spread > 0.5 else "high"
        info["plain"] = f"Your home will most likely reach the threshold in about {res['median']:.1f} h (could be as soon as {res['earliest']:.1f} h or as late as {res['latest']:.1f} h)."
        f = lambda hrs: db.iso(last_t + timedelta(hours=hrs)) if hrs < HORIZON_H else None
        est, ear, lat = f(res["median"]), f(res["earliest"]), f(res["latest"])
    from .sentinel import classify  # priority computed by Sentinel's transparent rules
    pr, _ = classify(c, hid, est_iso=est, current=last["indoor_temperature"], age_min=age_min, reached=res["reached"])
    c.execute("INSERT INTO predictions(household_id,estimated_crossing_time,earliest_crossing_time,latest_crossing_time,current_temperature,precautionary_threshold,priority,uncertainty_information,generated_at) VALUES(?,?,?,?,?,?,?,?,?)",
              (hid, est, ear, lat, last["indoor_temperature"], h["precautionary_threshold"], pr, json.dumps(info), db.iso(now)))
    db.event(c, "prediction_recalculated", f"Prediction recalculated ({pr})", hid)
    c.commit()
    return c.execute("SELECT * FROM predictions WHERE household_id=? ORDER BY id DESC LIMIT 1", (hid,)).fetchone()
