#!/usr/bin/env python3
"""P51 detectors + evaluation (SAMPLE data, seed 51).

Robust method (the product), per KPI, NO LOOKAHEAD -- every
number for day t uses only days < t:
  1. Calendar-adjusted expected value: OLS on the trailing
     84 calendar days (intercept + day-of-week dummies; + trend
     and month-start dummy for revenue/orders, trend for AOV),
     with one robust refit pass that drops training days whose
     residual exceeds 4x the MAD scale -- so a past spike
     cannot contaminate its weekday dummy and echo a week
     later. Log scale for revenue/orders/AOV, raw pp for rates.
  2. Robust z: (residual - rolling median of past residuals) /
     (1.4826 * rolling MAD of up to 56 past residuals), scale
     floored so a quiet stretch cannot make z explode.
  3. EWMA of clipped z (lambda 0.3, clip +-3.5) for slow
     drift / level shift; an EWMA-only alert also needs today's
     z >= 0.8 in the same direction (no echo alerts after a
     one-day spike has passed).
  Alert: warning |z| >= 3.0 or |EWMA| >= 1.6;
         critical |z| >= 5.0 or |EWMA| >= 2.4.
  First 42 calendar days are warm-up (model training), never
  scored.

Naive comparators (also past-only, trailing 28 observations,
raw values, no calendar adjustment): mean +- 2sd, mean +- 3sd,
fixed +-20% vs trailing mean. They exist to be measured, not
used.

Input contract (validated, one-line FAIL on violation -- see
docs/method.md): one row per business day; closed days are
simply omitted (gaps are handled by calendar offsets), never
zero rows. Revenue/orders/AOV must be positive and finite
(they are modelled in log scale); aov_pkr, day_of_week and
is_month_start_peak may be omitted and are derived.

Scoring is day-level per KPI-day against the planted ground
truth (data/raw/ground_truth_labels_SAMPLE.csv), warm-up
excluded. If BOTH ground-truth files are absent the run is
unscored (client mode): alerts and scores are produced, no
precision/recall is claimed. Alerts are SIMULATED log rows --
no email/Slack is sent by this pack.

Writes outputs/daily_kpi_scores_SAMPLE.csv,
outputs/alert_log_SAMPLE.csv, outputs/evaluation_SAMPLE.csv,
outputs/threshold_tuning_SAMPLE.csv, outputs/anomaly_summary.json
(all computed first, then replaced together).

Run: python3 src/analysis.py (after src/generate_data.py)
"""
import csv
import io
import json
import math
import os
import re
import sys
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
REQUIRED_COLS = ["date", "revenue_pkr", "orders",
                 "returns_rate_pct", "gross_margin_pct"]
OPTIONAL_COLS = ["aov_pkr", "day_of_week", "is_month_start_peak"]
ALERT_FIELDS = ["date", "kpi", "value", "expected", "deviation",
                "deviation_unit", "robust_z", "ewma_z", "severity",
                "rule_fired", "incident_id", "ground_truth",
                "simulated_action"]
_NUMBER = re.compile(r"^[+-]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?$")


def parse_number(raw, where):
    """Strict finite number; thousands commas allowed, nan/inf/
    blank/garbage rejected with the cell named."""
    text = "" if raw is None else str(raw).strip()
    if not _NUMBER.match(text):
        raise ValueError(f"{where}: not a plain number: {raw!r}")
    value = float(text.replace(",", ""))
    if not math.isfinite(value):
        raise ValueError(f"{where}: not finite: {raw!r}")
    return value


def read_table(path):
    if not path.exists():
        raise ValueError(f"missing input file: {path}")
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise ValueError(f"{path.name}: empty file, no header row")
        fields = [f.strip() for f in reader.fieldnames]
        if len(set(fields)) != len(fields):
            raise ValueError(f"{path.name}: duplicate column names "
                             f"{reader.fieldnames}")
        rows = []
        for raw in reader:
            if None in raw or None in raw.values():
                raise ValueError(f"{path.name}: row with wrong number "
                                 f"of fields: {raw}")
            rows.append({f.strip(): v for f, v in raw.items()})
    return fields, rows


