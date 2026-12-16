#!/usr/bin/env python3
"""Build outputs/anomaly_report_SAMPLE.pdf (reportlab, P51).

Run: python3 src/build_report.py (after analysis + charts)
"""
import csv
import json
import sys
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (Image, PageBreak, Paragraph,
                                SimpleDocTemplate, Spacer, Table,
                                TableStyle)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs"
TEAL = colors.HexColor("#0F766E")


def read_csv(name):
    with (OUT / name).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#6B7280"))
    canvas.drawString(15 * mm, 12 * mm,
                      "Sargodha General Wholesale (SAMPLE, fictional) "
                      "- P51 KPI Anomaly Detection")
    canvas.drawRightString(195 * mm, 12 * mm, f"Page {doc.page}")
    canvas.restoreState()


def styled_table(data, widths):
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), TEAL),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
         [colors.white, colors.HexColor("#F0FDF9")]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def main():
    s = json.loads((OUT / "anomaly_summary.json").read_text(
        encoding="utf-8"))
    if not s.get("scored", True):
        print("FAIL: the PDF report is the scored SAMPLE "
              "deliverable; this is an unscored client run with "
              "no ground truth, so no report was written (the "
              "previous PDF is untouched).", file=sys.stderr)
        raise SystemExit(1)
    evaluation = read_csv("evaluation_SAMPLE.csv")
    tuning = read_csv("threshold_tuning_SAMPLE.csv")
    m = s["methods"]["robust_mad_ewma"]
    styles = getSampleStyleSheet()
    h1, h2, body = styles["Title"], styles["Heading2"], styles["BodyText"]
    body.fontSize, body.leading = 10, 14.5
    story = [
        Paragraph("KPI Anomaly Detection &amp; Alerting Pack", h1),
        Paragraph("Sargodha General Wholesale (SAMPLE — fictional "
                  "business, synthetic data, seed 51) · "
                  f"{s['period'][0]} to {s['period'][1]} · "
                  f"{s['days']} days, 5 KPIs", body),
        Spacer(1, 4 * mm),
        Paragraph("What this is", h2),
        Paragraph(
            "A daily KPI watch that knows what a normal Sunday, "
            "Friday and month-start salary-week peak look like, so "
            "it only alerts when something is genuinely off. "
            f"{s['planted_events']} anomaly events were planted in "
            "the SAMPLE data "
            "(spike, discount-day margin dip, bad-batch returns "
            "spike, outage drop, variance increase, margin level "
            "shift, slow returns drift), so detection quality is "
            "measured against known ground truth instead of "
            "claimed. Alerts here are simulated log rows — no "
            "email, Slack or WhatsApp message was sent.", body),
        Paragraph("Headline results", h2),
        Paragraph(
            f"Robust method (calendar-adjusted expected value + "
            f"rolling median/MAD z-score + EWMA): "
            f"{s['alerts_total']} alerts "
            f"({s['alerts_by_severity']['critical']} critical, "
            f"{s['alerts_by_severity']['warning']} warning) in "
            f"{s['incidents']} incidents; all "
            f"{s['events_detected']} of {s['planted_events']} "
            f"planted events detected. Day-level scoring over "
            f"{s['scored_kpi_days']} KPI-days: precision "
            f"{m['precision']:.4f} ({m['tp']} true / {m['fp']} "
            f"false), recall {m['recall']:.4f} of "
            f"{s['labelled_anomaly_kpi_days']} labelled anomaly "
            f"KPI-days, false-alarm rate "
            f"{m['false_alarm_rate']:.4f}. Zero false alarms on "
            f"the {s['seasonal_peak_days_scored']} month-start "
            f"peak days. Total SAMPLE revenue PKR "
            f"{s['total_revenue_pkr']:,} on "
            f"{s['total_orders']:,} orders.", body),
        Paragraph("Planted events and detection delay", h2),
    ]
    data = [["Event", "Type", "Starts", "First alert", "Delay (days)",
             "Alert days"]]
    for e in s["events"]:
        data.append([e["event_id"], e["event_type"], e["start_date"],
                     e["first_alert_date"],
                     str(e["detection_delay_days"]),
                     str(e["alert_days_in_window"])])
    story.append(styled_table(data, [18 * mm, 38 * mm, 28 * mm,
                                     28 * mm, 28 * mm, 24 * mm]))
    story += [
        Spacer(1, 3 * mm),
        Paragraph(
            "Delays by event (days): "
            + ", ".join(f"{e['event_id']} {e['event_type']} "
                        f"{e['detection_delay_days']}"
                        for e in s["events"])
            + ". Single-day events alert fast; a variance increase "
            "and a slow drift take longer because individual days "
            "still look plausible — it is the spread / the "
            "accumulated EWMA that changes. Day-level recall is "
            f"{m['recall']:.4f} because regime events label many "
            "days and no honest detector flags every day of a "
            "drift or a variance regime; event-level detection "
            f"is {s['events_detected']} of {s['planted_events']}.",
            body),
        Paragraph("Why not a simple rule?", h2),
    ]
    data = [["Method", "TP", "FP", "FN", "Precision", "Recall",
             "False-alarm rate", "Peak FP", "Sunday FP"]]
    names = {"robust_mad_ewma": "Robust MAD+EWMA",
             "mean_2sd": "Naive mean ±2sd",
             "mean_3sd": "Naive mean ±3sd",
             "fixed_20pct": "Fixed ±20%"}
    for r in evaluation:
        data.append([names[r["method"]], r["tp"], r["fp"], r["fn"],
                     r["precision"], r["recall"],
                     r["false_alarm_rate"], r["peak_false_alarms"],
                     r["sunday_false_alarms"]])
    story.append(styled_table(data, [38 * mm, 12 * mm, 12 * mm,
                                     12 * mm, 24 * mm, 20 * mm,
                                     30 * mm, 18 * mm, 20 * mm]))
    story += [
        Spacer(1, 3 * mm),
        Paragraph(
            f"The fixed ±20% rule false-alarms "
            f"{s['methods']['fixed_20pct']['fp']} times — "
            f"{s['methods']['fixed_20pct']['peak_false_alarms']} "
            "on month-start peaks and "
            f"{s['methods']['fixed_20pct']['sunday_false_alarms']} "
            "on Sundays, i.e. it cries wolf on the calendar. "
            "Mean ±2sd still false-alarms on "
            f"{s['methods']['mean_2sd']['sunday_false_alarms']} "
            "Sundays. Mean ±3sd false-alarms "
            f"{s['methods']['mean_3sd']['fp']} times but its "
            "band is so wide (seasonality inflates the sd) that "
            f"recall is {s['methods']['mean_3sd']['recall']:.4f} "
            "— it misses the drift, the shift and most of "
            "everything else. The robust "
            "method removes the calendar first, then judges the "
            "residual with median/MAD, which the outliers "
            "themselves cannot inflate.", body),
        Image(str(OUT / "kpi_series_alerts.png"), width=180 * mm,
              height=108 * mm),
        PageBreak(),
        Paragraph("Threshold tuning", h2),
    ]
    data = [["Warning |z|", "Alerts", "TP", "FP", "Precision",
             "Recall", "False-alarm rate"]]
    for r in tuning:
        data.append([r["z_warn"], r["alerts"], r["tp"], r["fp"],
                     r["precision"], r["recall"],
                     r["false_alarm_rate"]])
    story.append(styled_table(data, [28 * mm, 22 * mm, 16 * mm,
                                     16 * mm, 28 * mm, 24 * mm,
                                     36 * mm]))
    story += [
        Spacer(1, 3 * mm),
        Paragraph(
            f"Recommended: warning |z| &gt;= "
            f"{s['thresholds']['z_warn']} or |EWMA| &gt;= "
            f"{s['thresholds']['ewma_warn']}; critical |z| &gt;= "
            f"{s['thresholds']['z_crit']} or |EWMA| &gt;= "
            f"{s['thresholds']['ewma_crit']}. The next stricter "
            f"row (z = {tuning[2]['z_warn']}) is the low-noise "
            f"option ({tuning[2]['fp']} false alarms instead of "
            f"{tuning[1]['fp']}, "
            f"{int(tuning[1]['tp']) - int(tuning[2]['tp'])} fewer "
            f"true detections); z = {tuning[0]['z_warn']} buys "
            f"recall with {tuning[0]['fp']} false alarms — alert "
            "fatigue territory. These thresholds were selected on "
            "this same SAMPLE, so the precision/recall above is "
            "in-sample: re-tune on real history before trusting "
            "any of these numbers.", body),
        Image(str(OUT / "threshold_tuning.png"), width=150 * mm,
              height=79 * mm),
        Image(str(OUT / "false_alarms_by_method.png"),
              width=165 * mm, height=81 * mm),
        Paragraph("Runbook (short form)", h2),
        Paragraph(
            "Critical: call the owner now; check the source "
            "system (POS/order app, shutter, data feed) before "
            "treating it as a business event. Warning: morning "
            "review list — one warning is a question, not a "
            "conclusion. Same KPI warning 3+ days = one incident: "
            "treat as shift/drift, find the cause, re-baseline "
            "after 2–3 weeks if the change is permanent and "
            "explained. Alert on a Sunday/peak day: suspect the "
            "data feed, not the business. Log cause and date "
            "against every incident; never delete alert history. "
            "Full runbook: workbook Runbook sheet and "
            "docs/method.md.", body),
        Paragraph("Honest limits", h2),
        Paragraph(
            "SAMPLE synthetic data for a fictional business; "
            "planted anomalies are cleaner than real ones. "
            "Thresholds were tuned on this SAMPLE and must be "
            "re-tuned on a client's own history (minimum ~6 "
            "weeks warm-up, ideally 6+ months). Revenue = orders "
            "× AOV, so one event can alert two KPIs — incidents "
            "group those. The detector adapts to a permanent "
            "level shift within ~3 weeks by design; the runbook "
            "re-baseline step is what makes that safe. No real "
            "alert channel is wired up: connecting email/Slack/"
            "WhatsApp is a deployment step, quoted separately.", body),
    ]
    out = OUT / "anomaly_report_SAMPLE.pdf"
    SimpleDocTemplate(str(out), pagesize=A4,
                      leftMargin=15 * mm, rightMargin=15 * mm,
                      topMargin=15 * mm, bottomMargin=16 * mm,
                      title="P51 KPI Anomaly Detection (SAMPLE)",
                      author="Hashir").build(story, onFirstPage=footer,
                                             onLaterPages=footer)
    print(f"wrote {out.name}")


if __name__ == "__main__":
    main()
