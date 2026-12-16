# P51 — KPI Anomaly Detection & Alerting Pack: a daily KPI watch that knows what Sunday looks like

**Client (SAMPLE):** Sargodha General Wholesale — fictional Pakistani
wholesale business · **Period:** 1 Jun – 27 Nov 2026 (180 days, 5 KPIs)
· **Status: SAMPLE delivery on DEMO data**
**Tools:** Python (numpy) · SQLite · Excel live formulas · reportlab ·
matplotlib
**Deliverable:** `outputs/anomaly_workbook_SAMPLE.xlsx` (dashboard,
alert log, evaluation, thresholds, runbook) +
`outputs/anomaly_report_SAMPLE.pdf` + 4 charts + scored daily CSV +
alert log + evaluation/tuning CSVs

> ⚠️ **What this is and is not.** Sargodha General Wholesale is a
> fictional business and the 180 days of KPIs are demo data,
> generated (seed 51) with day-of-week seasonality, a month-start
> salary-week peak, and **7 planted anomaly events** so detection
> can be scored against known ground truth. No real business,
> person, phone or email is involved, and this is never claimed as
> real client work. The method — calendar-adjusted expected value,
> rolling median/MAD robust z, EWMA for drift, measured
> precision/recall — is the product.
>
> ⚠️ **Simulated alerts.** Every alert in this pack is a log row.
> **No email, Slack or WhatsApp message was sent.** Wiring a real
> alert channel is a deployment step (see PACKAGE-NOTE.md).

## Business question it answers

> "Every morning I look at yesterday's sales. Some days are low
> because it was Sunday, some are high because it was salary week.
> How do I get told only when something is *actually* wrong —
> a bad returns batch, a margin slide — without false alarms
> every weekend?"

Answer: model what each day *should* look like (day-of-week,
month-start peak, trend), then judge only the surprise, with
statistics the outliers themselves cannot inflate. In this SAMPLE
that catches **all 7 planted events**, with **precision 0.8857,
recall 0.5905, false-alarm rate 0.0137**, and **zero false alarms
on month-start peak days**.

## Findings (computed from the SAMPLE data)

- **The calendar is the biggest "anomaly".** Average orders by
  weekday run from 110.8 on Sunday to 276.9 on Wednesday; month-start peak days (1st–3rd) average 272.7 orders vs
  224.7 on normal days. Any rule that ignores this alerts on the
  calendar, not the business. Total SAMPLE revenue
  PKR 797,621,030 on 41,312 orders over 180 days.
- **7 planted events, 7 detected.** Spike (16 Jul, orders ×1.65),
  margin dip (23 Jul, −4.0pp), returns spike (2 Aug, +4.0pp,
  z = 16.4), outage drop (18 Aug, orders 98 vs expected 259,
  −62%, z = −13.8) and margin level shift (19 Sep, −3.0pp
  supplier rise) all alert **the same day (delay 0)**. The AOV
  variance increase (4–24 Sep) takes **4 days** — single days
  still look plausible, it is the spread that changed. The slow
  returns drift (+0.08pp/day from 9 Oct) is caught in **6 days**
  (15 Oct) by the EWMA accumulating small daily excesses, long
  before any single day looks dramatic.
- **70 alerts (19 critical, 51 warning) in 19 incidents** over
  690 scored KPI-days (42-day warm-up excluded): 62 true
  positives, 8 false positives, 43 missed labelled KPI-days.
  Day-level recall 0.5905 is honest, not weak: regime events
  (drift, variance, shift onset) label 105 KPI-days in total and
  no honest detector flags every day of a drift; event-level
  detection is 7/7.
- **Naive rules measured, not mocked.** Fixed ±20% vs trailing
  mean: 202 alerts, precision 0.2723, **147 false alarms — 22 on
  month-start peaks, 37 on Sundays**. Mean ±2sd (trailing 28d,
  raw): precision 0.5217, recall 0.2286, still 6 Sunday false
  alarms. Mean ±3sd: zero false alarms but recall collapses to
  **0.0952** — seasonality inflates the sd until the band
  swallows real events. The robust method beats all three on
  precision *and* recall simultaneously.
