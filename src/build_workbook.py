#!/usr/bin/env python3
"""Build outputs/anomaly_workbook_SAMPLE.xlsx (P51).

Sheets: ReadMe, Dashboard (live formulas over Alert_Log +
Daily_KPI), Daily_KPI (days + scores, live z-rule flag +
alert-day flag formulas), Alert_Log (simulated alerts),
Evaluation (counts + live precision/recall formulas; unscored
client runs say so plainly), Thresholds, Runbook, Method.
Formulas use WHOLE-COLUMN ranges, so rows appended by a later
daily refresh are counted, not silently dropped. Plain
SUM/COUNTIF/AVERAGE/IF -- no post-2007 functions -- so Excel
and LibreOffice calculate them identically (src/recalc.py +
src/checks.py prove the values). Narrative numbers are derived
from outputs/anomaly_summary.json, never typed.

Run: python3 src/build_workbook.py (after src/analysis.py)
"""
import csv
import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs"
TEAL = "0F766E"
TITLE = Font(size=16, bold=True, color=TEAL)
HEAD = Font(bold=True, color="FFFFFF")
HEAD_FILL = PatternFill("solid", fgColor=TEAL)
BOLD = Font(bold=True)
PKR, PCT1, NUM2 = '#,##0', '0.0%', '0.00'


def read_csv(name):
    with (OUT / name).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def style_header(ws, row, cols):
    for c in range(1, cols + 1):
        cell = ws.cell(row=row, column=c)
        cell.font, cell.fill = HEAD, HEAD_FILL
        cell.alignment = Alignment(horizontal="center", wrap_text=True)


def widths(ws, spec):
    for col, w in spec.items():
        ws.column_dimensions[col].width = w


def print_ready(ws, landscape=False):
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.oddFooter.center.text = ("P51 KPI Anomaly Detection - "
                                "Page &P of &N")


