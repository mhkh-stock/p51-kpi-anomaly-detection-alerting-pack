#!/usr/bin/env python3
"""Verification suite for P51 -- independent recompute, 0 trust.

Re-reads the raw SAMPLE CSVs and re-implements the detector spec
(docs/method.md) with its own code (normal-equations OLS,
statistics.median), then cross-checks: every summary JSON field,
the scores/alert-log/evaluation/tuning CSVs cell by cell, the
SQLite table contents and the VALUES of all 10 SQL queries, the
LibreOffice-recalculated workbook (every dashboard cell,
evaluation counts, alert-log and daily cells, thresholds,
ReadMe/Runbook/Method text, whole-column formula ranges), the
PDF text, the README/PACKAGE-NOTE/method numbers (computed
needles), the LICENSE canonical blob, chart PNG dimensions, a
banned-term scan of repo text, a no-lookahead truncation
test, the seasonal-peak non-alert rule, and unit regressions:
MAD floor, EWMA anti-echo, input validation (zero/negative/
nan/inf/blank/garbage/duplicate/renamed/BOM), unsorted and
gapped (closed-day) input, derived AOV/day-of-week/peak flag,
flat no-alert data, unscored client mode, database preservation
on bad input, and run_all argument strictness. Prints total
checks and failures; exits non-zero on any failure.

Run: python3 src/checks.py (after the other run_all steps,
including src/recalc.py)
"""
import base64
import csv
import hashlib
import json
import math
import re
import sqlite3
import statistics
import struct
import subprocess
import sys
import tempfile
import zlib
from datetime import date
from pathlib import Path

import numpy as np
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
RAW, OUT = ROOT / "data" / "raw", ROOT / "outputs"
KPIS = ["revenue_pkr", "orders", "aov_pkr",
        "returns_rate_pct", "gross_margin_pct"]
LOG = {"revenue_pkr", "orders", "aov_pkr"}
WARM, TRAIN, SCALEW = 42, 84, 56

CHECKS = 0
FAILURES = []


def check(name, condition, detail=""):
    global CHECKS
    CHECKS += 1
    if not condition:
        FAILURES.append(f"{name}: {detail}")
        print(f"FAIL {name} {detail}")


def close(name, got, want, tol=0.01):
    check(name, got is not None and abs(float(got) - float(want)) <= tol,
          f"got {got}, want {want}")


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


# ---- independent detector (spec: docs/method.md) ----
def features(d, idx, kpi):
    row = [1.0, idx / 30.0 if kpi in LOG else 0.0]
    row += [1.0 if d.weekday() == wd else 0.0 for wd in range(1, 7)]
    row.append(1.0 if d.day <= 3 and kpi in
               ("revenue_pkr", "orders") else 0.0)
    return row


def ols_predict(X, y, x_new):
    """Normal equations with ridge-free solve (independent of
    analysis.py's lstsq path)."""
    XtX = X.T @ X
    beta = np.linalg.solve(XtX + 1e-10 * np.eye(X.shape[1]), X.T @ y)
    return float(x_new @ beta)


def my_scores(rows, kpi, z_warn=3.0, ew_warn=1.6):
    y = np.array([math.log(r[kpi]) if kpi in LOG else r[kpi]
                  for r in rows])
    X = np.array([features(r["_d"], i, kpi)
                  for i, r in enumerate(rows)])
    floor = 0.03 if kpi in LOG else 0.15
    out, past, ewma = [], [], 0.0
    for t in range(len(rows)):
        rec = {"expected": None, "z": None, "ewma": None,
               "alert": 0, "severity": "", "rule": ""}
        if t >= 20:
            lo = max(0, t - TRAIN)
            Xtr, ytr = X[lo:t], y[lo:t]
            # robust refit: drop training residuals > 4x MAD scale
            beta1 = np.linalg.solve(
                Xtr.T @ Xtr + 1e-10 * np.eye(X.shape[1]), Xtr.T @ ytr)
            rtr = ytr - Xtr @ beta1
            med_tr = statistics.median(rtr.tolist())
            scale_tr = max(1.4826 * statistics.median(
                [abs(v - med_tr) for v in rtr]), floor)
            keep = np.abs(rtr - med_tr) <= 4 * scale_tr
            if keep.sum() >= 30 and not keep.all():
                Xtr, ytr = Xtr[keep], ytr[keep]
            pred = ols_predict(Xtr, ytr, X[t])
            resid = float(y[t] - pred)
            if t >= WARM:
                window = past[-SCALEW:]
                med = statistics.median(window)
                mad = statistics.median([abs(v - med) for v in window])
                scale = max(1.4826 * mad, floor)
                z = (resid - med) / scale
                ewma = 0.3 * max(-3.5, min(3.5, z)) + 0.7 * ewma
                rec["expected"] = math.exp(pred) if kpi in LOG else pred
                rec["z"], rec["ewma"] = z, ewma
                z_hit = abs(z) >= z_warn
                ew_hit = (abs(ewma) >= ew_warn and abs(z) >= 0.8
                          and (z > 0) == (ewma > 0))
                if z_hit or ew_hit:
                    rec["alert"] = 1
                    rec["rule"] = "robust_z" if z_hit else "ewma"
                    rec["severity"] = ("critical"
                                       if abs(z) >= 5.0
                                       or abs(ewma) >= 2.4
                                       else "warning")
            past.append(resid)
        out.append(rec)
    return out


def my_naive(rows, kpi, kind):
    y = [r[kpi] for r in rows]
    flags = [0] * len(rows)
    for t in range(WARM, len(rows)):
        w = y[t - 28:t]
        mean = statistics.fmean(w)
        if kind == "fixed_20pct":
            flags[t] = int(abs(y[t] / mean - 1) > 0.20)
        else:
            sd = statistics.stdev(w)
            k = 2 if kind == "mean_2sd" else 3
            flags[t] = int(abs(y[t] - mean) > k * sd)
    return flags


