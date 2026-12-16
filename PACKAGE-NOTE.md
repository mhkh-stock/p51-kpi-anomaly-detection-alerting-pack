# P51 — Package Note (Fiverr-ready)

**Gig title:** I will build a KPI anomaly detection and alerting system for your daily sales data — alerts only when something is really wrong, not every Sunday

**What the client gets:** a daily KPI watch for revenue, orders,
average order value, returns rate and gross margin (or their own
4–6 KPIs) that first learns what a normal day looks like —
day-of-week pattern, month-start/salary-week peaks, trend — then
judges only the surprise, using a rolling median/MAD robust
z-score plus an EWMA drift detector. Warning/critical alert
rules with thresholds tuned and *measured* on their own history
(precision/recall/false-alarm table, not a guess), an alert log
with value-vs-expected and severity, incidents grouped so one
problem is one conversation, a plain-English runbook (what to do
when an alert fires), an Excel workbook with live-formula
dashboard, a PDF report, charts, and the Python + SQL pipeline
they can rerun daily. Naive rules (fixed ±20%, mean ±2sd/±3sd)
are benchmarked on their data so they can see exactly how many
false alarms the robust method saves them.

**Honest note (in the repo, stated plainly):** this is a sample
delivery on synthetic data — Sargodha General Wholesale, a
fictional business, 180 days, with 7 anomaly events planted on
purpose (spike, outage, level shift, slow drift, variance
increase, returns spike, margin dip) so detection can be scored
against known ground truth. The skill and the method are real,
the business is not. The sample proves the method works: all
7 events detected (delays 0/0/0/0/4/0/6 days), precision 0.8857,
recall 0.5905 day-level, false-alarm rate 0.0137, zero false
alarms on month-start peaks — versus 147 false alarms for a
fixed ±20% rule. One more honest limit, stated in the repo:
alerts in the sample are simulated log rows; no email/Slack/
WhatsApp was sent. Wiring a real channel is part of a paid
deployment, and thresholds are always re-tuned on the client's
own history before go-live (the sample precision/recall is
in-sample: thresholds were selected on the same sample they are
scored on).

## Tiers (Hashir's band)

| Tier | Price | Delivery | Includes |
|---|---|---|---|
| Basic | $20 | 2 days | Anomaly check on one KPI history file: calendar-adjusted expected values, robust z-scores, alert list with severity, threshold recommendation, Excel workbook |
| Standard | $65 | 4 days | Everything in Basic + up to 6 KPIs, EWMA drift/shift detection, incident grouping, threshold tuning with precision/recall on their history, naive-rule benchmark, runbook, PDF report + charts |
| Premium | $140 | 6 days | Everything in Standard + rerunnable Python + SQL daily pipeline, alert-channel wiring (email/Slack/WhatsApp via their accounts), re-baseline procedure, documented method, and 1 revision round |

**What's NOT included:** guaranteeing detection of every real
anomaly (the pack measures and states its precision/recall —
anyone promising 100% is guessing); fixing the source system
that produced bad data; 24/7 monitoring hosting or paid alert
services (the pipeline runs on their machine/schedule, channel
accounts are theirs); tuning on less than ~6 weeks of history —
below that the honest answer is "collect more data first", and
the delivery note will say so.

**Delivery time note:** counts from the day the client shares
their daily KPI history (CSV/Excel, ideally 6+ months, minimum
6 weeks) and tells us their known peak days (salary week, bazaar
day, Eid season) — not from order placement. Known business
events in the history (promotions, closures, price changes)
should be listed if they have them; they make tuning sharper,
and their absence is stated as a limit, not hidden.

**Proof this service works:** this repo's SAMPLE — 180 days,
5 KPIs, 7 planted events all detected, 70 alerts at precision
0.8857 / recall 0.5905 / false-alarm rate 0.0137, 0 false alarms
on 12 month-start peak days, naive-rule comparison measured
(fixed ±20%: 147 false alarms; mean ±3sd: recall 0.0952), live
Excel dashboard verified by LibreOffice recalculation, and a
verification suite that recomputes every number independently
from the raw data, including a no-lookahead truncation test.
