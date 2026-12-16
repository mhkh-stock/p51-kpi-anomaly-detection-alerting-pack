# P51 — Method, scoring definitions and alert runbook

SAMPLE throughout: Sargodha General Wholesale is fictional, the
180 days are synthetic (seed 51), 7 anomaly events are planted,
and alerts are simulated log rows — no email/Slack/WhatsApp was
sent. This document is the spec `src/analysis.py` implements and
`src/checks.py` independently recomputes.

## 1. Data and planted ground truth

Daily KPIs, 1 Jun – 27 Nov 2026: `revenue_pkr`, `orders`,
`aov_pkr` (= revenue / orders), `returns_rate_pct`,
`gross_margin_pct`. Generation: orders base 210 × day-of-week
factor (Mon 1.08, Tue 1.10, Wed 1.12, Thu 1.10, Fri 0.72,
Sat 0.95, Sun 0.45) × month-start peak 1.22 on the 1st–3rd ×
trend +0.15%/day × lognormal noise (σ = 5.5%); AOV base
PKR 18,500, σ = 4%; returns 2.2% ± 0.35pp; margin 18.5% ± 0.7pp.

Planted events (`data/raw/ground_truth_events_SAMPLE.csv`):

| ID | Type | When | Magnitude | Label window |
|---|---|---|---|---|
| E1 | spike | 16 Jul | orders ×1.65 | that day (orders, revenue) |
| E2 | single-day dip | 23 Jul | margin −4.0pp | that day |
| E3 | spike | 2 Aug | returns +4.0pp | that day |
| E4 | drop / outage | 18 Aug | orders ×0.35 | that day (orders, revenue) |
| E5 | variance increase | 4–24 Sep | AOV σ 4% → ~13.6% | 21 days (AOV, revenue) |
| E6 | level shift | from 19 Sep | margin −3.0pp permanent | 21-day onset window |
| E7 | slow drift | 9 Oct – 7 Nov | returns +0.08pp/day × 30 | drift + 6 adaptation days |

Month-start peaks are **normal** and labelled non-anomaly: a
correct detector must not alert on them.

## 2. Detector spec (robust method)

For each KPI independently, for day *t*, using **only days < t**:

1. **Expected value.** OLS on the trailing 84 days. Features:
   intercept; day-of-week dummies (Tue–Sun vs Mon); trend
   (*t*/30) for revenue/orders/AOV only; month-start dummy
   (day ≤ 3) for revenue/orders only, with one robust refit
   pass dropping training days whose residual exceeds 4× the
   MAD scale (a past spike must not contaminate its weekday
   dummy and echo a week later). Target: log(value) for
   revenue/orders/AOV, raw pp for returns/margin. Calendar
   features of day *t* are known in advance — they are not data
   leakage. Fitted from day 20 so residuals exist for scaling;
   alerts start after the 42-day warm-up.
2. **Robust z.** `z = (residual − median) / max(1.4826·MAD, floor)`
   where median/MAD are over up to 56 past residuals (one-step
   residuals only, each computed from its own past; 22 are
   available on the first scored day). Floor:
   0.03 log units / 0.15pp, so a quiet stretch cannot make z
   explode. 1.4826 makes MAD a consistent σ estimate under
   normality, so z is comparable to a classical z-score.
3. **EWMA.** `ewma = 0.3·clip(z, ±3.5) + 0.7·ewma_prev`, starting
   at 0 at warm-up end. Clipping stops one huge spike from
   dominating the EWMA for a week.
4. **Rules.** Warning if |z| ≥ 3.0, or (|EWMA| ≥ 1.6 and today's
   |z| ≥ 0.8 with the same sign — the anti-echo condition).
   Critical if |z| ≥ 5.0 or |EWMA| ≥ 2.4. Severity is recorded
   per alert day; consecutive alert days on the same KPI with
   gap ≤ 3 form one **incident**.

**No lookahead, enforced and tested:** every fit, median, MAD and
EWMA step for day *t* reads days < *t* only. `src/checks.py`
truncates the input at several cut points and verifies scores up
to the cut are bit-identical to the full run.

## 3. Naive comparators (measured, not used)

Trailing 28 days, raw values, no calendar adjustment, also
past-only: mean ± 2sd, mean ± 3sd, fixed ±20% vs trailing mean.
Same warm-up and scoring. They exist so the false-alarm cost of
ignoring the calendar is a number, not an opinion.

## 4. Scoring definitions

- **Unit:** one KPI-day. Scored range: day 43–180 × 5 KPIs =
  690 KPI-days; 105 labelled anomaly, 585 normal.
- **TP/FP/FN/TN:** alert vs planted label. Precision =
  TP/(TP+FP), recall = TP/(TP+FN), false-alarm rate =
  FP/(FP+TN). Peak/Sunday false alarms counted separately.
- **Detection delay:** first alert day on any labelled KPI inside
  the event's label window minus the event start day.
- **Why recall is 0.5905 and that is honest:** regime events
  (E5/E6/E7) label 99 of the 105 anomaly KPI-days. A drift's
  early days are genuinely indistinguishable from noise, and a
  variance regime contains many normal-looking days. Flagging
  every labelled day would require thresholds that flood false
  alarms. Event-level detection (7/7) and delay are the
  operationally meaningful numbers; day-level precision/recall
  keep the threshold choice honest.

## 5. Results on the SAMPLE