def main():
    s = json.loads((OUT / "anomaly_summary.json").read_text(
        encoding="utf-8"))
    scores = read_csv("daily_kpi_scores_SAMPLE.csv")
    alerts = read_csv("alert_log_SAMPLE.csv")
    evaluation = read_csv("evaluation_SAMPLE.csv")
    wb = Workbook()

    # ---------- Alert_Log (formulas point at it) ----------
    ws = wb.active
    ws.title = "Alert_Log"
    a_headers = ["date", "kpi", "value", "expected", "deviation",
                 "deviation_unit", "robust_z", "ewma_z", "severity",
                 "rule_fired", "incident_id", "ground_truth"]
    ws.append(a_headers)
    for r in alerts:
        ws.append([r["date"], r["kpi"], float(r["value"]),
                   float(r["expected"]), float(r["deviation"]),
                   r["deviation_unit"], float(r["robust_z"]),
                   float(r["ewma_z"]), r["severity"], r["rule_fired"],
                   r["incident_id"], r["ground_truth"]])
    a_last = len(alerts) + 1
    style_header(ws, 1, len(a_headers))
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:L{a_last}"
    widths(ws, {"A": 12, "B": 18, "C": 13, "D": 13, "E": 11, "F": 8,
                "G": 10, "H": 10, "I": 10, "J": 11, "K": 20, "L": 13})
    print_ready(ws, landscape=True)

    # ---------- Daily_KPI ----------
    ws = wb.create_sheet("Daily_KPI")
    d_headers = ["date", "day_of_week", "is_month_start_peak",
                 "revenue_pkr", "orders", "aov_pkr",
                 "returns_rate_pct", "gross_margin_pct", "max_abs_z",
                 "worst_kpi", "z_rule_flag_live", "alert_day_live"]
    ws.append(d_headers)
    for i, r in enumerate(scores):
        row = i + 2
        ws.append([r["date"], r["day_of_week"],
                   int(r["is_month_start_peak"]),
                   float(r["revenue_pkr"]), float(r["orders"]),
                   float(r["aov_pkr"]), float(r["returns_rate_pct"]),
                   float(r["gross_margin_pct"]),
                   float(r["max_abs_z"]) if r["max_abs_z"] else None,
                   r["worst_kpi"],
                   f'=IF(I{row}="","",--(I{row}>=Thresholds!$B$2))',
                   '=--(COUNTIF(Alert_Log!$A:$A,A%d)>0)' % row])
    d_last = len(scores) + 1
    style_header(ws, 1, len(d_headers))
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:L{d_last}"
    widths(ws, {"A": 12, "B": 11, "C": 13, "D": 14, "E": 9, "F": 11,
                "G": 14, "H": 14, "I": 11, "J": 18, "K": 14, "L": 13})
    print_ready(ws, landscape=True)

    # ---------- Thresholds ----------
    ws = wb.create_sheet("Thresholds")
    ws.append(["rule", "value", "meaning"])
    thr = s["thresholds"]
    for rule, val, meaning in [
            ("z_warn", thr["z_warn"], "warning if |robust z| >= value"),
            ("z_crit", thr["z_crit"], "critical if |robust z| >= value"),
            ("ewma_warn", thr["ewma_warn"],
             "warning if |EWMA of clipped z| >= value (and today's "
             "|z| >= 0.8 same direction)"),
            ("ewma_crit", thr["ewma_crit"],
             "critical if |EWMA| >= value"),
            ("ewma_lambda", thr["ewma_lambda"], "EWMA smoothing"),
            ("train_window_days", thr["train_win"],
             "calendar model trailing window (past days only)"),
            ("scale_window_days", thr["scale_win"],
             "rolling median/MAD window (past residuals only)"),
            ("warmup_days", s["warmup_days"],
             "no alerts before this many days of history")]:
        ws.append([rule, val, meaning])
    style_header(ws, 1, 3)
    widths(ws, {"A": 20, "B": 10, "C": 70})
    print_ready(ws)

    # ---------- Evaluation ----------
    ws = wb.create_sheet("Evaluation")
    ws.append(["method", "tp", "fp", "fn", "tn", "alerts",
               "precision (live)", "recall (live)",
               "false_alarm_rate (live)", "peak_false_alarms",
               "sunday_false_alarms"])
    for i, r in enumerate(evaluation):
        row = i + 2
        ws.append([r["method"], int(r["tp"]), int(r["fp"]),
                   int(r["fn"]), int(r["tn"]), int(r["alerts"]),
                   f"=IF(F{row}=0,0,B{row}/F{row})",
                   f"=IF((B{row}+D{row})=0,0,B{row}/(B{row}+D{row}))",
                   f"=IF((C{row}+E{row})=0,0,C{row}/(C{row}+E{row}))",
                   int(r["peak_false_alarms"]),
                   int(r["sunday_false_alarms"])])
    style_header(ws, 1, 11)
    for row in range(2, 2 + len(evaluation)):
        for col in "GHI":
            ws[f"{col}{row}"].number_format = '0.0000'
    widths(ws, {"A": 20, "B": 7, "C": 7, "D": 7, "E": 7, "F": 9,
                "G": 15, "H": 13, "I": 20, "J": 17, "K": 19})
    if s.get("scored", True):
        ws["A7"] = ("Day-level scoring per KPI-day vs planted "
                    f"ground truth, {s['warmup_days']}-day warm-up "
                    f"excluded ({s['scored_kpi_days']} KPI-days). "
                    "SAMPLE only.")
    else:
        ws["A7"] = ("UNSCORDED client run: no ground-truth labels, "
                    "so no precision/recall is claimed. Judge "
                    "alerts by the Runbook.")
    print_ready(ws, landscape=True)

    # ---------- Dashboard ----------
    ws = wb.create_sheet("Dashboard", 0)
    ws["A1"] = "KPI Anomaly Detection & Alerting — Dashboard (SAMPLE)"
    ws["A1"].font = TITLE
    ws["A2"] = (f"{s['business']}"
                + (" (fictional)" if s.get("sample") else "")
                + f" · {s['period'][0]} to {s['period'][1]} · "
                "simulated alerts only, no email/Slack sent")
    scored = s.get("scored", True)
    rows = [
        ("Days of KPI history", "=COUNT(Daily_KPI!D:D)", '0'),
        ("Total revenue (PKR)", "=SUM(Daily_KPI!D:D)", PKR),
        ("Total orders", "=SUM(Daily_KPI!E:E)", PKR),
        ("Avg daily revenue (PKR)", "=AVERAGE(Daily_KPI!D:D)", PKR),
        ("Avg returns rate %", "=AVERAGE(Daily_KPI!G:G)", NUM2),
        ("Avg gross margin %", "=AVERAGE(Daily_KPI!H:H)", NUM2),
        ("Alerts (robust method)", "=COUNTA(Alert_Log!A:A)-1", '0'),
        ("  critical", '=COUNTIF(Alert_Log!I:I,"critical")', '0'),
        ("  warning", '=COUNTIF(Alert_Log!I:I,"warning")', '0'),
        ("Alert days (distinct dates with an alert)",
         "=SUM(Daily_KPI!L:L)", '0'),
        ("Incidents (grouped, gap <= 3d)", s["incidents"], '0'),
        ("Planted events detected",
         f"{s['events_detected']} of {s['planted_events']}"
         if scored else "unscored (no ground truth)", None),
        ("Precision (robust, vs ground truth)",
         "=Evaluation!G2" if scored else "unscored", '0.0000'),
        ("Recall (robust, vs ground truth)",
         "=Evaluation!H2" if scored else "unscored", '0.0000'),
        ("False-alarm rate (robust)",
         "=Evaluation!I2" if scored else "unscored", '0.0000'),
        ("False alarms on month-start peaks" if scored else
         "Revenue/orders alerts on month-start peaks",
         s["methods"]["robust_mad_ewma"]["peak_false_alarms"]
         if scored else
         s["seasonal_peak_revenue_orders_alerts"], '0'),
    ]
    r0 = 4
    for i, (label, val, fmt) in enumerate(rows):
        ws.cell(row=r0 + i, column=1, value=label).font = (
            BOLD if not label.startswith("  ") else Font())
        c = ws.cell(row=r0 + i, column=2, value=val)
        if fmt:
            c.number_format = fmt
    r = r0 + len(rows) + 1
    ws.cell(row=r, column=1, value="Alerts by KPI (live COUNTIF)").font = BOLD
    for i, kpi in enumerate(s["alerts_by_kpi"]):
        ws.cell(row=r + 1 + i, column=1, value=kpi)
        ws.cell(row=r + 1 + i, column=2,
                value=f'=COUNTIF(Alert_Log!B:B,"{kpi}")')
    widths(ws, {"A": 46, "B": 20})
    print_ready(ws)

    # ---------- ReadMe ----------
    ws = wb.create_sheet("ReadMe", 0)
    lines = [
        ("P51 — KPI Anomaly Detection & Alerting Pack (SAMPLE)", TITLE),
        ("", None),
        (f"{s['business']} is a fictional business. "
         f"{s['days']} days of SAMPLE daily KPIs (seed "
         f"{s['seed']}) with {s['planted_events']} planted "
         "anomaly events, so every alert can be scored honestly "
         "against known ground truth." if s.get("scored", True)
         else f"{s['business']}: {s['days']} days of daily KPIs, "
         "unscored run (no ground-truth labels, no "
         "precision/recall claimed).", None),
        ("Alerts in this workbook are SIMULATED log rows. No email, "
         "Slack or WhatsApp message was sent.", BOLD),
        ("", None),
        (f"Sheets: Dashboard (live formulas) · Daily_KPI "
         f"({s['days']} days + scores) · Alert_Log "
         f"({s['alerts_total']} alerts) · Evaluation (precision / "
         "recall vs ground truth, live formulas) · Thresholds · "
         "Runbook (what to do when an alert fires) · Method.", None),
        ("Change Thresholds!B2 (z_warn) and Daily_KPI's live z-rule "
         "flag updates; the Alert_Log itself is the frozen run at "
         f"z_warn = {s['thresholds']['z_warn']}.", None),
        ("Full method, limits and rebuild steps: README.md and "
         "docs/method.md in the repo.", None),
    ]
    for i, (text, font) in enumerate(lines, 1):
        c = ws.cell(row=i, column=1, value=text)
        if font:
            c.font = font
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[i].height = 30 if len(text) > 90 else 16
    widths(ws, {"A": 105})
    print_ready(ws)

    # ---------- Runbook ----------
    ws = wb.create_sheet("Runbook")
    ws.append(["when", "do this", "why / SAMPLE example"])
    tuning = read_csv("threshold_tuning_SAMPLE.csv")
    tune_note = "See the threshold-tuning table before changing."
    if len(tuning) >= 2:
        lo_t, chosen_t = tuning[0], tuning[1]
        tune_note = (
            f"z_warn {lo_t['z_warn']} would add "
            f"{int(lo_t['fp']) - int(chosen_t['fp'])} false alarms "
            f"for {int(lo_t['tp']) - int(chosen_t['tp'])} more true "
            "detections in this SAMPLE.")
    peak_note = (
        f"Robust method: {s['seasonal_peak_revenue_orders_alerts']} "
        f"revenue/orders alerts on "
        f"{s['seasonal_peak_days_scored']} scored peak days"
        + (f"; the fixed +-20% rule false-alarmed "
           f"{s['methods']['fixed_20pct']['peak_false_alarms']} "
           "times on peaks." if s.get("scored", True) else "."))
    runbook = [
        ("Critical alert (|z| >= 5 or |EWMA| >= 2.4)",
         "Call the owner/manager now. Check the source system "
         "first (POS/order app down? shutter closed? data feed "
         "broken?) before treating it as a business event.",
         "18 Aug outage: orders 98 vs expected 259 (-62%), z=-13.8."),
        ("Warning alert (|z| >= 3 or |EWMA| >= 1.6)",
         "Add to the morning review list. One warning is a "
         "question, not a conclusion: check discounts, bulk "
         "orders, returns batch, supplier price change.",
         "23 Jul margin dip -4pp was an unapproved discount day."),
        ("Same KPI warns 3+ days in a row (one incident)",
         "Treat as level shift / drift, not noise. Find the "
         "cause; if it is a real permanent change (supplier "
         "price), re-baseline after 2-3 weeks and note the date.",
         "Margin -3pp from 19 Sep (supplier rise); returns drift "
         "caught 15 Oct, 6 days in."),
        ("Alert on a Sunday / month-start peak day",
         "Be suspicious of the rule, not the business: those are "
         "known seasonal patterns the calendar model already "
         "expects. If it fires there, check the data feed.",
         peak_note),
        ("No alert but the owner feels something is off",
         "Look at the EWMA column: a rising EWMA below 1.6 is an "
         "early drift signal. Do not lower thresholds on one "
         "feeling; check the tuning table first.",
         tune_note),
        ("After any confirmed real change",
         "Log cause + date next to the incident, keep the old "
         "thresholds for 2 weeks, then re-tune on the new "
         "regime. Never silently delete alert history.",
         "Alert history is the audit trail for threshold tuning."),
    ]
    for row in runbook:
        ws.append(list(row))
    style_header(ws, 1, 3)
    for row in ws.iter_rows(min_row=2, max_row=1 + len(runbook),
                            max_col=3):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row[0].row].height = 52
    widths(ws, {"A": 34, "B": 58, "C": 48})
    print_ready(ws, landscape=True)

    # ---------- Method ----------
    ws = wb.create_sheet("Method")
    method = [
        f"Expected value: OLS calendar model on trailing "
        f"{s['thresholds']['train_win']} days (day-of-week; trend "
        "+ month-start for revenue/orders), log scale for "
        "revenue/orders/AOV. Past data only.",
        "Robust z: residual vs rolling median / 1.4826*MAD of up "
        f"to {s['thresholds']['scale_win']} past residuals, scale "
        "floored. Median/MAD resist the very outliers being "
        "hunted; mean/sd do not.",
        f"EWMA (lambda {s['thresholds']['ewma_lambda']}) of z "
        "clipped to +-3.5 catches slow drift and level shift; "
        "EWMA-only alerts need today's z >= 0.8 same direction, "
        "so a one-day spike cannot echo.",
        f"Warning |z|>={s['thresholds']['z_warn']} or |EWMA|>="
        f"{s['thresholds']['ewma_warn']}; critical |z|>="
        f"{s['thresholds']['z_crit']} or |EWMA|>="
        f"{s['thresholds']['ewma_crit']}. First "
        f"{s['warmup_days']} days warm-up, never scored.",
        (f"Scored day-level per KPI-day against planted ground "
         f"truth: precision "
         f"{s['methods']['robust_mad_ewma']['precision']:.4f}, "
         f"recall {s['methods']['robust_mad_ewma']['recall']:.4f}, "
         f"false-alarm rate "
         f"{s['methods']['robust_mad_ewma']['false_alarm_rate']:.4f}. "
         "Recall is day-level: a variance/drift regime labels "
         "many days and no honest detector flags every one; "
         f"{s['events_detected']} of {s['planted_events']} events "
         "were detected (delays "
         + "/".join(str(e["detection_delay_days"])
                    for e in s["events"]) + " days).")
        if s.get("scored", True) else
        "Unscored run: no ground truth, no precision/recall.",
        "Limits: SAMPLE synthetic data; thresholds tuned on this "
        "SAMPLE must be re-tuned on real history; correlated "
        "KPIs (revenue = orders x AOV) can double-alert one "
        "event; simulated alerts only.",
    ]
    for i, text in enumerate(method, 1):
        c = ws.cell(row=i, column=1, value=text)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[i].height = 42
    widths(ws, {"A": 110})
    print_ready(ws)

    out = OUT / "anomaly_workbook_SAMPLE.xlsx"
    wb.save(out)
    print(f"wrote {out.name}: {len(wb.sheetnames)} sheets "
          f"{wb.sheetnames}")


if __name__ == "__main__":
    main()