def validate_daily(fields, raw_rows, source="daily_kpi_SAMPLE.csv"):
    """Validate + normalise daily KPI rows. Returns rows sorted by
    date with derived day_of_week / is_month_start_peak / aov_pkr
    and calendar offset _offset (days since first date)."""
    missing = [c for c in REQUIRED_COLS if c not in fields]
    if missing:
        raise ValueError(f"{source}: missing required column(s) "
                         f"{missing}; found {fields}")
    unknown = [c for c in fields
               if c not in REQUIRED_COLS + OPTIONAL_COLS]
    if unknown:
        raise ValueError(f"{source}: unexpected column(s) {unknown} "
                         "-- refusing to silently drop data; "
                         f"expected {REQUIRED_COLS + OPTIONAL_COLS}")
    if not raw_rows:
        raise ValueError(f"{source}: no data rows")
    rows, seen = [], set()
    for i, r in enumerate(raw_rows, start=2):
        where = f"{source} line {i}"
        try:
            d = date.fromisoformat(str(r["date"]).strip())
        except (ValueError, AttributeError):
            raise ValueError(f"{where}: date is not ISO YYYY-MM-DD: "
                             f"{r['date']!r}")
        if d in seen:
            raise ValueError(f"{where}: duplicate date {d} -- one row "
                             "per business day")
        seen.add(d)
        row = {"date": d.isoformat(), "_date": d,
               "day_of_week": d.strftime("%a"),
               "is_month_start_peak": int(d.day <= 3)}
        for k in ("revenue_pkr", "orders", "returns_rate_pct",
                  "gross_margin_pct"):
            row[k] = parse_number(r[k], f"{where} {k}")
        if row["revenue_pkr"] <= 0 or row["orders"] <= 0:
            raise ValueError(
                f"{where} ({d}): revenue and orders must be > 0 "
                "(log-scale model). A closed day must be omitted, "
                "not a zero row; a zero on an open day is a data-"
                "feed failure to fix at source.")
        if row["orders"] != int(row["orders"]):
            raise ValueError(f"{where} ({d}): orders must be a whole "
                             f"count, got {r['orders']!r}")
        if row["returns_rate_pct"] < 0:
            raise ValueError(f"{where} ({d}): returns_rate_pct "
                             "cannot be negative")
        if row["gross_margin_pct"] > 100:
            raise ValueError(f"{where} ({d}): gross_margin_pct "
                             "cannot exceed 100")
        derived_aov = row["revenue_pkr"] / row["orders"]
        if "aov_pkr" in fields and str(r["aov_pkr"]).strip() != "":
            row["aov_pkr"] = parse_number(r["aov_pkr"],
                                          f"{where} aov_pkr")
            if row["aov_pkr"] <= 0:
                raise ValueError(f"{where} ({d}): aov_pkr must be > 0")
            if abs(row["aov_pkr"] - derived_aov) > max(
                    1.0, 0.001 * derived_aov):
                raise ValueError(
                    f"{where} ({d}): aov_pkr {row['aov_pkr']} does "
                    f"not equal revenue/orders {derived_aov:.2f} -- "
                    "fix the file or drop the aov_pkr column and "
                    "it will be derived")
        else:
            row["aov_pkr"] = round(derived_aov, 2)
        rows.append(row)
    rows.sort(key=lambda r: r["_date"])
    start = rows[0]["_date"]
    for r in rows:
        r["_offset"] = (r["_date"] - start).days
    if rows[-1]["_offset"] < WARMUP or len(rows) < 35:
        raise ValueError(
            f"{source}: need at least {WARMUP + 1} calendar days "
            f"and 35 daily rows ({WARMUP}-day warm-up plus scored "
            f"days); got {rows[-1]['_offset'] + 1} days / "
            f"{len(rows)} rows -- collect more history first")
    return rows


