#!/usr/bin/env python3
"""Build data/processed/kpi_anomaly.db (SQLite) from data/schema.sql
+ the raw CSVs + outputs/alert_log_SAMPLE.csv.

Every input is validated first and the database is built in a
temporary file, then atomically replaced -- a bad input can
never destroy the previous good database. The .db is a local
build artefact, NOT stored in the repo. Ground-truth labels are
loaded when present; an unscored client run (both ground-truth
files absent) builds with an empty labels table.

Run: python3 src/build_db.py (after generate_data + analysis)
"""
import csv
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from analysis import (ALERT_FIELDS, EW_CRIT, EW_LAMBDA, EW_WARN,  # noqa: E402
                      KPIS, SCALE_WIN, TRAIN_WIN, WARMUP, Z_CRIT,
                      Z_WARN, load_ground_truth, load_raw,
                      parse_number, read_table)

DB = ROOT / "data" / "processed" / "kpi_anomaly.db"


def load_alerts(path, valid_dates):
    fields, raw = read_table(path)
    if fields != ALERT_FIELDS:
        raise ValueError(f"{path.name}: unexpected columns {fields}")
    alerts, seen = [], set()
    for i, r in enumerate(raw, start=2):
        where = f"{path.name} line {i}"
        if r["date"] not in valid_dates:
            raise ValueError(f"{where}: alert date {r['date']} not "
                             "in the daily KPI file")
        if r["kpi"] not in KPIS:
            raise ValueError(f"{where}: unknown kpi {r['kpi']!r}")
        if (r["date"], r["kpi"]) in seen:
            raise ValueError(f"{where}: duplicate alert for "
                             f"{r['date']} {r['kpi']}")
        seen.add((r["date"], r["kpi"]))
        if r["severity"] not in ("warning", "critical"):
            raise ValueError(f"{where}: bad severity "
                             f"{r['severity']!r}")
        if r["rule_fired"] not in ("robust_z", "ewma"):
            raise ValueError(f"{where}: bad rule_fired "
                             f"{r['rule_fired']!r}")
        if r["deviation_unit"] not in ("%", "pp"):
            raise ValueError(f"{where}: bad deviation_unit "
                             f"{r['deviation_unit']!r}")
        alerts.append((
            r["date"], r["kpi"],
            parse_number(r["value"], f"{where} value"),
            parse_number(r["expected"], f"{where} expected"),
            parse_number(r["deviation"], f"{where} deviation"),
            r["deviation_unit"],
            parse_number(r["robust_z"], f"{where} robust_z"),
            parse_number(r["ewma_z"], f"{where} ewma_z"),
            r["severity"], r["rule_fired"], r["incident_id"],
            r["ground_truth"]))
    return alerts


def build(db_path=DB, raw_dir=None, alert_path=None, schema_path=None):
    """Validate everything, build to a temp file beside db_path,
    then atomically replace. Raises ValueError before touching
    db_path on any bad input. Returns table counts."""
    raw_dir = raw_dir or ROOT / "data" / "raw"
    alert_path = alert_path or ROOT / "outputs" / "alert_log_SAMPLE.csv"
    schema_path = schema_path or ROOT / "data" / "schema.sql"
    daily = load_raw(raw_dir / "daily_kpi_SAMPLE.csv")
    labels, _events = load_ground_truth(daily, raw_dir)
    alerts = load_alerts(alert_path, {r["date"] for r in daily})
    schema = schema_path.read_text(encoding="utf-8")
    thresholds = [
        ("z_warn", Z_WARN, "warning when |robust z| >= this"),
        ("z_crit", Z_CRIT, "critical when |robust z| >= this"),
        ("ewma_warn", EW_WARN,
         "warning when |EWMA of clipped z| >= this"),
        ("ewma_crit", EW_CRIT, "critical when |EWMA| >= this"),
        ("ewma_lambda", EW_LAMBDA, "EWMA smoothing factor"),
        ("train_window_days", TRAIN_WIN,
         "calendar model trailing window"),
        ("scale_window_days", SCALE_WIN,
         "MAD scale trailing window"),
        ("warmup_days", WARMUP,
         "no alerts / not scored before this day"),
    ]
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_name(db_path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    try:
        con = sqlite3.connect(tmp)
        try:
            con.execute("PRAGMA foreign_keys = ON")
            con.executescript(schema)
            con.executemany(
                "INSERT INTO daily_kpi VALUES (?,?,?,?,?,?,?,?)",
                [(r["date"], r["day_of_week"], r["revenue_pkr"],
                  int(r["orders"]), r["aov_pkr"],
                  r["returns_rate_pct"], r["gross_margin_pct"],
                  r["is_month_start_peak"]) for r in daily])
            con.executemany(
                "INSERT INTO alerts (date,kpi,value,expected,"
                "deviation,deviation_unit,robust_z,ewma_z,severity,"
                "rule_fired,incident_id,ground_truth) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", alerts)
            con.executemany("INSERT INTO thresholds VALUES (?,?,?)",
                            thresholds)
            if labels is not None:
                peak = {r["date"]: r["is_month_start_peak"]
                        for r in daily}
                con.executemany(
                    "INSERT INTO ground_truth_labels "
                    "VALUES (?,?,?,?,?)",
                    [(d, k, anom, eid, peak[d])
                     for (d, k), (anom, eid) in sorted(labels.items())])
            con.commit()
            counts = {t: con.execute(
                f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("daily_kpi", "alerts", "thresholds",
                          "ground_truth_labels")}
        finally:
            con.close()
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    os.replace(tmp, db_path)
    return counts


def main():
    try:
        counts = build()
    except (ValueError, sqlite3.Error) as e:
        print(f"FAIL: {e} (existing database left untouched)",
              file=sys.stderr)
        raise SystemExit(1)
    print(f"built {DB.name}: {counts}")


if __name__ == "__main__":
    main()
