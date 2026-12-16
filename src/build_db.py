#!/usr/bin/env python3
"""Build data/processed/kpi_anomaly.db (SQLite) from data/schema.sql
+ the SAMPLE raw CSVs + outputs/alert_log_SAMPLE.csv.

The .db is a local build artefact, NOT stored in the repo.
Run: python3 src/build_db.py (after generate_data + analysis)
"""
import csv
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from analysis import (EW_CRIT, EW_LAMBDA, EW_WARN, SCALE_WIN,  # noqa: E402
                      TRAIN_WIN, WARMUP, Z_CRIT, Z_WARN)

DB = ROOT / "data" / "processed" / "kpi_anomaly.db"


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def main():
    DB.parent.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    con.executescript((ROOT / "data" / "schema.sql").read_text(
        encoding="utf-8"))
    daily = read_csv(ROOT / "data" / "raw" / "daily_kpi_SAMPLE.csv")
    con.executemany(
        "INSERT INTO daily_kpi VALUES (?,?,?,?,?,?,?,?)",
        [(r["date"], r["day_of_week"], float(r["revenue_pkr"]),
          int(r["orders"]), float(r["aov_pkr"]),
          float(r["returns_rate_pct"]), float(r["gross_margin_pct"]),
          int(r["is_month_start_peak"])) for r in daily])
    alerts = read_csv(ROOT / "outputs" / "alert_log_SAMPLE.csv")
    con.executemany(
        "INSERT INTO alerts (date,kpi,value,expected,deviation,"
        "deviation_unit,robust_z,ewma_z,severity,rule_fired,"
        "incident_id,ground_truth) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(r["date"], r["kpi"], float(r["value"]), float(r["expected"]),
          float(r["deviation"]), r["deviation_unit"],
          float(r["robust_z"]), float(r["ewma_z"]), r["severity"],
          r["rule_fired"], r["incident_id"], r["ground_truth"])
         for r in alerts])
    thresholds = [
        ("z_warn", Z_WARN, "warning when |robust z| >= this"),
        ("z_crit", Z_CRIT, "critical when |robust z| >= this"),
        ("ewma_warn", EW_WARN, "warning when |EWMA of clipped z| >= this"),
        ("ewma_crit", EW_CRIT, "critical when |EWMA| >= this"),
        ("ewma_lambda", EW_LAMBDA, "EWMA smoothing factor"),
        ("train_window_days", TRAIN_WIN, "calendar model trailing window"),
        ("scale_window_days", SCALE_WIN, "MAD scale trailing window"),
        ("warmup_days", WARMUP, "no alerts / not scored before this day"),
    ]
    con.executemany("INSERT INTO thresholds VALUES (?,?,?)", thresholds)
    labels = read_csv(ROOT / "data" / "raw" /
                      "ground_truth_labels_SAMPLE.csv")
    con.executemany(
        "INSERT INTO ground_truth_labels VALUES (?,?,?,?,?)",
        [(r["date"], r["kpi"], int(r["is_anomaly"]), r["event_id"],
          int(r["is_month_start_peak"])) for r in labels])
    con.commit()
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("daily_kpi", "alerts", "thresholds",
                        "ground_truth_labels")}
    con.close()
    print(f"built {DB.name}: {counts}")


if __name__ == "__main__":
    main()