def load_raw(path=None):
    path = path or RAW / "daily_kpi_SAMPLE.csv"
    fields, raw = read_table(path)
    return validate_daily(fields, raw, path.name)


def load_ground_truth(rows, raw_dir=None):
    """(labels, events) or (None, None) when both files are absent
    (unscored client mode). A half-present or mismatched pair is
    a loud error, never silently scored against stale labels."""
    raw_dir = raw_dir or RAW
    lab_path = raw_dir / "ground_truth_labels_SAMPLE.csv"
    ev_path = raw_dir / "ground_truth_events_SAMPLE.csv"
    if not lab_path.exists() and not ev_path.exists():
        return None, None
    if lab_path.exists() != ev_path.exists():
        raise ValueError("ground-truth files must come as a pair "
                         "(labels + events); one is missing -- "
                         "refusing to guess")
    dates = {r["date"] for r in rows}
    fields, raw = read_table(lab_path)
    if fields != ["date", "kpi", "is_anomaly", "event_id",
                  "is_month_start_peak"]:
        raise ValueError(f"{lab_path.name}: unexpected columns "
                         f"{fields}")
    labels = {}
    for i, r in enumerate(raw, start=2):
        if r["kpi"] not in KPIS:
            raise ValueError(f"{lab_path.name} line {i}: unknown "
                             f"kpi {r['kpi']!r}")
        if r["date"] not in dates:
            raise ValueError(
                f"{lab_path.name} line {i}: label date {r['date']} "
                "is not in the daily KPI file -- stale ground "
                "truth from another dataset? Remove both "
                "ground-truth files for an unscored client run.")
        if r["is_anomaly"] not in ("0", "1"):
            raise ValueError(f"{lab_path.name} line {i}: "
                             f"is_anomaly must be 0/1, got "
                             f"{r['is_anomaly']!r}")
        key = (r["date"], r["kpi"])
        if key in labels:
            raise ValueError(f"{lab_path.name} line {i}: duplicate "
                             f"label for {key}")
        labels[key] = (int(r["is_anomaly"]), r["event_id"].strip())
    expected = {(r["date"], k) for r in rows for k in KPIS}
    if set(labels) != expected:
        raise ValueError(
            f"{lab_path.name}: labels must cover every date x KPI "
            f"({len(expected)} rows); got {len(labels)} -- stale "
            "or truncated ground truth")
    fields, events = read_table(ev_path)
    if fields != ["event_id", "event_type", "kpis", "start_date",
                  "label_end_date", "magnitude", "description",
                  "note"]:
        raise ValueError(f"{ev_path.name}: unexpected columns "
                         f"{fields}")
    seen_ids = set()
    for i, e in enumerate(events, start=2):
        if e["event_id"] in seen_ids:
            raise ValueError(f"{ev_path.name} line {i}: duplicate "
                             f"event_id {e['event_id']}")
        seen_ids.add(e["event_id"])
        for k in e["kpis"].split(";"):
            if k not in KPIS:
                raise ValueError(f"{ev_path.name} line {i}: unknown "
                                 f"kpi {k!r}")
        if e["start_date"] not in dates or \
                e["label_end_date"] not in dates or \
                e["start_date"] > e["label_end_date"]:
            raise ValueError(f"{ev_path.name} line {i}: event "
                             f"{e['event_id']} dates "
                             f"{e['start_date']}.."
                             f"{e['label_end_date']} not inside the "
                             "daily KPI file")
    for (d, k), (anom, eid) in labels.items():
        if anom and eid not in seen_ids:
            raise ValueError(f"{lab_path.name}: anomaly label "
                             f"{d} {k} names unknown event {eid!r}")
        if eid and not anom:
            raise ValueError(f"{lab_path.name}: label {d} {k} "
                             "names an event but is_anomaly=0")
    return labels, events