def my_evaluate(flags, rows, labels):
    tp = fp = fn = tn = peak_fp = sun_fp = 0
    for kpi in KPIS:
        for t in range(WARM, len(rows)):
            anom = labels[(rows[t]["date"], kpi)][0]
            if flags[kpi][t] and anom:
                tp += 1
            elif flags[kpi][t]:
                fp += 1
                peak_fp += rows[t]["is_month_start_peak"]
                sun_fp += int(rows[t]["_d"].weekday() == 6)
            elif anom:
                fn += 1
            else:
                tn += 1
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "alerts": tp + fp,
            "precision": round(tp / (tp + fp), 4) if tp + fp else 0.0,
            "recall": round(tp / (tp + fn), 4) if tp + fn else 0.0,
            "false_alarm_rate": round(fp / (fp + tn), 4),
            "peak_false_alarms": peak_fp, "sunday_false_alarms": sun_fp}


def pdf_text(path):
    data = path.read_bytes()
    chunks = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.S):
        raw = m.group(1).strip()
        try:
            chunks.append(zlib.decompress(raw))
        except zlib.error:
            try:
                chunks.append(zlib.decompress(
                    base64.a85decode(raw, adobe=True)))
            except Exception:
                continue
    blob = b" ".join(chunks).decode("latin-1", "ignore")
    parts = re.findall(r"\((?:[^()\\]|\\.)*\)", blob)
    return " ".join(p[1:-1].replace("\\(", "(").replace("\\)", ")")
                    for p in parts)