Robust: 70 alerts (19 critical, 51 warning), 19 incidents,
TP 62 / FP 8 / FN 43 / TN 577, precision 0.8857, recall 0.5905,
false-alarm rate 0.0137, peak false alarms 0, Sunday false
alarms 0. Delays: E1–E4, E6 = 0 days; E5 = 4; E7 = 6.
Naive: fixed ±20% → 147 FP (22 peak, 37 Sunday), precision
0.2723; mean ±2sd → precision 0.5217, recall 0.2286, 6 Sunday
FP; mean ±3sd → 0 FP, recall 0.0952.

Tuning (warning |z|, EWMA fixed 1.6): 2.5 → P 0.8025 / R 0.6190;
**3.0 → 0.8857 / 0.5905 (chosen)**; 3.5 → 0.9355 / 0.5524
(low-noise option); 4.0 → 0.9483 / 0.5238; 5.0 → 0.9818 / 0.5143.
Chosen 3.0 because a warning tier exists to be early; a client
who hates false alarms should take 3.5 and lose almost nothing.
Honesty note: the threshold was selected from this table on the
same SAMPLE it is scored on, so 0.8857 / 0.5905 is an in-sample
result. It shows the method and the trade-off shape; it is not
an out-of-sample promise (see §7–8).

## 6. Alert runbook

| Situation | Action |
|---|---|
| **Critical** (|z| ≥ 5 or |EWMA| ≥ 2.4) | Call the owner/manager now. Check the source system first — POS/order app down, shutter closed, data feed broken, duplicate file? — before treating it as a business event. (18 Aug outage: orders 98 vs expected 259.) |
| **Warning** (|z| ≥ 3 or |EWMA| ≥ 1.6) | Morning review list. One warning is a question, not a conclusion: bulk order? unapproved discount? returns batch? supplier price change? (23 Jul margin dip.) |
| **Same KPI warns 3+ days (one incident)** | Treat as level shift / drift, not noise. Find the cause. If real and permanent (supplier rise), keep alerting, log the cause, and re-baseline after 2–3 weeks — note the re-baseline date next to the incident. (Margin from 19 Sep; returns drift caught 15 Oct.) |
| **Alert on Sunday / peak day** | Suspect the data feed or the rule, not the business — the calendar model already expects those patterns. Robust SAMPLE: 0 peak false alarms. |
| **No alert, owner feels something is off** | Read the EWMA column: rising toward 1.6 is an early drift signal. Do not lower thresholds on one feeling — check the tuning table cost first. |
| **After any confirmed change** | Log cause + date against the incident; keep thresholds for 2 weeks; then re-tune on the new regime. Never delete alert history — it is the tuning audit trail. |

Simulated actions in the alert log follow this table; on a real
deployment critical = immediate message, warning = morning
digest, one message per incident with updates, never one message
per alert day.

## 7. Input contract and client (unscored) mode

Validated before anything is written; violations fail with one
line naming the file/line/column, and existing outputs and the
database are left untouched:

- One row per business day, ISO dates, no duplicates; rows may
  arrive unsorted (sorted on load). **Closed days are omitted**
  — calendar offsets handle gaps. A zero revenue/orders row is
  rejected: on an open day that is a data-feed failure, and the
  log-scale model cannot score it honestly.
- Revenue, orders and AOV positive and finite (`nan`/`inf`/
  blank/garbage rejected; thousands commas accepted); orders a
  whole count; returns ≥ 0; margin ≤ 100.
- `aov_pkr`, `day_of_week`, `is_month_start_peak` may be omitted
  and are derived from the date and revenue/orders. A supplied
  AOV that disagrees with revenue/orders is an error, not
  silently used. Unknown extra columns are an error, not
  silently dropped.
- At least 43 calendar days / 35 rows (42-day warm-up plus
  scored days); below that the honest answer is "collect more
  history first".
- Ground truth is a pair: both files present and exactly
  covering the daily file = scored SAMPLE mode; both absent =
  unscored client mode (alerts/scores/workbook, no
  precision/recall claimed, PDF/evaluation not regenerated);
  one present, stale dates, or partial coverage = loud error.

## 8. Re-tuning on real client data

1. Need ≥ 6 weeks history to start (42-day warm-up), 6+ months
   to tune well; include the client's peak season or say plainly
   that peaks are untested.
2. Replace the month-start dummy with the client's real calendar
   (salary week, bazaar day, Eid/Ramadan, school season) — ask,
   don't assume.
3. If the client can label known past incidents, score
   precision/recall exactly as here and pick thresholds from
   that table. If not, run 4 weeks in silent mode, review every
   alert with the owner, then set thresholds.
4. Correlated KPIs (revenue = orders × AOV) double-alert one
   event; group by incident and consider alerting on orders+AOV
   only, revenue as context.
5. Re-tune quarterly and after any re-baseline; watch the
   false-alarm rate, not just precision — alert fatigue kills
   these systems, not missed spikes.

## 9. Limits

Synthetic SAMPLE; planted anomalies are cleaner than real ones
(real outages come with partial data, real drifts wobble).
Thresholds are tuned on this SAMPLE and the headline
precision/recall is in-sample. The calendar model is
linear and will miss interactions (e.g. peak × weekday) and
annual seasonality with < 1 year of data. Adaptation to a level
shift (~3 weeks) is by design and depends on the runbook
re-baseline step. Very slow drifts (< ~0.05pp/day) and variance
changes in already-noisy KPIs detect later than the SAMPLE
delays. No real alert channel is wired up in this pack.