def design_row(d, offset, kpi):
    """Calendar features known in advance for a day (no leakage:
    day-of-week and month-start are calendar facts, not data).
    Trend uses the calendar offset, so omitted closed days do
    not compress time."""
    row = [1.0]
    row.append(offset / 30.0 if kpi in LOG_KPIS else 0.0)  # trend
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
    X = np.array([design_row(r["_date"], r["_offset"], kpi)
                  for r in rows], dtype=float)
    offsets = [r["_offset"] for r in rows]
    floor = SCALE_FLOOR["log" if kpi in LOG_KPIS else "pp"]
    out, past_resid, ewma = [], [], 0.0
    for t in range(n):
        rec = {"expected": None, "residual": None, "z": None,
               "ewma": None, "alert": 0, "severity": "",
               "rule": ""}
        lo = t
        while lo > 0 and offsets[t] - offsets[lo - 1] <= TRAIN_WIN:
            lo -= 1
        if offsets[t] >= 20 and t - lo >= 15:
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
            if offsets[t] >= WARMUP and len(past_resid) >= 10:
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
    """Trailing-28-observation raw-value rules, past data only."""
    y = np.array([r[kpi] for r in rows], dtype=float)
    flags = np.zeros(len(rows), dtype=int)
    for t in range(len(rows)):
        if rows[t]["_offset"] < WARMUP or t < 28:
            continue
        w = y[t - 28:t]
        if kind == "mean_2sd":
            flags[t] = abs(y[t] - w.mean()) > 2 * w.std(ddof=1)
        elif kind == "mean_3sd":
            flags[t] = abs(y[t] - w.mean()) > 3 * w.std(ddof=1)
        elif kind == "fixed_20pct":
            mean = w.mean()
            flags[t] = (abs(y[t] / mean - 1) > 0.20 if mean != 0
                        else int(y[t] != 0))
        else:
            raise ValueError(kind)
    return flags


def evaluate(flags_by_kpi, rows, labels):
    """Day-level TP/FP/FN/TN over scored KPI-days (offset >=
    WARMUP)."""
    tp = fp = fn = tn = peak_fp = sun_fp = 0
    for kpi in KPIS:
        flags = flags_by_kpi[kpi]
        for t, r in enumerate(rows):
            if r["_offset"] < WARMUP:
                continue
            is_anom = labels[(r["date"], kpi)][0]
            if flags[t] and is_anom:
                tp += 1
            elif flags[t]:
                fp += 1
                peak_fp += r["is_month_start_peak"]
                sun_fp += int(r["_date"].weekday() == 6)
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


