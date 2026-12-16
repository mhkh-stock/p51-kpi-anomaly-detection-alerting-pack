-- P51 KPI Anomaly Detection & Alerting Pack -- analysis queries.
-- SQLite dialect, run against data/processed/kpi_anomaly.db
-- (built locally by src/build_db.py; SAMPLE data).
-- Every query is executed and value-checked by src/checks.py.

-- Q1: headline KPIs over the whole SAMPLE period
SELECT COUNT(*) AS days,
       SUM(revenue_pkr) AS total_revenue_pkr,
       SUM(orders) AS total_orders,
       ROUND(AVG(revenue_pkr)) AS avg_daily_revenue_pkr,
       ROUND(AVG(returns_rate_pct), 2) AS avg_returns_pct,
       ROUND(AVG(gross_margin_pct), 2) AS avg_margin_pct
FROM daily_kpi;

-- Q2: day-of-week profile (the seasonality a naive rule trips on)
SELECT day_of_week, days, avg_revenue_pkr, avg_orders
FROM v_dow_profile
ORDER BY CASE day_of_week WHEN 'Mon' THEN 1 WHEN 'Tue' THEN 2
         WHEN 'Wed' THEN 3 WHEN 'Thu' THEN 4 WHEN 'Fri' THEN 5
         WHEN 'Sat' THEN 6 ELSE 7 END;

-- Q3: month-start salary-week peak vs normal days (normal, no alert)
SELECT is_month_start_peak,
       COUNT(*) AS days,
       ROUND(AVG(orders), 1) AS avg_orders,
       ROUND(AVG(revenue_pkr)) AS avg_revenue_pkr
FROM daily_kpi
GROUP BY is_month_start_peak;

-- Q4: rolling 7-observation / 28-observation revenue mean and
-- 28-observation rolling std-dev (past-only windows: ROWS
-- BETWEEN n PRECEDING AND 1 PRECEDING, so today never leaks
-- into its own baseline; rows are business days, closed days
-- omitted; std via
-- sqrt(E[x^2] - E[x]^2) because SQLite has no STDDEV)
SELECT date, revenue_pkr,
       ROUND(AVG(revenue_pkr) OVER w7) AS rev_mean_prior7,
       ROUND(AVG(revenue_pkr) OVER w28) AS rev_mean_prior28,
       ROUND(SQRT(MAX(AVG(revenue_pkr * revenue_pkr) OVER w28
                      - AVG(revenue_pkr) OVER w28
                        * AVG(revenue_pkr) OVER w28, 0))) AS rev_sd_prior28
FROM daily_kpi
WINDOW w7  AS (ORDER BY date ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING),
       w28 AS (ORDER BY date ROWS BETWEEN 28 PRECEDING AND 1 PRECEDING)
ORDER BY date;

-- Q5: naive mean +- 2sd rule in pure SQL (revenue only) --
-- count its alerts over the SAME scored range as the robust
-- method (after the 42-day warm-up); compare with the README.
-- Note SQL sd here is population sd (sqrt(E[x^2]-E[x]^2));
-- src/analysis.py naive rules use sample sd, so counts can
-- differ by a borderline day.
WITH base AS (
    SELECT date, revenue_pkr,
           AVG(revenue_pkr) OVER w AS m,
           SQRT(MAX(AVG(revenue_pkr * revenue_pkr) OVER w
                    - AVG(revenue_pkr) OVER w
                      * AVG(revenue_pkr) OVER w, 0)) AS sd,
           COUNT(*) OVER w AS n_prior
    FROM daily_kpi
    WINDOW w AS (ORDER BY date ROWS BETWEEN 28 PRECEDING AND 1 PRECEDING)
)
SELECT COUNT(*) AS naive_2sd_revenue_alerts
FROM base
WHERE n_prior = 28 AND ABS(revenue_pkr - m) > 2 * sd
  AND date >= (SELECT MIN(date) FROM daily_kpi
               WHERE date > (SELECT date FROM daily_kpi
                             ORDER BY date LIMIT 1 OFFSET 41));

-- Q6: alert counts by KPI and severity (robust method)
SELECT kpi, severity, alerts
FROM v_alert_counts
ORDER BY kpi, severity;

-- Q7: critical alerts, worst first
SELECT date, kpi, value, expected, deviation, deviation_unit, robust_z
FROM alerts
WHERE severity = 'critical'
ORDER BY ABS(robust_z) DESC;

-- Q8: incidents (grouped alert days) per KPI
SELECT kpi, COUNT(DISTINCT incident_id) AS incidents, COUNT(*) AS alert_days
FROM alerts
GROUP BY kpi
ORDER BY kpi;

-- Q9: day-level precision / recall / false-alarm rate of the
-- robust method against the SAMPLE planted ground truth
-- (scored from day 43 = after the 42-day warm-up)
WITH scored AS (
    SELECT l.is_anomaly,
           CASE WHEN a.alert_id IS NULL THEN 0 ELSE 1 END AS alerted
    FROM ground_truth_labels l
    LEFT JOIN alerts a ON a.date = l.date AND a.kpi = l.kpi
    WHERE l.date >= (SELECT MIN(date) FROM daily_kpi
                     WHERE date > (SELECT date FROM daily_kpi
                                   ORDER BY date LIMIT 1 OFFSET 41))
)
SELECT SUM(alerted = 1 AND is_anomaly = 1) AS tp,
       SUM(alerted = 1 AND is_anomaly = 0) AS fp,
       SUM(alerted = 0 AND is_anomaly = 1) AS fn,
       SUM(alerted = 0 AND is_anomaly = 0) AS tn,
       ROUND(1.0 * SUM(alerted = 1 AND is_anomaly = 1)
             / SUM(alerted = 1), 4) AS precision,
       ROUND(1.0 * SUM(alerted = 1 AND is_anomaly = 1)
             / SUM(is_anomaly = 1), 4) AS recall,
       ROUND(1.0 * SUM(alerted = 1 AND is_anomaly = 0)
             / SUM(is_anomaly = 0), 4) AS false_alarm_rate
FROM scored;

-- Q10: false alarms on month-start peak days and Sundays
-- (robust method; SAMPLE ground truth says these are normal)
SELECT COALESCE(SUM(l.is_month_start_peak), 0)
           AS peak_false_alarms,
       COALESCE(SUM(strftime('%w', a.date) = '0'), 0)
           AS sunday_false_alarms,
       COUNT(*) AS total_false_alarms
FROM alerts a
JOIN ground_truth_labels l ON l.date = a.date AND l.kpi = a.kpi
WHERE l.is_anomaly = 0;