- **Seasonal peaks do not alert.** 12 scored month-start peak
  days × revenue/orders: **0 alerts**. The calendar model expects
  the salary-week uplift (planted +22%; observed peak average
  272.7 orders vs 224.7 normal), so it is not a surprise.
- **Threshold tuning is a table, not a guess.** Warning |z| = 2.5
  → 81 alerts, precision 0.8025, recall 0.6190. |z| = 3.0
  (chosen) → 70 alerts, 0.8857 / 0.5905. |z| = 3.5 → 62 alerts,
  precision 0.9355, recall 0.5524 (the low-noise option).
  |z| = 5.0 → precision 0.9818 but recall 0.5143 and warnings
  stop being early.

## The method (plainly stated)

Per KPI, **past data only — no lookahead anywhere** (verified by a
truncation test in `src/checks.py`: scores for day *t* are
identical whether or not later days exist):

1. **Calendar-adjusted expected value.** OLS on the trailing
   84 days: intercept + day-of-week dummies for every KPI, plus
   trend (revenue/orders/AOV) and a month-start dummy
   (revenue/orders), with one robust refit pass dropping
   training days with residuals > 4× the MAD scale (a past
   spike must not contaminate its weekday dummy and echo a
   week later). Log scale for revenue/orders/AOV, raw
   percentage points for returns/margin.
2. **Robust z-score.** Residual vs the rolling median of up to
   56 past residuals (22 available on the first scored day),
   scaled by 1.4826 × rolling MAD (floored so a quiet stretch
   cannot make z explode). Median/MAD resist the very outliers
   being hunted; mean/sd do not.
3. **EWMA for drift/shift.** EWMA (λ = 0.3) of z clipped to
   ±3.5. An EWMA-only alert also needs today's |z| ≥ 0.8 in the
   same direction, so a one-day spike cannot echo into alerts
   after it has passed.
4. **Alert rules.** Warning: |z| ≥ 3.0 or |EWMA| ≥ 1.6.
   Critical: |z| ≥ 5.0 or |EWMA| ≥ 2.4. First 42 days are
   warm-up (model training), never alerted, never scored.
   Consecutive alert days on one KPI (gap ≤ 3) group into one
   incident for the runbook.
5. **Scoring.** Day-level per KPI-day against the planted ground
   truth (`data/raw/ground_truth_labels_SAMPLE.csv`). Level
   shift labels its 21-day onset window and drift its 30 drifting
   days + 6 adaptation days — after that the new level is the new
   normal the runbook re-baselines to; scoring it forever would
   punish adaptation.

**Recommended thresholds:** warning |z| ≥ 3.0 / |EWMA| ≥ 1.6,
critical |z| ≥ 5.0 / |EWMA| ≥ 2.4 (low-noise alternative
|z| ≥ 3.5). **Runbook:** critical → call the owner now, check the
source system first; warning → morning review; same KPI warning
3+ days → one incident, treat as shift/drift, re-baseline after
2–3 weeks if explained and permanent; alert on a Sunday/peak day
→ suspect the data feed. Full runbook in `docs/method.md` and the
workbook Runbook sheet.

**Limits, stated upfront:** SAMPLE synthetic data — planted
anomalies are cleaner than real ones. The recommended thresholds
were selected from the tuning table on this same SAMPLE, so the
precision/recall above is **in-sample**, not a promise on new
data; thresholds must be re-tuned on the client's own history
(≥ 6 weeks warm-up, ideally 6+ months, including their own
peak season). Revenue =
orders × AOV, so one event can alert two KPIs; incidents group
those. The detector adapts to a permanent level shift within
~3 weeks by design — the runbook re-baseline step makes that
safe, skipping it does not. A slow drift slower than
~0.05pp/day, or a variance change in a noisy KPI, will take
longer than 6/4 days. No real alert channel is wired up.

## What is inside