def main():
    summary_path = OUT / "anomaly_summary.json"
    if summary_path.exists():
        pre = json.loads(summary_path.read_text(encoding="utf-8"))
        if not pre.get("scored", True):
            print("FAIL: checks.py verifies the scored SAMPLE "
                  "pack; the current outputs are an unscored "
                  "client run. Rebuild the SAMPLE "
                  "(python3 src/run_all.py) first.")
            sys.exit(1)
    rows = read_csv(RAW / "daily_kpi_SAMPLE.csv")
    for r in rows:
        r["_d"] = date.fromisoformat(r["date"])
        for k in KPIS:
            r[k] = float(r[k])
        r["is_month_start_peak"] = int(r["is_month_start_peak"])
    for r in rows:
        r["_offset"] = (r["_d"] - rows[0]["_d"]).days
    labels = {(r["date"], r["kpi"]): (int(r["is_anomaly"]),
                                      r["event_id"])
              for r in read_csv(RAW / "ground_truth_labels_SAMPLE.csv")}
    events = read_csv(RAW / "ground_truth_events_SAMPLE.csv")
    summary = json.loads((OUT / "anomaly_summary.json").read_text(
        encoding="utf-8"))
    n = len(rows)
    date_idx = {r["date"]: i for i, r in enumerate(rows)}

    # raw data sanity + AOV identity + peak flag
    check("180 days", n == 180, str(n))
    check("900 labels", len(labels) == 900, str(len(labels)))
    check("7 events", len(events) == 7)
    for r in rows:
        check(f"aov identity {r['date']}",
              abs(r["revenue_pkr"] / r["orders"] - r["aov_pkr"]) < 0.01)
        check(f"peak flag {r['date']}",
              r["is_month_start_peak"] == int(r["_d"].day <= 3))
        check(f"dow {r['date']}",
              r["day_of_week"] == r["_d"].strftime("%a"))

    scores = {k: my_scores(rows, k) for k in KPIS}
    flags = {k: [s["alert"] for s in scores[k]] for k in KPIS}
    methods = {"robust_mad_ewma": my_evaluate(flags, rows, labels)}
    for kind in ("mean_2sd", "mean_3sd", "fixed_20pct"):
        methods[kind] = my_evaluate(
            {k: my_naive(rows, k, kind) for k in KPIS}, rows, labels)

    # summary JSON vs recompute (every field)
    check("summary business", summary["business"] ==
          "Sargodha General Wholesale")
    check("summary sample/scored/seed",
          summary["sample"] is True and summary["scored"] is True
          and summary["seed"] == 51)
    check("summary period", summary["period"] ==
          [rows[0]["date"], rows[-1]["date"]])
    check("summary warmup", summary["warmup_days"] == WARM)
    check("summary planted", summary["planted_events"] == len(events))
    check("summary thresholds", summary["thresholds"] == {
        "z_warn": 3.0, "z_crit": 5.0, "ewma_warn": 1.6,
        "ewma_crit": 2.4, "ewma_lambda": 0.3, "train_win": 84,
        "scale_win": 56}, str(summary["thresholds"]))
    check("summary peak days", summary["seasonal_peak_days_scored"]
          == sum(1 for r in rows if r["_offset"] >= WARM
                 and r["is_month_start_peak"]))
    check("summary note", "SAMPLE" in summary["note"]
          and "simulated" in summary["note"])
    check("summary days", summary["days"] == n)
    check("summary scored", summary["scored_kpi_days"] == (n - WARM) * 5)
    check("summary labelled", summary["labelled_anomaly_kpi_days"] ==
          sum(v[0] for (d, _k), v in labels.items()
              if date_idx[d] >= WARM))
    for name, ev in methods.items():
        for field, want in ev.items():
            got = summary["methods"][name][field]
            if isinstance(want, float):
                close(f"summary {name}.{field}", got, want, 1e-9)
            else:
                check(f"summary {name}.{field}", got == want,
                      f"{got} != {want}")
    check("summary revenue", summary["total_revenue_pkr"] ==
          int(sum(r["revenue_pkr"] for r in rows)))
    check("summary orders", summary["total_orders"] ==
          int(sum(r["orders"] for r in rows)))
    for k in KPIS:
        close(f"summary mean {k}", summary["kpi_means"][k],
              round(statistics.fmean([r[k] for r in rows]), 2), 1e-9)
        check(f"summary alerts_by_kpi {k}",
              summary["alerts_by_kpi"][k] == sum(flags[k][WARM:]))

    # scores CSV cell by cell
    score_rows = read_csv(OUT / "daily_kpi_scores_SAMPLE.csv")
    check("scores rows", len(score_rows) == n)
    for t, sr in enumerate(score_rows):
        check(f"scores date {t}", sr["date"] == rows[t]["date"])
        check(f"scores dow/peak {sr['date']}",
              sr["day_of_week"] == rows[t]["day_of_week"]
              and int(sr["is_month_start_peak"])
              == rows[t]["is_month_start_peak"])
        for k in KPIS:
            close(f"scores value {sr['date']} {k}",
                  float(sr[k]), round(rows[t][k], 2), 1e-9)
            s = scores[k][t]
            check(f"scores alert {sr['date']} {k}",
                  int(sr[f"{k}_alert"]) == s["alert"])
            if s["z"] is None:
                check(f"scores warmup blank {sr['date']} {k}",
                      sr[f"{k}_z"] == "")
            else:
                close(f"scores z {sr['date']} {k}",
                      float(sr[f"{k}_z"]), round(s["z"], 3), 0.002)
                close(f"scores ewma {sr['date']} {k}",
                      float(sr[f"{k}_ewma"]), round(s["ewma"], 3), 0.002)
                close(f"scores expected {sr['date']} {k}",
                      float(sr[f"{k}_expected"]),
                      round(s["expected"], 2),
                      max(0.02, abs(s["expected"]) * 1e-6))
        check(f"scores any_alert {sr['date']}",
              int(sr["any_alert"]) ==
              int(any(flags[k][t] for k in KPIS)))
        zs = {k: abs(scores[k][t]["z"]) for k in KPIS
              if scores[k][t]["z"] is not None}
        if zs:
            close(f"scores max_abs_z {sr['date']}",
                  float(sr["max_abs_z"]),
                  round(max(zs.values()), 3), 0.002)
            check(f"scores worst_kpi {sr['date']}",
                  sr["worst_kpi"] == max(zs, key=zs.get))
        else:
            check(f"scores max blank {sr['date']}",
                  sr["max_abs_z"] == "" and sr["worst_kpi"] == "")

    # alert log vs recompute (incl. incident grouping)
    my_alerts = []
    for k in KPIS:
        last, incident = -99, 0
        for t in range(WARM, n):
            s = scores[k][t]
            if not s["alert"]:
                continue
            if t - last > 3:
                incident += 1
            last = t
            my_alerts.append((rows[t]["date"], k, s, f"{k}-{incident}"))
    my_alerts.sort(key=lambda a: (a[0], a[1]))
    alert_rows = read_csv(OUT / "alert_log_SAMPLE.csv")
    check("alert log rows", len(alert_rows) == len(my_alerts),
          f"{len(alert_rows)} != {len(my_alerts)}")
    check("summary alerts_total",
          summary["alerts_total"] == len(my_alerts))
    check("summary incidents", summary["incidents"] ==
          len({a[3] for a in my_alerts}))
    for ar, (d, k, s, inc) in zip(alert_rows, my_alerts):
        check(f"alert {d} {k}", ar["date"] == d and ar["kpi"] == k)
        check(f"alert severity {d} {k}", ar["severity"] == s["severity"])
        check(f"alert rule {d} {k}", ar["rule_fired"] == s["rule"])
        check(f"alert incident {d} {k}", ar["incident_id"] == inc)
        close(f"alert z {d} {k}", float(ar["robust_z"]),
              round(s["z"], 3), 0.002)
        row_t = rows[date_idx[d]]
        close(f"alert value {d} {k}", float(ar["value"]),
              round(row_t[k], 2), 1e-9)
        close(f"alert expected {d} {k}", float(ar["expected"]),
              round(s["expected"], 2),
              max(0.02, abs(s["expected"]) * 1e-6))
        want_dev = (round((row_t[k] / s["expected"] - 1) * 100, 2)
                    if k in LOG else round(row_t[k] - s["expected"], 2))
        close(f"alert deviation {d} {k}", float(ar["deviation"]),
              want_dev, 0.02)
        check(f"alert unit {d} {k}", ar["deviation_unit"] ==
              ("%" if k in LOG else "pp"))
        close(f"alert ewma {d} {k}", float(ar["ewma_z"]),
              round(s["ewma"], 3), 0.002)
        check(f"alert gt {d} {k}",
              ar["ground_truth"] == (labels[(d, k)][1] or "none"))
        check(f"alert simulated {d} {k}", ar["simulated_action"] ==
              "SIMULATED alert (no email/Slack sent) - "
              + ("call owner now, check source system"
                 if s["severity"] == "critical"
                 else "check in morning review"))
    sev = {x: sum(1 for a in my_alerts if a[2]["severity"] == x)
           for x in ("warning", "critical")}
    check("summary severity", summary["alerts_by_severity"] == sev)

    # events: detection + delay recomputed
    for e, se in zip(events, summary["events"]):
        lo, hi = date_idx[e["start_date"]], date_idx[e["label_end_date"]]
        hits = [t for t in range(lo, hi + 1)
                for k in e["kpis"].split(";") if flags[k][t]]
        check(f"event {e['event_id']} detected",
              se["detected"] == bool(hits))
        check(f"event {e['event_id']} delay",
              se["detection_delay_days"] ==
              (min(hits) - lo if hits else None))
        check(f"event {e['event_id']} fields",
              se["event_type"] == e["event_type"]
              and se["kpis"] == e["kpis"]
              and se["start_date"] == e["start_date"]
              and se["label_end_date"] == e["label_end_date"]
              and se["magnitude"] == e["magnitude"]
              and se["first_alert_date"] ==
              (rows[min(hits)]["date"] if hits else "")
              and se["alert_days_in_window"] == len(set(hits)))
    check("all events detected", summary["events_detected"] == 7)

    # seasonal peaks must not alert (revenue/orders, non-anomaly)
    peak_alerts = sum(flags[k][t] for k in ("revenue_pkr", "orders")
                      for t in range(WARM, n)
                      if rows[t]["is_month_start_peak"]
                      and not labels[(rows[t]["date"], k)][0])
    check("seasonal peak alerts == 0", peak_alerts == 0,
          str(peak_alerts))
    check("summary peak alerts",
          summary["seasonal_peak_revenue_orders_alerts"] == 0)

    # evaluation + tuning CSVs
    for er in read_csv(OUT / "evaluation_SAMPLE.csv"):
        ev = methods[er["method"]]
        for f in ("tp", "fp", "fn", "tn", "alerts",
                  "peak_false_alarms", "sunday_false_alarms"):
            check(f"eval csv {er['method']}.{f}",
                  int(er[f]) == ev[f])
        for f in ("precision", "recall", "false_alarm_rate"):
            close(f"eval csv {er['method']}.{f}", float(er[f]),
                  ev[f], 1e-9)
    for tr in read_csv(OUT / "threshold_tuning_SAMPLE.csv"):
        z_warn = float(tr["z_warn"])
        fl = {k: [s["alert"] for s in my_scores(rows, k, z_warn=z_warn)]
              for k in KPIS}
        ev = my_evaluate(fl, rows, labels)
        check(f"tuning z={z_warn} tp/fp/fn",
              (int(tr["tp"]), int(tr["fp"]), int(tr["fn"])) ==
              (ev["tp"], ev["fp"], ev["fn"]))
        close(f"tuning z={z_warn} precision", float(tr["precision"]),
              ev["precision"], 5e-5)
        close(f"tuning z={z_warn} recall", float(tr["recall"]),
              ev["recall"], 5e-5)
        check(f"tuning z={z_warn} alerts/tn",
              int(tr["alerts"]) == ev["alerts"])
        close(f"tuning z={z_warn} far",
              float(tr["false_alarm_rate"]),
              ev["false_alarm_rate"], 5e-5)
        close(f"tuning z={z_warn} ewma_warn",
              float(tr["ewma_warn"]), 1.6, 1e-9)

    # no-lookahead truncation test (analysis.py's own detector)
    sys.path.insert(0, str(ROOT / "src"))
    import analysis  # noqa: E402
    full_rows = analysis.load_raw()
    for cut in (60, 100, 140, 179):
        for k in KPIS:
            full = analysis.robust_scores(full_rows, k)
            trunc = analysis.robust_scores(full_rows[:cut], k)
            same = all(
                (a["z"] is None and b["z"] is None)
                or (a["z"] is not None and b["z"] is not None
                    and abs(a["z"] - b["z"]) < 1e-12
                    and a["alert"] == b["alert"])
                for a, b in zip(full[:cut], trunc))
            check(f"no lookahead cut={cut} {k}", same)

    # unit regressions: MAD floor + EWMA anti-echo
    flat = [dict(r) for r in rows]
    for r in flat:
        r["returns_rate_pct"] = 2.2
    flat[100]["returns_rate_pct"] = 2.35  # +0.15pp = exactly floor
    fs = my_scores(flat, "returns_rate_pct")
    check("mad floor caps z", fs[100]["z"] is not None
          and abs(fs[100]["z"]) <= 1.01, str(fs[100]["z"]))
    echo = [dict(r) for r in rows]
    for r in echo:
        r["returns_rate_pct"] = 2.2
    echo[80]["returns_rate_pct"] = 8.0  # one huge spike
    es = my_scores(echo, "returns_rate_pct")
    check("spike alerts same day", es[80]["alert"] == 1)
    check("no echo alerts after spike",
          all(es[t]["alert"] == 0 for t in range(81, 95)),
          str([t for t in range(81, 95) if es[t]["alert"]]))

    # SQLite tables + all 10 SQL queries, values checked
    db = ROOT / "data" / "processed" / "kpi_anomaly.db"
    check("db exists", db.exists())
    con = sqlite3.connect(db)
    for table, want in (("daily_kpi", 180), ("alerts", len(my_alerts)),
                        ("thresholds", 8),
                        ("ground_truth_labels", 900)):
        got = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        check(f"db {table} count", got == want, f"{got} != {want}")
    db_daily = con.execute(
        "SELECT * FROM daily_kpi ORDER BY date").fetchall()
    check("db daily rows match raw", len(db_daily) == n and all(
        r[0] == rows[i]["date"] and r[1] == rows[i]["day_of_week"]
        and abs(r[2] - rows[i]["revenue_pkr"]) < 1e-9
        and r[3] == int(rows[i]["orders"])
        and abs(r[4] - rows[i]["aov_pkr"]) < 1e-9
        and abs(r[5] - rows[i]["returns_rate_pct"]) < 1e-9
        and abs(r[6] - rows[i]["gross_margin_pct"]) < 1e-9
        and r[7] == rows[i]["is_month_start_peak"]
        for i, r in enumerate(db_daily)))
    db_alerts = con.execute(
        "SELECT date,kpi,value,expected,deviation,deviation_unit,"
        "robust_z,ewma_z,severity,rule_fired,incident_id,"
        "ground_truth FROM alerts ORDER BY date,kpi").fetchall()
    check("db alerts match log", len(db_alerts) == len(alert_rows)
          and all(
              r[0] == ar["date"] and r[1] == ar["kpi"]
              and abs(r[2] - float(ar["value"])) < 1e-9
              and abs(r[3] - float(ar["expected"])) < 1e-9
              and abs(r[6] - float(ar["robust_z"])) < 1e-9
              and r[8] == ar["severity"]
              and r[10] == ar["incident_id"]
              and r[11] == ar["ground_truth"]
              for r, ar in zip(db_alerts, alert_rows)))
    db_thr = dict(con.execute(
        "SELECT rule, value FROM thresholds").fetchall())
    check("db thresholds", db_thr == {
        "z_warn": 3.0, "z_crit": 5.0, "ewma_warn": 1.6,
        "ewma_crit": 2.4, "ewma_lambda": 0.3,
        "train_window_days": 84, "scale_window_days": 56,
        "warmup_days": 42}, str(db_thr))
    lab_anom = con.execute(
        "SELECT SUM(is_anomaly) FROM ground_truth_labels"
    ).fetchone()[0]
    check("db labels anomaly sum", lab_anom ==
          summary["labelled_anomaly_kpi_days"], str(lab_anom))
    sql = (ROOT / "sql" / "analysis_queries.sql").read_text(
        encoding="utf-8")
    queries, buf = [], ""
    for line in sql.splitlines(True):
        buf += line
        if sqlite3.complete_statement(buf):
            if "SELECT" in buf.upper():
                queries.append(buf)
            buf = ""
    check("10 sql queries", len(queries) == 10, str(len(queries)))
    results = [con.execute(q).fetchall() for q in queries]
    q1 = results[0][0]
    check("sql q1 days/revenue/orders",
          q1[0] == 180 and q1[1] == summary["total_revenue_pkr"]
          and q1[2] == summary["total_orders"])
    check("sql q2 dow rows", len(results[1]) == 7)
    for dow_row in results[1]:
        dow = dow_row[0]
        sel = [r for r in rows if r["day_of_week"] == dow]
        check(f"sql q2 {dow} values",
              dow_row[1] == len(sel)
              and dow_row[2] == round(statistics.fmean(
                  [r["revenue_pkr"] for r in sel]))
              and abs(dow_row[3] - round(statistics.fmean(
                  [r["orders"] for r in sel]), 1)) < 0.05,
              str(dow_row))
    sun = [r for r in results[1] if r[0] == "Sun"][0]
    wed = [r for r in results[1] if r[0] == "Wed"][0]
    check("sql q2 sunday < wednesday orders", sun[3] < wed[3])
    q3 = {r[0]: r for r in results[2]}
    check("sql q3 peak orders higher", q3[1][2] > q3[0][2])
    check("sql q3 counts", q3[0][1] + q3[1][1] == n
          and q3[1][1] == sum(r["is_month_start_peak"] for r in rows))
    close("sql q3 normal avg orders", q3[0][2],
          round(statistics.fmean([r["orders"] for r in rows
                                  if not r["is_month_start_peak"]]),
                1), 0.05)
    close("sql q3 peak avg orders", q3[1][2],
          round(statistics.fmean([r["orders"] for r in rows
                                  if r["is_month_start_peak"]]), 1), 0.05)
    check("sql q4 rolling rows", len(results[3]) == 180)
    check("sql q4 first row null baseline", results[3][0][2] is None)
    rev = [r["revenue_pkr"] for r in rows]
    t = 100
    close("sql q4 rolling mean28", results[3][t][3],
          round(statistics.fmean(rev[t - 28:t])), 1.0)
    close("sql q4 rolling sd28", results[3][t][4],
          round(statistics.pstdev(rev[t - 28:t])), 2.0)
    # Q5: scored range only, population sd (documented in the SQL)
    naive_rev = sum(1 for t in range(WARM, n)
                    if abs(rev[t] - statistics.fmean(rev[t - 28:t]))
                    > 2 * statistics.pstdev(rev[t - 28:t]))
    check("sql q5 naive revenue alerts", results[4][0][0] == naive_rev,
          f"{results[4][0][0]} != {naive_rev}")
    check("sql q6 alert count sum",
          sum(r[2] for r in results[5]) == len(my_alerts))
    for kpi_name, sev_name, cnt in results[5]:
        check(f"sql q6 {kpi_name} {sev_name}", cnt == sum(
            1 for a in alert_rows if a["kpi"] == kpi_name
            and a["severity"] == sev_name))
    check("sql q7 critical count", len(results[6]) == sev["critical"])
    crit_sorted = sorted(
        (a for a in alert_rows if a["severity"] == "critical"),
        key=lambda a: -abs(float(a["robust_z"])))
    check("sql q7 rows exact", all(
        r[0] == a["date"] and r[1] == a["kpi"]
        and abs(r[6] - float(a["robust_z"])) < 1e-9
        for r, a in zip(results[6], crit_sorted)))
    check("sql q8 incidents sum",
          sum(r[1] for r in results[7]) == summary["incidents"])
    for kpi_name, inc, days_ in results[7]:
        check(f"sql q8 {kpi_name}",
              inc == len({a["incident_id"] for a in alert_rows
                          if a["kpi"] == kpi_name})
              and days_ == sum(1 for a in alert_rows
                               if a["kpi"] == kpi_name))
    rob = methods["robust_mad_ewma"]
    q9 = results[8][0]
    check("sql q9 tp/fp/fn/tn", q9[:4] ==
          (rob["tp"], rob["fp"], rob["fn"], rob["tn"]), str(q9))
    close("sql q9 precision", q9[4], rob["precision"], 1e-9)
    close("sql q9 recall", q9[5], rob["recall"], 5e-5)
    close("sql q9 far", q9[6], rob["false_alarm_rate"], 5e-5)
    q10 = results[9][0]
    check("sql q10 peak/sunday/total fp",
          q10 == (rob["peak_false_alarms"],
                  rob["sunday_false_alarms"], rob["fp"]), str(q10))
    con.close()

    # workbook recalc values
    recalc = OUT / ".recalc" / "anomaly_workbook_SAMPLE.xlsx"
    check("recalc workbook exists (run src/recalc.py)",
          recalc.exists())
    if recalc.exists():
        wb = load_workbook(recalc, data_only=True)
        check("workbook sheets", wb.sheetnames ==
              ["ReadMe", "Dashboard", "Alert_Log", "Daily_KPI",
               "Thresholds", "Evaluation", "Runbook", "Method"],
              str(wb.sheetnames))
        dash = wb["Dashboard"]
        close("wb dashboard days", dash["B4"].value, 180)
        close("wb dashboard revenue", dash["B5"].value,
              summary["total_revenue_pkr"], 1)
        close("wb dashboard orders", dash["B6"].value,
              summary["total_orders"], 1)
        close("wb dashboard avg revenue", dash["B7"].value,
              summary["kpi_means"]["revenue_pkr"], 1)
        close("wb dashboard avg returns", dash["B8"].value,
              summary["kpi_means"]["returns_rate_pct"], 0.01)
        close("wb dashboard avg margin", dash["B9"].value,
              summary["kpi_means"]["gross_margin_pct"], 0.01)
        close("wb dashboard incidents", dash["B14"].value,
              summary["incidents"])
        check("wb dashboard events", dash["B15"].value ==
              f"{summary['events_detected']} of "
              f"{summary['planted_events']}",
              str(dash["B15"].value))
        close("wb dashboard peak fp", dash["B19"].value,
              rob["peak_false_alarms"])
        close("wb dashboard alerts", dash["B10"].value, len(my_alerts))
        close("wb dashboard critical", dash["B11"].value,
              sev["critical"])
        close("wb dashboard warning", dash["B12"].value, sev["warning"])
        alert_days = len({a[0] for a in my_alerts})
        close("wb dashboard alert days", dash["B13"].value, alert_days)
        close("wb dashboard precision", dash["B16"].value,
              rob["precision"], 5e-5)
        close("wb dashboard recall", dash["B17"].value,
              rob["recall"], 5e-5)
        close("wb dashboard far", dash["B18"].value,
              rob["false_alarm_rate"], 5e-5)
        for i, k in enumerate(KPIS):
            close(f"wb dashboard alerts {k}",
                  dash.cell(row=22 + i, column=2).value,
                  sum(flags[k][WARM:]))
        ev_ws = wb["Evaluation"]
        for i, name in enumerate(
                ("robust_mad_ewma", "mean_2sd", "mean_3sd",
                 "fixed_20pct")):
            ev = methods[name]
            close(f"wb eval {name} precision",
                  ev_ws.cell(row=2 + i, column=7).value,
                  ev["precision"], 5e-5)
            close(f"wb eval {name} recall",
                  ev_ws.cell(row=2 + i, column=8).value,
                  ev["recall"], 5e-5)
            close(f"wb eval {name} far",
                  ev_ws.cell(row=2 + i, column=9).value,
                  ev["false_alarm_rate"], 5e-5)
            check(f"wb eval {name} counts",
                  [ev_ws.cell(row=2 + i, column=c).value
                   for c in (2, 3, 4, 5, 6, 10, 11)] ==
                  [ev["tp"], ev["fp"], ev["fn"], ev["tn"],
                   ev["alerts"], ev["peak_false_alarms"],
                   ev["sunday_false_alarms"]])
        daily_ws = wb["Daily_KPI"]
        for t in range(n):
            zflag = int(any(scores[k][t]["z"] is not None
                            and abs(scores[k][t]["z"]) >= 3.0
                            for k in KPIS))
            got_z = daily_ws.cell(row=t + 2, column=11).value
            if scores["revenue_pkr"][t]["z"] is None:
                check(f"wb daily zflag warmup {t}", got_z in ("", None))
            else:
                close(f"wb daily zflag {rows[t]['date']}", got_z, zflag)
            close(f"wb daily alertday {rows[t]['date']}",
                  daily_ws.cell(row=t + 2, column=12).value,
                  int(any(flags[k][t] for k in KPIS)))
        check("wb alert log rows",
              wb["Alert_Log"].max_row == len(my_alerts) + 1)
        al_ws = wb["Alert_Log"]
        for i, ar in enumerate(alert_rows):
            r_ = i + 2
            check(f"wb alert log row {r_}",
                  al_ws.cell(row=r_, column=1).value == ar["date"]
                  and al_ws.cell(row=r_, column=2).value == ar["kpi"]
                  and abs(al_ws.cell(row=r_, column=3).value
                          - float(ar["value"])) < 1e-9
                  and abs(al_ws.cell(row=r_, column=7).value
                          - float(ar["robust_z"])) < 1e-9
                  and al_ws.cell(row=r_, column=9).value
                  == ar["severity"]
                  and al_ws.cell(row=r_, column=11).value
                  == ar["incident_id"])
        for t in range(n):
            check(f"wb daily values {rows[t]['date']}",
                  daily_ws.cell(row=t + 2, column=1).value
                  == rows[t]["date"]
                  and abs(daily_ws.cell(row=t + 2, column=4).value
                          - rows[t]["revenue_pkr"]) < 1e-9
                  and abs(daily_ws.cell(row=t + 2, column=5).value
                          - rows[t]["orders"]) < 1e-9)
        thr_ws = wb["Thresholds"]
        check("wb thresholds all",
              [thr_ws.cell(row=r_, column=2).value
               for r_ in range(2, 10)] ==
              [3.0, 5.0, 1.6, 2.4, 0.3, 84, 56, 42])
        readme_ws = " ".join(str(c.value) for row_ in
                             wb["ReadMe"].iter_rows()
                             for c in row_ if c.value)
        check("wb readme numbers",
              f"{len(my_alerts)} alerts" in readme_ws
              and "SIMULATED" in readme_ws
              and "No email" in readme_ws)
        runbook_ws = " ".join(str(c.value) for row_ in
                              wb["Runbook"].iter_rows()
                              for c in row_ if c.value)
        check("wb runbook peak note",
              f"{summary['seasonal_peak_revenue_orders_alerts']} "
              "revenue/orders alerts" in runbook_ws
              and "Call the owner" in runbook_ws)
        method_ws = " ".join(str(c.value) for row_ in
                             wb["Method"].iter_rows()
                             for c in row_ if c.value)
        check("wb method numbers",
              f"{rob['precision']:.4f}" in method_ws
              and f"{rob['recall']:.4f}" in method_ws)
        # whole-column formula ranges (appended rows must count)
        wb_f = load_workbook(OUT / "anomaly_workbook_SAMPLE.xlsx")
        dash_f = wb_f["Dashboard"]
        for cell in ("B4", "B5", "B6", "B7", "B8", "B9", "B10",
                     "B11", "B12", "B13"):
            formula = str(dash_f[cell].value)
            check(f"wb formula whole-column {cell}",
                  ":" in formula and "$" not in formula
                  and not any(ch.isdigit() for ch in
                              formula.split(":")[1].split(")")[0]),
                  formula)
        check("wb daily alert formula whole-column",
              "Alert_Log!$A:$A" in str(
                  wb_f["Daily_KPI"]["L2"].value))

    # charts exist and are real PNGs
    for name in ("kpi_series_alerts.png", "control_chart_z.png",
                 "threshold_tuning.png", "false_alarms_by_method.png"):
        p = OUT / name
        ok = p.exists() and p.stat().st_size > 10000 \
            and p.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        check(f"chart {name}", ok)
        if ok:
            width, height = struct.unpack(
                ">II", p.read_bytes()[16:24])
            check(f"chart {name} dims", width >= 1000
                  and height >= 500, f"{width}x{height}")

    # PDF + docs numbers (computed needles)
    needles = [f"{summary['total_revenue_pkr']:,}",
               f"{summary['total_orders']:,}",
               f"{rob['precision']:.4f}", f"{rob['recall']:.4f}",
               f"{rob['false_alarm_rate']:.4f}",
               str(len(my_alerts)), str(sev["critical"]),
               str(summary["incidents"])]
    text = pdf_text(OUT / "anomaly_report_SAMPLE.pdf")
    for needle in needles:
        check(f"pdf contains {needle!r}", needle in text)
    check("pdf simulated honesty", "simulated" in text.lower())
    tuning_rows = read_csv(OUT / "threshold_tuning_SAMPLE.csv")
    dow_avg = {d: round(statistics.fmean(
        [r["orders"] for r in rows if r["day_of_week"] == d]), 1)
        for d in ("Sun", "Wed")}
    peak_avg = round(statistics.fmean(
        [r["orders"] for r in rows if r["is_month_start_peak"]]), 1)
    norm_avg = round(statistics.fmean(
        [r["orders"] for r in rows
         if not r["is_month_start_peak"]]), 1)
    delays = "/".join(str(e["detection_delay_days"])
                      for e in summary["events"])
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in needles + [
            tuning_rows[2]["precision"], tuning_rows[0]["precision"],
            f"{methods['mean_3sd']['recall']:.4f}",
            str(methods["fixed_20pct"]["fp"]),
            str(methods["fixed_20pct"]["peak_false_alarms"]),
            str(methods["fixed_20pct"]["sunday_false_alarms"]),
            str(dow_avg["Sun"]), str(dow_avg["Wed"]),
            str(peak_avg), str(norm_avg),
            "takes **%s days**"
            % summary["events"][4]["detection_delay_days"],
            "caught in **%s days**"
            % summary["events"][6]["detection_delay_days"],
            "in-sample", "Sargodha", "seed 51", "No email"]:
        check(f"readme contains {needle!r}", needle in readme)
    package = (ROOT / "PACKAGE-NOTE.md").read_text(encoding="utf-8")
    for needle in ("$20", "$65", "$140", f"{rob['precision']:.4f}",
                   f"{rob['recall']:.4f}", delays, "simulated",
                   "in-sample"):
        check(f"package contains {needle!r}", needle in package)
    method = (ROOT / "docs" / "method.md").read_text(encoding="utf-8")
    for needle in ("runbook", "No lookahead",
                   f"{rob['precision']:.4f}", f"{rob['recall']:.4f}",
                   f"Why recall is {rob['recall']:.4f}",
                   f"precision {rob['precision']:.4f}, recall "
                   f"{rob['recall']:.4f}",
                   "in-sample", "unscored"):
        check(f"method contains {needle!r}",
              needle.lower() in method.lower())
    for needle in (str(methods["fixed_20pct"]["fp"]),
                   f"{methods['mean_3sd']['recall']:.4f}",
                   tuning_rows[0]["fp"], tuning_rows[2]["fp"]):
        check(f"pdf contains {needle!r}", needle in text)
    # no banned term anywhere in repo text (pattern built in
    # pieces so this file does not match itself)
    ai_re = re.compile(r"\b(" + "A" + "I|Chat" + "G" + "PT|Cla"
                       + "ude|G" + "PT|L" + "LM)\b")
    for path in sorted(ROOT.rglob("*")):
        if path.is_file() and path.suffix in (
                ".md", ".py", ".sql", ".txt", ".json", ".csv") \
                and ".recalc" not in str(path):
            hit = ai_re.search(path.read_text(
                encoding="utf-8", errors="ignore"))
            check(f"no banned term {path.relative_to(ROOT)}",
                  hit is None, hit.group(0) if hit else "")

    # LICENSE exact bytes
    lic = (ROOT / "LICENSE").read_bytes()
    check("license 270 bytes", len(lic) == 270, str(len(lic)))
    blob = hashlib.sha1(b"blob " + str(len(lic)).encode()
                        + b"\0" + lic).hexdigest()
    check("license canonical blob", blob.startswith("c21c637a"),
          blob)
    canonical = Path.home() / "workspace/your_files" / \
        "LICENSE-all-rights-reserved.txt"
    if canonical.exists():
        check("license matches canonical",
              hashlib.sha256(lic).hexdigest() ==
              hashlib.sha256(canonical.read_bytes()).hexdigest())

    # ---- input-validation + client-mode regressions ----
    raw_fields, raw_str = None, read_csv(RAW / "daily_kpi_SAMPLE.csv")
    with (RAW / "daily_kpi_SAMPLE.csv").open(
            newline="", encoding="utf-8") as fh:
        raw_fields = next(csv.reader(fh))

    def expect_reject(name, mutate, fields=None):
        trial = [dict(r) for r in raw_str]
        mutate(trial)
        try:
            analysis.validate_daily(fields or raw_fields, trial)
            check(name, False, "accepted bad input")
        except ValueError:
            check(name, True)

    expect_reject("reject zero orders",
                  lambda r: r[100].update(orders="0"))
    expect_reject("reject negative revenue",
                  lambda r: r[100].update(revenue_pkr="-5"))
    expect_reject("reject nan cell",
                  lambda r: r[100].update(returns_rate_pct="nan"))
    expect_reject("reject inf cell",
                  lambda r: r[100].update(revenue_pkr="inf"))
    expect_reject("reject blank cell",
                  lambda r: r[100].update(orders=""))
    expect_reject("reject garbage cell",
                  lambda r: r[100].update(orders="many"))
    expect_reject("reject fractional orders",
                  lambda r: r[100].update(orders="268.5"))
    expect_reject("reject duplicate date",
                  lambda r: r.append(dict(r[50])))
    expect_reject("reject inconsistent aov",
                  lambda r: r[100].update(aov_pkr="99999"))
    expect_reject("reject negative returns",
                  lambda r: r[100].update(returns_rate_pct="-1"))
    expect_reject("reject margin over 100",
                  lambda r: r[100].update(gross_margin_pct="150"))
    expect_reject("reject short history", lambda r: r.__delitem__(
        slice(30, None)))
    renamed = ["sales" if f == "revenue_pkr" else f
               for f in raw_fields]
    expect_reject("reject renamed header", lambda r: None,
                  fields=renamed)
    extra = raw_fields + ["branch"]
    expect_reject("reject unknown column",
                  lambda r: [x.update(branch="Lahore") for x in r],
                  fields=extra)

    def expect_accept(name, mutate, fields=None):
        trial = [dict(r) for r in raw_str]
        mutate(trial)
        try:
            return analysis.validate_daily(fields or raw_fields,
                                           trial)
        except ValueError as e:
            check(name, False, str(e))
            return None

    comma = expect_accept(
        "accept thousands commas",
        lambda r: r[100].update(revenue_pkr="4,000,000",
                                aov_pkr=str(4000000 / float(
                                    r[100]["orders"]))))
    check("comma value parsed", comma is not None
          and comma[100]["revenue_pkr"] == 4000000)
    no_aov_fields = [f for f in raw_fields if f != "aov_pkr"]
    derived = expect_accept(
        "derive missing aov",
        lambda r: [x.pop("aov_pkr") for x in r],
        fields=no_aov_fields)
    check("derived aov correct", derived is not None and abs(
        derived[0]["aov_pkr"]
        - derived[0]["revenue_pkr"] / derived[0]["orders"]) < 0.01)
    wrong_cal = expect_accept(
        "derive dow/peak over wrong file values",
        lambda r: [x.update(day_of_week="Mon",
                            is_month_start_peak="0") for x in r])
    check("derived dow/peak correct", wrong_cal is not None
          and wrong_cal[0]["day_of_week"] == "Mon"
          and wrong_cal[5]["day_of_week"] == "Sat"
          and wrong_cal[0]["is_month_start_peak"] == 1)
    reversed_rows = expect_accept("accept unsorted input",
                                  lambda r: r.reverse())
    check("unsorted sorted on load", reversed_rows is not None
          and reversed_rows[0]["date"] == rows[0]["date"]
          and reversed_rows[-1]["date"] == rows[-1]["date"])
    if reversed_rows is not None:
        sc_rev = analysis.robust_scores(reversed_rows, "orders")
        sc_fwd = analysis.robust_scores(
            analysis.load_raw(), "orders")
        check("unsorted scores identical",
              all(a["alert"] == b["alert"] and
                  (a["z"] is None) == (b["z"] is None)
                  for a, b in zip(sc_rev, sc_fwd)))
    gapped = expect_accept(
        "accept omitted closed Sundays",
        lambda r: r.__delitem__(slice(None)) or r.extend(
            [x for x in raw_str if x["day_of_week"] != "Sun"]))
    if gapped is not None:
        g_scores = analysis.robust_scores(gapped, "orders")
        check("gapped scores finite",
              all(s["z"] is None or math.isfinite(s["z"])
                  for s in g_scores)
              and any(s["z"] is not None for s in g_scores))
    with tempfile.TemporaryDirectory() as td:
        bom_path = Path(td) / "bom.csv"
        bom_path.write_bytes(b"\xef\xbb\xbf" + (
            RAW / "daily_kpi_SAMPLE.csv").read_bytes())
        try:
            bom_rows = analysis.load_raw(bom_path)
            check("BOM header loads", len(bom_rows) == n)
        except ValueError as e:
            check("BOM header loads", False, str(e))
        # unscored client mode + flat no-alert data
        client_files, client_summary = analysis.build_outputs(
            analysis.load_raw(), None, None)
        check("client mode unscored",
              client_summary["scored"] is False
              and client_summary["methods"] is None
              and client_summary["alerts_total"] == len(my_alerts))
        check("client evaluation header only",
              client_files["evaluation_SAMPLE.csv"].count("\n")
              == 1)
        flat_raw = [dict(r) for r in raw_str]
        for r in flat_raw:
            r.update(revenue_pkr="4000000", orders="250",
                     aov_pkr="16000", returns_rate_pct="2.2",
                     gross_margin_pct="18.5")
        flat_rows = analysis.validate_daily(raw_fields, flat_raw)
        flat_files, flat_summary = analysis.build_outputs(
            flat_rows, None, None)
        check("flat data zero alerts, no crash",
              flat_summary["alerts_total"] == 0
              and flat_files["alert_log_SAMPLE.csv"].count("\n")
              == 1)
        # stale / half ground truth is a loud error
        stale_dir = Path(td) / "raw"
        stale_dir.mkdir()
        (stale_dir / "ground_truth_labels_SAMPLE.csv").write_bytes(
            (RAW / "ground_truth_labels_SAMPLE.csv").read_bytes())
        try:
            analysis.load_ground_truth(analysis.load_raw(),
                                       stale_dir)
            check("half ground truth rejected", False)
        except ValueError:
            check("half ground truth rejected", True)
        # build_db preserves the good DB on bad input
        import build_db
        sentinel = Path(td) / "keep.db"
        sentinel.write_bytes(b"GOOD-DB-SENTINEL")
        bad_alerts = Path(td) / "alert_log_SAMPLE.csv"
        bad_alerts.write_text(
            (OUT / "alert_log_SAMPLE.csv").read_text(
                encoding="utf-8").replace(",warning,", ",oops,", 1),
            encoding="utf-8")
        try:
            build_db.build(db_path=sentinel, alert_path=bad_alerts)
            check("build_db bad input rejected", False)
        except ValueError:
            check("build_db bad input rejected", True)
        check("build_db preserved good DB",
              sentinel.read_bytes() == b"GOOD-DB-SENTINEL")
    # naive fixed-% rule with zero trailing mean must not crash
    zero_mean = [dict(r) for r in rows]
    for r in zero_mean:
        r["gross_margin_pct"] = 0.0
    zero_mean[100]["gross_margin_pct"] = 5.0
    check("naive zero-mean guard",
          analysis.naive_flags(zero_mean, "gross_margin_pct",
                               "fixed_20pct")[100] == 1)
    # run_all: mistyped flag is an error, never a SAMPLE regen
    raw_before = hashlib.sha256(
        (RAW / "daily_kpi_SAMPLE.csv").read_bytes()).hexdigest()
    bogus = subprocess.run(
        [sys.executable, str(ROOT / "src" / "run_all.py"),
         "--skip-generat"], capture_output=True, text=True)
    check("run_all unknown arg rejected", bogus.returncode != 0)
    check("run_all unknown arg left raw untouched", raw_before ==
          hashlib.sha256((RAW / "daily_kpi_SAMPLE.csv")
                         .read_bytes()).hexdigest())

    print(f"\n{CHECKS} checks, {len(FAILURES)} failures")
    if FAILURES:
        for f in FAILURES[:40]:
            print("FAIL", f)
        sys.exit(1)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