def build_outputs(rows, labels, events):
    """Compute every output file's content. Returns
    ({filename: text}, summary). Nothing is written here, so a
    failure cannot leave a half-updated output set."""
    n = len(rows)
    scored = labels is not None
    scores = {k: robust_scores(rows, k) for k in KPIS}
    robust_flags = {k: np.array([s["alert"] for s in scores[k]])
                    for k in KPIS}
    methods, tuning = None, []
    if scored:
        methods = {"robust_mad_ewma":
                   evaluate(robust_flags, rows, labels)}
        for kind in ("mean_2sd", "mean_3sd", "fixed_20pct"):
            methods[kind] = evaluate(
                {k: naive_flags(rows, k, kind) for k in KPIS},
                rows, labels)
        for z_warn in (2.5, 3.0, 3.5, 4.0, 5.0):
            flags = {}
            for k in KPIS:
                sc = robust_scores(rows, k, z_warn=z_warn)
                flags[k] = np.array([s["alert"] for s in sc])
            ev = evaluate(flags, rows, labels)
            tuning.append({"z_warn": z_warn, "ewma_warn": EW_WARN,
                           **ev})

    # alert log with incident grouping (same KPI, calendar gap
    # <= 3 days)
    alerts = []
    for k in KPIS:
        last_alert_offset, incident = -99, 0
        for t, r in enumerate(rows):
            s = scores[k][t]
            if not s["alert"]:
                continue
            if r["_offset"] - last_alert_offset > 3:
                incident += 1
            last_alert_offset = r["_offset"]
            val, exp = r[k], s["expected"]
            dev = (round((val / exp - 1) * 100, 2) if k in LOG_KPIS
                   else round(val - exp, 2))
            alerts.append({
                "date": r["date"], "kpi": k,
                "value": round(val, 2), "expected": round(exp, 2),
                "deviation": dev,
                "deviation_unit": "%" if k in LOG_KPIS else "pp",
                "robust_z": round(s["z"], 3),
                "ewma_z": round(s["ewma"], 3),
                "severity": s["severity"], "rule_fired": s["rule"],
                "incident_id": f"{k}-{incident}",
                "ground_truth": (labels[(r["date"], k)][1] or "none")
                if scored else "unlabelled",
                "simulated_action": (
                    "SIMULATED alert (no email/Slack sent) - "
                    + ("call owner now, check source system"
                       if s["severity"] == "critical"
                       else "check in morning review")),
            })
    alerts.sort(key=lambda a: (a["date"], a["kpi"]))

    # per-event detection + delay (first alert on any labelled KPI
    # inside the label window)
    event_results = []
    if scored:
        for e in events:
            hits = [r for t, r in enumerate(rows)
                    if e["start_date"] <= r["date"]
                    <= e["label_end_date"]
                    for k in e["kpis"].split(";")
                    if robust_flags[k][t]]
            hit_dates = sorted({r["date"] for r in hits})
            start = date.fromisoformat(e["start_date"])
            event_results.append({
                "event_id": e["event_id"],
                "event_type": e["event_type"],
                "kpis": e["kpis"], "start_date": e["start_date"],
                "label_end_date": e["label_end_date"],
                "magnitude": e["magnitude"],
                "detected": bool(hit_dates),
                "first_alert_date": hit_dates[0] if hit_dates else "",
                "detection_delay_days": (
                    (date.fromisoformat(hit_dates[0]) - start).days
                    if hit_dates else None),
                "alert_days_in_window": len(hit_dates),
            })

    # seasonal-peak check: revenue/orders alerts on month-start
    # peak days (false alarms when scored; all such alerts when
    # unscored, for the runbook to judge)
    peak_alerts = sum(
        int(robust_flags[k][t]) for k in ("revenue_pkr", "orders")
        for t, r in enumerate(rows)
        if r["_offset"] >= WARMUP and r["is_month_start_peak"]
        and (not scored or not labels[(r["date"], k)][0]))
    peak_days = sum(1 for r in rows
                    if r["_offset"] >= WARMUP
                    and r["is_month_start_peak"])
    scored_rows = sum(1 for r in rows if r["_offset"] >= WARMUP)

    sev = {"warning": sum(1 for a in alerts
                          if a["severity"] == "warning"),
           "critical": sum(1 for a in alerts
                           if a["severity"] == "critical")}
    total_revenue = sum(r["revenue_pkr"] for r in rows)
    summary = {
        "business": BUSINESS if scored else "Client daily KPIs",
        "sample": scored, "scored": scored, "seed": 51 if scored
        else None,
        "period": [rows[0]["date"], rows[-1]["date"]],
        "days": n, "warmup_days": WARMUP,
        "scored_kpi_days": scored_rows * len(KPIS),
        "planted_events": len(events) if scored else None,
        "labelled_anomaly_kpi_days": (
            sum(v[0] for (d, _k), v in labels.items()
                if (date.fromisoformat(d) - rows[0]["_date"]).days
                >= WARMUP) if scored else None),
        "thresholds": {"z_warn": Z_WARN, "z_crit": Z_CRIT,
                       "ewma_warn": EW_WARN, "ewma_crit": EW_CRIT,
                       "ewma_lambda": EW_LAMBDA, "train_win": TRAIN_WIN,
                       "scale_win": SCALE_WIN},
        "methods": methods,
        "alerts_total": len(alerts), "alerts_by_severity": sev,
        "incidents": len({a["incident_id"] for a in alerts}),
        "alerts_by_kpi": {k: int(sum(
            robust_flags[k][t] for t, r in enumerate(rows)
            if r["_offset"] >= WARMUP)) for k in KPIS},
        "events": event_results,
        "events_detected": (sum(1 for e in event_results
                                if e["detected"])
                            if scored else None),
        "seasonal_peak_days_scored": peak_days,
        "seasonal_peak_revenue_orders_alerts": peak_alerts,
        "kpi_means": {k: round(float(np.mean([r[k] for r in rows])), 2)
                      for k in KPIS},
        "total_revenue_pkr": (int(total_revenue)
                              if total_revenue == int(total_revenue)
                              else round(total_revenue, 2)),
        "total_orders": int(sum(r["orders"] for r in rows)),
        "note": ("SAMPLE fictional business; simulated alerts "
                 "only, no email/Slack sent." if scored else
                 "Unscored client run (no ground truth): alerts "
                 "are simulated log rows, no precision/recall "
                 "claimed."),
    }

    # ---- render output contents ----
    files = {}
    score_fields = ["date", "day_of_week", "is_month_start_peak"] + KPIS
    for k in KPIS:
        score_fields += [f"{k}_expected", f"{k}_z", f"{k}_ewma",
                         f"{k}_alert"]
    score_fields += ["max_abs_z", "any_alert", "worst_kpi"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=score_fields,
                       lineterminator="\r\n")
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
    files["daily_kpi_scores_SAMPLE.csv"] = buf.getvalue()

    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=ALERT_FIELDS,
                       lineterminator="\r\n")
    w.writeheader()
    w.writerows(alerts)
    files["alert_log_SAMPLE.csv"] = buf.getvalue()

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["method", "tp", "fp", "fn", "tn", "alerts",
                "precision", "recall", "false_alarm_rate",
                "peak_false_alarms", "sunday_false_alarms"])
    if scored:
        for name, ev in methods.items():
            w.writerow([name, ev["tp"], ev["fp"], ev["fn"], ev["tn"],
                        ev["alerts"], ev["precision"], ev["recall"],
                        ev["false_alarm_rate"],
                        ev["peak_false_alarms"],
                        ev["sunday_false_alarms"]])
    files["evaluation_SAMPLE.csv"] = buf.getvalue()

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["z_warn", "ewma_warn", "tp", "fp", "fn", "alerts",
                "precision", "recall", "false_alarm_rate"])
    for row in tuning:
        w.writerow([row["z_warn"], row["ewma_warn"], row["tp"],
                    row["fp"], row["fn"], row["alerts"],
                    row["precision"], row["recall"],
                    row["false_alarm_rate"]])
    files["threshold_tuning_SAMPLE.csv"] = buf.getvalue()

    files["anomaly_summary.json"] = json.dumps(summary, indent=2) + "\n"
    return files, summary


def main():
    try:
        rows = load_raw()
        labels, events = load_ground_truth(rows)
        files, summary = build_outputs(rows, labels, events)
    except ValueError as e:
        print(f"FAIL: {e}", file=sys.stderr)
        raise SystemExit(1)
    OUT.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        tmp = OUT / (name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="")
        os.replace(tmp, OUT / name)
    if summary["scored"]:
        r = summary["methods"]["robust_mad_ewma"]
        print(f"robust: TP{r['tp']} FP{r['fp']} FN{r['fn']} "
              f"precision {r['precision']} recall {r['recall']} "
              f"FAR {r['false_alarm_rate']}; alerts "
              f"{summary['alerts_total']} "
              f"({summary['alerts_by_severity']['critical']} "
              f"critical), incidents {summary['incidents']}, "
              f"events detected {summary['events_detected']}/"
              f"{summary['planted_events']}, peak alerts "
              f"{summary['seasonal_peak_revenue_orders_alerts']}")
    else:
        print(f"unscored client run (no ground truth): alerts "
              f"{summary['alerts_total']} "
              f"({summary['alerts_by_severity']['critical']} "
              f"critical), incidents {summary['incidents']}; no "
              "precision/recall claimed")


if __name__ == "__main__":
    main()