| File | What it does |
|---|---|
| `outputs/anomaly_workbook_SAMPLE.xlsx` | The deliverable: ReadMe + Dashboard (live COUNTIFS/SUMIFS) + Daily_KPI (180 days, scores, live flag formulas) + Alert_Log (70 alerts) + Evaluation (live precision/recall) + Thresholds + Runbook + Method |
| `outputs/anomaly_report_SAMPLE.pdf` | The deliverable: report — headlines, event/delay table, method comparison, tuning, runbook, limits |
| `outputs/kpi_series_alerts.png` / `control_chart_z.png` / `threshold_tuning.png` / `false_alarms_by_method.png` | 4 charts: KPI series with alerts, returns control chart, tuning curves, false alarms vs recall by method |
| `outputs/daily_kpi_scores_SAMPLE.csv` | 180 days × 5 KPIs with expected value, robust z, EWMA, alert flag per KPI |
| `outputs/alert_log_SAMPLE.csv` | 70 simulated alerts: value vs expected, deviation, z, EWMA, severity, rule, incident, simulated action |
| `outputs/evaluation_SAMPLE.csv` / `threshold_tuning_SAMPLE.csv` | Precision/recall/false-alarm rate per method; tuning sweep |
| `outputs/anomaly_summary.json` | Machine-readable headline numbers — every other file reads it |
| `docs/method.md` | Detector spec, scoring definitions, alert runbook, re-tuning guide, limits |
| `data/raw/daily_kpi_SAMPLE.csv` + `ground_truth_*.csv` | SAMPLE daily KPIs + planted ground truth, clearly marked (see `data/README.md`) |
| `data/processed/kpi_anomaly.db` | Built database (SQLite — generated locally; NOT stored in the repo) |
| `data/schema.sql` | `daily_kpi`, `alerts`, `thresholds`, `ground_truth_labels` DDL + views |
| `sql/analysis_queries.sql` | 10 queries: DOW profile, peak vs normal, rolling 7/28d stats (past-only windows), naive rule in SQL, alert counts, precision/recall in SQL |
| `src/generate_data.py` | Makes the SAMPLE data + ground truth (seed 51; NOT run on real client data) |
| `src/analysis.py` | The detectors (robust + naive comparators), evaluation, alert log, summary JSON |
| `src/build_db.py` | Schema → validated SQLite load |
| `src/build_charts.py` / `build_workbook.py` / `build_report.py` | 4 charts; workbook with live formulas; PDF report |
| `src/recalc.py` | Recalculates the workbook in LibreOffice (headless) |
| `src/checks.py` | Verification suite — independent recompute incl. no-lookahead truncation test, input-validation and client-mode regressions, SQL values, workbook recalc, PDF, README |
| `src/run_all.py` | One-command rebuild + checks |
| `requirements.txt` | Pinned: `openpyxl==3.1.2`, `reportlab==5.0.1`, `matplotlib==3.8.4`, `numpy==1.26.4` (Python 3.12) |

## How it fits together

```
daily KPIs ──▶ calendar model (trailing 84d, past only) ──▶ expected value
                                                              │ residual
              alert log ◀── warning/critical rules ◀── robust z (median/MAD)
              runbook   ◀── incidents (gap <= 3d)    ◀── EWMA of clipped z
              scoring   ◀── planted ground truth (SAMPLE only)
```

## Rebuild

```
python3 src/run_all.py            # regenerates the SAMPLE data (seed 51)
python3 src/run_all.py --skip-generate   # client file already in data/raw
```

Never run the default rebuild on real client data: the first step
regenerates the SAMPLE CSVs and would overwrite them. Unknown
arguments to `run_all.py` are an error, so a mistyped
`--skip-generate` cannot do that by accident.

Client mode (`--skip-generate`): put the client's daily file at
`data/raw/daily_kpi_SAMPLE.csv` (same columns; `aov_pkr`,
`day_of_week`, `is_month_start_peak` may be omitted and are
derived) and remove both ground-truth files. The detector,
database, series/control charts and workbook regenerate as an
**unscored** run — no precision/recall is claimed, the PDF
report and evaluation/tuning tables (the scored SAMPLE
deliverable) are not regenerated, and alerts are judged by the
runbook. Input is validated before anything is written: one row
per business day (closed days omitted, never zero rows),
revenue/orders/AOV positive and finite, no duplicate dates,
AOV must equal revenue/orders when supplied. A stale or
half-present ground-truth pair is a loud error, never scored
against by accident. See `docs/method.md` §7.
