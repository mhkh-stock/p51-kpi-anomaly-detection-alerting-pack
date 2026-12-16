#!/usr/bin/env python3
"""P51 detectors + evaluation (SAMPLE data, seed 51).

Robust method (the product), per KPI, NO LOOKAHEAD -- every
number for day t uses only days < t:
  1. Calendar-adjusted expected value: OLS on the trailing
     84 days (intercept + day-of-week dummies; + trend and
     month-start dummy for revenue/orders, trend for AOV),
     with one robust refit pass that drops training days whose
     residual exceeds 4x the MAD scale -- so a past spike
     cannot contaminate its weekday dummy and echo a week
     later. Log scale for revenue/orders/AOV, raw pp for rates.
  2. Robust z: (residual - rolling median of past residuals) /
     (1.4826 * rolling MAD of past 56 residuals), scale floored
     so a quiet stretch cannot make z explode.
  3. EWMA of clipped z (lambda 0.3, clip +-3.5) for slow
     drift / level shift; an EWMA-only alert also needs today's
     z >= 0.8 in the same direction (no echo alerts after a
     one-day spike has passed).
  Alert: warning |z| >= 3.0 or |EWMA| >= 1.6;
         critical |z| >= 5.0 or |EWMA| >= 2.4.
  First 42 days are warm-up (model training), never scored.

Naive comparators (also past-only, trailing 28 days, raw values,
no calendar adjustment): mean +- 2sd, mean +- 3sd, fixed +-20%
vs trailing mean. They exist to be measured, not used.

Scoring is day-level per KPI-day against the planted ground
truth (data/raw/ground_truth_labels_SAMPLE.csv), warm-up
excluded. Alerts are SIMULATED log rows -- no email/Slack is
sent by this pack.

Writes outputs/daily_kpi_scores_SAMPLE.csv,
outputs/alert_log_SAMPLE.csv, outputs/evaluation_SAMPLE.csv,
outputs/threshold_tuning_SAMPLE.csv, outputs/anomaly_summary.json.

Run: python3 src/analysis.py (after src/generate_data.py)
"""
import csv
import json
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RAW, OUT = ROOT / "data" / "raw", ROOT / "outputs"
KPIS = ["revenue_pkr", "orders", "aov_pkr",
        "returns_rate_pct", "gross_margin_pct"]
LOG_KPIS = {"revenue_pkr", "orders", "aov_pkr"}
WARMUP, TRAIN_WIN, SCALE_WIN = 42, 84, 56
Z_WARN, Z_CRIT, EW_WARN, EW_CRIT = 3.0, 5.0, 1.6, 2.4
EW_LAMBDA, EW_CLIP, EW_MIN_Z = 0.3, 3.5, 0.8
SCALE_FLOOR = {"log": 0.03, "pp": 0.15}
BUSINESS = "Sargodha General Wholesale"


