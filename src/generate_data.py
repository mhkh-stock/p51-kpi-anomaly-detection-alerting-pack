#!/usr/bin/env python3
"""Generate the P51 SAMPLE data (seed 51, deterministic).

Sargodha General Wholesale is a FICTIONAL Pakistani wholesale
business. 180 days (1 Jun - 27 Nov 2026) of daily KPIs: revenue,
orders, average order value (AOV), returns rate, gross margin %.
Day-of-week seasonality (Sunday near-closed, Friday half day),
a month-start salary-week peak (1st-3rd, +22% orders -- NORMAL,
must not alert), a slow growth trend, and seven planted anomaly
events of known types so detection can be scored honestly:

  E1 spike            day 45   orders/revenue x1.65 (bulk order)
  E2 margin dip       day 52   gross margin -4.0pp (discount day)
  E3 returns spike    day 62   returns rate +4.0pp (bad batch)
  E4 outage/drop      day 78   orders/revenue x0.35 (shutter/system)
  E5 variance up      d95-115  AOV noise sigma x~3.4 (mixed order mix)
  E6 level shift      day 110+ gross margin -3.0pp (supplier price rise)
  E7 slow drift       d130-159 returns rate +0.08pp/day (quality slide)

Ground truth is written to data/raw/ground_truth_*.csv, clearly
marked SAMPLE. Day-level labels: single-day events label that day;
variance labels its 21 days; level shift labels the 21-day onset
window and drift labels the 30 drifting days + 6 adaptation days
-- after that the new level is the new normal a runbook
re-baselines to, so scoring it forever would punish adaptation.

Run: python3 src/generate_data.py   (SAMPLE only -- never on
real client data; it overwrites data/raw/)
"""
import csv
from datetime import date, timedelta
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
SEED, N = 51, 180
START = date(2026, 6, 1)
KPIS = ["revenue_pkr", "orders", "aov_pkr",
        "returns_rate_pct", "gross_margin_pct"]

EVENTS = [
    # id, type, kpis, start_idx, end_idx(label), magnitude, description
    ("E1", "spike", ["orders", "revenue_pkr"], 45, 45, "orders x1.65",
     "One bulk institutional order"),
    ("E2", "single_day_dip", ["gross_margin_pct"], 52, 52, "margin -4.0pp",
     "Unapproved discount day"),
    ("E3", "spike", ["returns_rate_pct"], 62, 62, "returns +4.0pp",
     "Bad batch returned by retailers"),
    ("E4", "drop_outage", ["orders", "revenue_pkr"], 78, 78, "orders x0.35",
     "Shutter / ordering-system outage day"),
    ("E5", "variance_increase", ["aov_pkr", "revenue_pkr"], 95, 115,
     "AOV noise sigma 4% -> ~13.6%",
     "Order mix turns erratic (mixed bulk/retail)"),
    ("E6", "level_shift", ["gross_margin_pct"], 110, 130, "margin -3.0pp",
     "Supplier price rise, permanent (label = 21d onset window)"),
    ("E7", "slow_drift", ["returns_rate_pct"], 130, 165,
     "returns +0.08pp/day x30d",
     "Slow quality slide (label = drift + 6d adaptation)"),
]


def generate():
    rng = np.random.default_rng(SEED)
    dates = [START + timedelta(days=i) for i in range(N)]
    dow = np.array([d.weekday() for d in dates])
    dowf = np.array([1.08, 1.10, 1.12, 1.10, 0.72, 0.95, 0.45])
    peak = np.array([1.22 if d.day <= 3 else 1.0 for d in dates])
    orders = (210 * dowf[dow] * peak * 1.0015 ** np.arange(N)
              * np.exp(rng.normal(0, 0.055, N)))
    aov = 18500 * 1.0004 ** np.arange(N) * np.exp(rng.normal(0, 0.04, N))
    returns = np.clip(2.2 + rng.normal(0, 0.35, N), 0.4, None)
    margin = 18.5 + rng.normal(0, 0.7, N)
    # planted anomalies (order matters for the RNG stream: keep fixed)
    orders[45] *= 1.65
    orders[78] *= 0.35
    margin[110:] -= 3.0
    returns[130:160] += 0.08 * np.arange(1, 31)
    returns[160:] += 2.4
    aov[95:116] *= np.exp(rng.normal(0, 0.13, 21))
    returns[62] += 4.0
    margin[52] -= 4.0
    orders_i = np.round(orders).astype(int)
    revenue = np.round(orders_i * aov / 10) * 10
    rows = []
    for i, d in enumerate(dates):
        rows.append({
            "date": d.isoformat(),
            "day_of_week": d.strftime("%a"),
            "revenue_pkr": int(revenue[i]),
            "orders": int(orders_i[i]),
            "aov_pkr": round(float(revenue[i] / orders_i[i]), 2),
            "returns_rate_pct": round(float(returns[i]), 2),
            "gross_margin_pct": round(float(margin[i]), 2),
            "is_month_start_peak": int(d.day <= 3),
        })
    labels = []
    lab = {(i, k): ("", 0) for i in range(N) for k in KPIS}
    for eid, _t, kpis, lo, hi, _m, _d in EVENTS:
        for k in kpis:
            for i in range(lo, hi + 1):
                lab[(i, k)] = (eid, 1)
    for i, d in enumerate(dates):
        for k in KPIS:
            eid, is_anom = lab[(i, k)]
            labels.append({"date": d.isoformat(), "kpi": k,
                           "is_anomaly": is_anom, "event_id": eid,
                           "is_month_start_peak": int(d.day <= 3)})
    return rows, labels


def main():
    RAW.mkdir(parents=True, exist_ok=True)
    rows, labels = generate()
    with (RAW / "daily_kpi_SAMPLE.csv").open("w", newline="",
                                             encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with (RAW / "ground_truth_labels_SAMPLE.csv").open(
            "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(labels[0]))
        w.writeheader()
        w.writerows(labels)
    with (RAW / "ground_truth_events_SAMPLE.csv").open(
            "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["event_id", "event_type", "kpis", "start_date",
                    "label_end_date", "magnitude", "description",
                    "note"])
        for eid, etype, kpis, lo, hi, mag, desc in EVENTS:
            w.writerow([eid, etype, ";".join(kpis),
                        (START + timedelta(days=lo)).isoformat(),
                        (START + timedelta(days=hi)).isoformat(),
                        mag, desc, "SAMPLE planted ground truth"])
    print(f"wrote {len(rows)} daily rows, {len(labels)} labels, "
          f"{len(EVENTS)} planted events (seed {SEED}, SAMPLE)")


if __name__ == "__main__":
    main()
