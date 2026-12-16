#!/usr/bin/env python3
"""Build the P51 charts (matplotlib).

Scored SAMPLE run: all 4 charts. Unscored client run (no ground
truth): only charts 1-2 -- tuning/false-alarm charts need labels
and are skipped with a printed note, never drawn from stale data.
Every title number is derived from the summary/alert log.

1. kpi_series_alerts.png   revenue + margin series, alerts marked
2. control_chart_z.png     robust z + EWMA control chart (returns)
3. threshold_tuning.png    precision/recall vs warning threshold
4. false_alarms_by_method.png  false alarms + recall by method

Run: python3 src/build_charts.py (after src/analysis.py)
"""
import csv
import json
import math
import sys
from datetime import date
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs"
TEAL, RED, AMBER, GREY = "#0F766E", "#B91C1C", "#D97706", "#6B7280"
plt.rcParams.update({"figure.dpi": 150, "font.size": 9,
                     "axes.spines.top": False,
                     "axes.spines.right": False})


def read_csv(name):
    with (OUT / name).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def main():
    summary = json.loads((OUT / "anomaly_summary.json").read_text(
        encoding="utf-8"))
    scores = read_csv("daily_kpi_scores_SAMPLE.csv")
    alerts = read_csv("alert_log_SAMPLE.csv")
    tuning = read_csv("threshold_tuning_SAMPLE.csv")
    dates = [date.fromisoformat(r["date"]) for r in scores]
    scored = summary.get("scored", True)
    thr = summary["thresholds"]
    warm = next((dates[i] for i, r in enumerate(scores)
                 if r["revenue_pkr_z"]), dates[-1])
    sample_tag = " (SAMPLE)" if summary.get("sample") else ""

    # ---- 1: KPI series with alerts ----
    fig, axes = plt.subplots(2, 1, figsize=(10, 6), sharex=True)
    for ax, kpi, label, scale in (
            (axes[0], "revenue_pkr", "Revenue (PKR millions/day)", 1e6),
            (axes[1], "gross_margin_pct", "Gross margin (%/day)", 1)):
        vals = [float(r[kpi]) / scale for r in scores]
        exp = [float(r[f"{kpi}_expected"]) / scale
               if r[f"{kpi}_expected"] else None for r in scores]
        ax.plot(dates, vals, color=TEAL, lw=1.1, label="actual")
        ax.plot(dates, exp, color=GREY, lw=1.0, ls="--",
                label="calendar-adjusted expected")
        for sev, color, marker in (("warning", AMBER, "o"),
                                   ("critical", RED, "X")):
            pts = [(date.fromisoformat(a["date"]),
                    float(a["value"]) / scale) for a in alerts
                   if a["kpi"] == kpi and a["severity"] == sev]
            if pts:
                ax.scatter([p[0] for p in pts], [p[1] for p in pts],
                           color=color, marker=marker, s=55, zorder=5,
                           label=f"{sev} alert")
        ax.axvline(warm, color=GREY, lw=0.8, ls=":")
        ax.set_ylabel(label)
        ax.legend(loc="upper left", fontsize=8, ncol=4)
        ax.grid(alpha=0.25)
    fig.suptitle(f"{summary['business']}{sample_tag} — daily KPIs "
                 f"with robust alerts\n(dotted line = end of "
                 f"{summary['warmup_days']}-day warm-up; "
                 f"{summary['seasonal_peak_revenue_orders_alerts']} "
                 "revenue/orders alerts on month-start peak days)")
    axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(OUT / "kpi_series_alerts.png")
    plt.close(fig)

    # ---- 2: control chart, returns rate z + EWMA ----
    kpi = "returns_rate_pct"
    z = [float(r[f"{kpi}_z"]) if r[f"{kpi}_z"] else None for r in scores]
    ew = [float(r[f"{kpi}_ewma"]) if r[f"{kpi}_ewma"] else None
          for r in scores]
    fig, ax = plt.subplots(figsize=(10, 4.2))
    ax.plot(dates, z, color=GREY, lw=0.9, marker="o", ms=2.5,
            label="robust z (daily)")
    ax.plot(dates, ew, color=TEAL, lw=2.0, label="EWMA of clipped z")
    for y, lab, col in ((thr["z_warn"],
                         f"z warning +{thr['z_warn']}", AMBER),
                        (-thr["z_warn"],
                         f"z warning -{thr['z_warn']}", AMBER),
                        (thr["z_crit"],
                         f"z critical +{thr['z_crit']}", RED),
                        (thr["ewma_warn"],
                         f"EWMA warning +{thr['ewma_warn']}", TEAL)):
        ax.axhline(y, color=col, lw=0.9, ls="--")
        ax.text(dates[-1], y + 0.25, lab, color=col, fontsize=8,
                ha="right")
    ax.axhline(0, color="black", lw=0.7)
    zvals = [v for v in z if v is not None]
    ax.set_ylim(min(-thr["z_crit"] - 1, math.floor(min(zvals)) - 1),
                max(thr["z_crit"] + 1, math.ceil(max(zvals)) + 1))
    ax.set_ylabel("robust z")
    ret_alerts = [a for a in alerts if a["kpi"] == kpi]
    if ret_alerts:
        worst = max(ret_alerts, key=lambda a: abs(float(a["robust_z"])))
        first_ewma = next((a for a in ret_alerts
                           if a["rule_fired"] == "ewma"), None)
        detail = (f"worst alert {worst['date']}, "
                  f"z={float(worst['robust_z']):.1f}")
        if first_ewma:
            detail += (f"; first EWMA-rule alert "
                       f"{first_ewma['date']}")
    else:
        detail = "no returns-rate alerts"
    ax.set_title(f"Control chart — returns rate{sample_tag}: "
                 f"{detail}")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    ax.legend(loc="upper left", fontsize=8)
    ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(OUT / "control_chart_z.png")
    plt.close(fig)

    if not scored or not tuning:
        print("wrote 2 charts (unscored run: threshold-tuning and "
              "false-alarm charts need ground-truth labels and "
              "were skipped)")
        return

    # ---- 3: threshold tuning ----
    xs = [float(r["z_warn"]) for r in tuning]
    fig, ax = plt.subplots(figsize=(8, 4.2))
    ax.plot(xs, [float(r["precision"]) for r in tuning], "o-",
            color=TEAL, label="precision")
    ax.plot(xs, [float(r["recall"]) for r in tuning], "s-",
            color=AMBER, label="recall")
    ax.plot(xs, [float(r["false_alarm_rate"]) for r in tuning], "^-",
            color=RED, label="false-alarm rate")
    ax.axvline(thr["z_warn"], color=GREY, ls=":", lw=1.0)
    ax.annotate(f"chosen warning z={thr['z_warn']}",
                (thr["z_warn"], 0.62), fontsize=8, color=GREY)
    for r in tuning:
        ax.annotate(f"{r['alerts']} alerts",
                    (float(r["z_warn"]), float(r["precision"]) + 0.02),
                    fontsize=7.5, ha="center")
    ax.set_xlabel("warning threshold |robust z| "
                  f"(EWMA warning fixed {thr['ewma_warn']})")
    ax.set_ylabel("rate")
    ax.set_ylim(0, 1.08)
    ax.set_title(f"Threshold tuning on planted ground truth{sample_tag}")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(OUT / "threshold_tuning.png")
    plt.close(fig)

    # ---- 4: false alarms by method ----
    methods = summary["methods"]
    names = ["robust_mad_ewma", "mean_2sd", "mean_3sd", "fixed_20pct"]
    labels = ["Robust MAD+EWMA\n(calendar-adjusted)",
              "Naive mean ±2sd\n(trailing 28d, raw)",
              "Naive mean ±3sd\n(trailing 28d, raw)",
              "Fixed ±20%\nvs trailing mean"]
    fig, ax1 = plt.subplots(figsize=(9, 4.4))
    fps = [methods[m]["fp"] for m in names]
    bars = ax1.bar(labels, fps, color=[TEAL, AMBER, GREY, RED],
                   alpha=0.85)
    for bar, m in zip(bars, names):
        ax1.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 2,
                 f"{methods[m]['fp']} FP\n{methods[m]['peak_false_alarms']}"
                 f" on peaks, {methods[m]['sunday_false_alarms']} Sun",
                 ha="center", fontsize=8)
    ax1.set_ylabel("false alarms (KPI-days)")
    ax1.set_ylim(0, max(max(fps) * 1.25, 1))
    ax2 = ax1.twinx()
    ax2.plot(labels, [methods[m]["recall"] for m in names], "o-",
             color="black", lw=1.6, label="recall")
    for i, m in enumerate(names):
        ax2.annotate(f"recall {methods[m]['recall']:.2f}",
                     (i, methods[m]["recall"] + 0.03), ha="center",
                     fontsize=8)
    ax2.set_ylim(0, max(0.85, max(methods[m]["recall"] for m in names) * 1.2))
    ax2.set_ylabel("recall")
    ax1.set_title("False alarms vs recall by method — naive rules trip "
                  "on Sundays/peaks\nor (mean ±3sd) miss almost everything")
    ax1.grid(axis="y", alpha=0.25)
    fig.tight_layout()
    fig.savefig(OUT / "false_alarms_by_method.png")
    plt.close(fig)
    print("wrote 4 charts")


if __name__ == "__main__":
    main()