def load_raw():
    with (RAW / "daily_kpi_SAMPLE.csv").open(newline="",
                                             encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["_date"] = date.fromisoformat(r["date"])
        for k in KPIS:
            r[k] = float(r[k])
        r["is_month_start_peak"] = int(r["is_month_start_peak"])
    return rows


def load_labels():
    lab = {}
    with (RAW / "ground_truth_labels_SAMPLE.csv").open(
            newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            lab[(r["date"], r["kpi"])] = (int(r["is_anomaly"]),
                                          r["event_id"])
    return lab


def load_events():
    with (RAW / "ground_truth_events_SAMPLE.csv").open(
            newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def design_row(d, idx, kpi):
    """Calendar features known in advance for day idx (no leakage:
    day-of-week and month-start are calendar facts, not data)."""
    row = [1.0]
    row.append(idx / 30.0 if kpi in LOG_KPIS else 0.0)      # trend
    row += [1.0 if d.weekday() == wd else 0.0
            for wd in range(1, 7)]                          # Tue..Sun
    row.append(1.0 if (d.day <= 3 and kpi in
                       ("revenue_pkr", "orders")) else 0.0)
    return row


def robust_scores(rows, kpi, z_warn=Z_WARN, ew_warn=EW_WARN):
    """One-step-ahead scores for one KPI. Day t is fitted and
    scaled on days < t only. Returns list of dicts (None fields
    during warm-up)."""
    n = len(rows)
    y = np.array([np.log(r[kpi]) if kpi in LOG_KPIS else r[kpi]
                  for r in rows])
    X = np.array([design_row(r["_date"], i, kpi)
                  for i, r in enumerate(rows)], dtype=float)
    floor = SCALE_FLOOR["log" if kpi in LOG_KPIS else "pp"]
    out, past_resid, ewma = [], [], 0.0
    for t in range(n):
        rec = {"expected": None, "residual": None, "z": None,
               "ewma": None, "alert": 0, "severity": "",
               "rule": ""}
        if t >= 20:  # enough history to fit the calendar model
            lo = max(0, t - TRAIN_WIN)
            Xtr, ytr = X[lo:t], y[lo:t]
            beta, *_ = np.linalg.lstsq(Xtr, ytr, rcond=None)
            train_resid = ytr - Xtr @ beta
            med_tr = float(np.median(train_resid))
            scale_tr = max(1.4826 * float(np.median(
                np.abs(train_resid - med_tr))), floor)
            keep = np.abs(train_resid - med_tr) <= 4 * scale_tr
            if keep.sum() >= 30 and not keep.all():
                beta, *_ = np.linalg.lstsq(Xtr[keep], ytr[keep],
                                           rcond=None)
            pred = float(X[t] @ beta)
            resid = float(y[t] - pred)
            if t >= WARMUP:
                pr = np.array(past_resid[-SCALE_WIN:])
                med = float(np.median(pr))
                scale = max(1.4826 * float(np.median(np.abs(pr - med))),
                            floor)
                z = (resid - med) / scale
                ewma = (EW_LAMBDA * float(np.clip(z, -EW_CLIP, EW_CLIP))
                        + (1 - EW_LAMBDA) * ewma)
                rec["expected"] = (float(np.exp(pred))
                                   if kpi in LOG_KPIS else pred)
                rec["residual"], rec["z"], rec["ewma"] = resid, z, ewma
                z_hit = abs(z) >= z_warn
                ew_hit = (abs(ewma) >= ew_warn and abs(z) >= EW_MIN_Z
                          and np.sign(z) == np.sign(ewma))
                if z_hit or ew_hit:
                    rec["alert"] = 1
                    rec["rule"] = ("robust_z" if z_hit else "ewma")
                    rec["severity"] = (
                        "critical" if (abs(z) >= Z_CRIT
                                       or abs(ewma) >= EW_CRIT)
                        else "warning")
            past_resid.append(resid)
        out.append(rec)
    return out


def naive_flags(rows, kpi, kind):
    """Trailing-28d raw-value rules, past data only."""
    y = np.array([r[kpi] for r in rows], dtype=float)
    flags = np.zeros(len(rows), dtype=int)
    for t in range(WARMUP, len(rows)):
        w = y[t - 28:t]
        if kind == "mean_2sd":
            flags[t] = abs(y[t] - w.mean()) > 2 * w.std(ddof=1)
        elif kind == "mean_3sd":
            flags[t] = abs(y[t] - w.mean()) > 3 * w.std(ddof=1)
        elif kind == "fixed_20pct":
            flags[t] = abs(y[t] / w.mean() - 1) > 0.20
        else:
            raise ValueError(kind)
    return flags


def evaluate(flags_by_kpi, rows, labels):
    """Day-level TP/FP/FN/TN over scored KPI-days (t >= WARMUP)."""
    tp = fp = fn = tn = peak_fp = sun_fp = 0
    for kpi in KPIS:
        flags = flags_by_kpi[kpi]
        for t in range(WARMUP, len(rows)):
            is_anom = labels[(rows[t]["date"], kpi)][0]
            if flags[t] and is_anom:
                tp += 1
            elif flags[t]:
                fp += 1
                peak_fp += rows[t]["is_month_start_peak"]
                sun_fp += int(rows[t]["_date"].weekday() == 6)
            elif is_anom:
                fn += 1
            else:
                tn += 1
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "alerts": tp + fp,
            "precision": round(tp / (tp + fp), 4) if tp + fp else 0.0,
            "recall": round(tp / (tp + fn), 4) if tp + fn else 0.0,
            "false_alarm_rate": round(fp / (fp + tn), 4) if fp + tn else 0.0,
            "peak_false_alarms": peak_fp,
            "sunday_false_alarms": sun_fp}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rows, labels, events = load_raw(), load_labels(), load_events()
    n = len(rows)
    scores = {k: robust_scores(rows, k) for k in KPIS}
    robust_flags = {k: np.array([s["alert"] for s in scores[k]])
                    for k in KPIS}
    methods = {"robust_mad_ewma": evaluate(robust_flags, rows, labels)}
    for kind in ("mean_2sd", "mean_3sd", "fixed_20pct"):
        methods[kind] = evaluate(
            {k: naive_flags(rows, k, kind) for k in KPIS}, rows, labels)

    tuning = []
    for z_warn in (2.5, 3.0, 3.5, 4.0, 5.0):
        flags = {}
        for k in KPIS:
            sc = robust_scores(rows, k, z_warn=z_warn)
            flags[k] = np.array([s["alert"] for s in sc])
        ev = evaluate(flags, rows, labels)
        tuning.append({"z_warn": z_warn, "ewma_warn": EW_WARN, **ev})

    # alert log with incident grouping (same KPI, gap <= 3 days)
    alerts = []
    for k in KPIS:
        last_alert_t, incident = -99, 0
        for t in range(WARMUP, n):
            s = scores[k][t]
            if not s["alert"]:
                continue
            if t - last_alert_t > 3:
                incident += 1
            last_alert_t = t
            val, exp = rows[t][k], s["expected"]
            dev = (round((val / exp - 1) * 100, 2) if k in LOG_KPIS
                   else round(val - exp, 2))
            alerts.append({
                "date": rows[t]["date"], "kpi": k,
                "value": round(val, 2), "expected": round(exp, 2),
                "deviation": dev,
                "deviation_unit": "%" if k in LOG_KPIS else "pp",
                "robust_z": round(s["z"], 3),
                "ewma_z": round(s["ewma"], 3),
                "severity": s["severity"], "rule_fired": s["rule"],
                "incident_id": f"{k}-{incident}",
                "ground_truth": labels[(rows[t]["date"], k)][1] or "none",
                "simulated_action": (
                    "SIMULATED alert (no email/Slack sent) - "
                    + ("call owner now, check source system"
                       if s["severity"] == "critical"
                       else "check in morning review")),
            })
    alerts.sort(key=lambda a: (a["date"], a["kpi"]))

    # per-event detection + delay (first alert on any labelled KPI
    # inside the label window)
    date_idx = {r["date"]: i for i, r in enumerate(rows)}
    event_results = []
    for e in events:
        lo, hi = date_idx[e["start_date"]], date_idx[e["label_end_date"]]
        hits = [t for t in range(lo, hi + 1)
                for k in e["kpis"].split(";") if robust_flags[k][t]]
        event_results.append({
            "event_id": e["event_id"], "event_type": e["event_type"],
            "kpis": e["kpis"], "start_date": e["start_date"],
            "label_end_date": e["label_end_date"],
            "magnitude": e["magnitude"],
            "detected": bool(hits),
            "first_alert_date": rows[min(hits)]["date"] if hits else "",
            "detection_delay_days": (min(hits) - lo) if hits else None,
            "alert_days_in_window": len(set(hits)),
        })

    # seasonal-peak check: revenue/orders on month-start peak days
    peak_alerts = sum(int(robust_flags[k][t]) for k in
                      ("revenue_pkr", "orders") for t in range(WARMUP, n)
                      if rows[t]["is_month_start_peak"]
                      and not labels[(rows[t]["date"], k)][0])
    peak_days = sum(1 for t in range(WARMUP, n)
                    if rows[t]["is_month_start_peak"])

    sev = {"warning": sum(1 for a in alerts
                          if a["severity"] == "warning"),
           "critical": sum(1 for a in alerts
                           if a["severity"] == "critical")}
    summary = {
        "business": BUSINESS, "sample": True, "seed": 51,
        "period": [rows[0]["date"], rows[-1]["date"]],
        "days": n, "warmup_days": WARMUP,
        "scored_kpi_days": (n - WARMUP) * len(KPIS),
        "planted_events": len(events),
        "labelled_anomaly_kpi_days": sum(
            v[0] for (d, _k), v in labels.items()
            if date_idx[d] >= WARMUP),
        "thresholds": {"z_warn": Z_WARN, "z_crit": Z_CRIT,
                       "ewma_warn": EW_WARN, "ewma_crit": EW_CRIT,
                       "ewma_lambda": EW_LAMBDA, "train_win": TRAIN_WIN,
                       "scale_win": SCALE_WIN},
        "methods": methods,
        "alerts_total": len(alerts), "alerts_by_severity": sev,
        "incidents": len({a["incident_id"] for a in alerts}),
        "alerts_by_kpi": {k: int(robust_flags[k][WARMUP:].sum())
                          for k in KPIS},
        "events": event_results,
        "events_detected": sum(1 for e in event_results if e["detected"]),
        "seasonal_peak_days_scored": peak_days,
        "seasonal_peak_revenue_orders_alerts": peak_alerts,
        "kpi_means": {k: round(float(np.mean([r[k] for r in rows])), 2)
                      for k in KPIS},
        "total_revenue_pkr": int(sum(r["revenue_pkr"] for r in rows)),
        "total_orders": int(sum(r["orders"] for r in rows)),
        "note": "SAMPLE fictional business; simulated alerts only, "
                "no email/Slack sent.",
    }

    # ---- write outputs ----
    score_fields = ["date", "day_of_week", "is_month_start_peak"] + KPIS
    for k in KPIS:
        score_fields += [f"{k}_expected", f"{k}_z", f"{k}_ewma",
                         f"{k}_alert"]
    score_fields += ["max_abs_z", "any_alert", "worst_kpi"]
    with (OUT / "daily_kpi_scores_SAMPLE.csv").open(
            "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=score_fields)
        w.writeheader()
        for t, r in enumerate(rows):
            rec = {"date": r["date"], "day_of_week": r["day_of_week"],
                   "is_month_start_peak": r["is_month_start_peak"]}
            for k in KPIS:
                rec[k] = round(r[k], 2)
                s = scores[k][t]
                rec[f"{k}_expected"] = ("" if s["expected"] is None
                                        else round(s["expected"], 2))
                rec[f"{k}_z"] = "" if s["z"] is None else round(s["z"], 3)
                rec[f"{k}_ewma"] = ("" if s["ewma"] is None
                                    else round(s["ewma"], 3))
                rec[f"{k}_alert"] = s["alert"]
            zs = {k: abs(scores[k][t]["z"]) for k in KPIS
                  if scores[k][t]["z"] is not None}
            rec["max_abs_z"] = round(max(zs.values()), 3) if zs else ""
            rec["worst_kpi"] = max(zs, key=zs.get) if zs else ""
            rec["any_alert"] = int(any(scores[k][t]["alert"]
                                       for k in KPIS))
            w.writerow(rec)
    with (OUT / "alert_log_SAMPLE.csv").open("w", newline="",
                                             encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(alerts[0]))
        w.writeheader()
        w.writerows(alerts)
    with (OUT / "evaluation_SAMPLE.csv").open("w", newline="",
                                              encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["method", "tp", "fp", "fn", "tn", "alerts",
                    "precision", "recall", "false_alarm_rate",
                    "peak_false_alarms", "sunday_false_alarms"])
        for name, ev in methods.items():
            w.writerow([name, ev["tp"], ev["fp"], ev["fn"], ev["tn"],
                        ev["alerts"], ev["precision"], ev["recall"],
                        ev["false_alarm_rate"], ev["peak_false_alarms"],
                        ev["sunday_false_alarms"]])
    with (OUT / "threshold_tuning_SAMPLE.csv").open(
            "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["z_warn", "ewma_warn", "tp", "fp", "fn", "alerts",
                    "precision", "recall", "false_alarm_rate"])
        for row in tuning:
            w.writerow([row["z_warn"], row["ewma_warn"], row["tp"],
                        row["fp"], row["fn"], row["alerts"],
                        row["precision"], row["recall"],
                        row["false_alarm_rate"]])
    (OUT / "anomaly_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    r = methods["robust_mad_ewma"]
    print(f"robust: TP{r['tp']} FP{r['fp']} FN{r['fn']} "
          f"precision {r['precision']} recall {r['recall']} "
          f"FAR {r['false_alarm_rate']}; alerts {len(alerts)} "
          f"({sev['critical']} critical), incidents "
          f"{summary['incidents']}, events detected "
          f"{summary['events_detected']}/{len(events)}, "
          f"peak alerts {peak_alerts}")


if __name__ == "__main__":
    main()
