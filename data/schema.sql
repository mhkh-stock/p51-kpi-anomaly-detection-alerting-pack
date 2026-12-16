-- P51 KPI Anomaly Detection & Alerting Pack -- SQLite schema.
-- SAMPLE data (Sargodha General Wholesale, fictional). The .db
-- file is built locally by src/build_db.py and is NOT stored in
-- the repo (rebuildable).

CREATE TABLE daily_kpi (
    date                TEXT PRIMARY KEY,   -- ISO YYYY-MM-DD
    day_of_week         TEXT NOT NULL,      -- Mon..Sun
    revenue_pkr         REAL NOT NULL CHECK (revenue_pkr > 0),
    orders              INTEGER NOT NULL CHECK (orders > 0),
    aov_pkr             REAL NOT NULL CHECK (aov_pkr > 0),
    returns_rate_pct    REAL NOT NULL CHECK (returns_rate_pct >= 0),
    gross_margin_pct    REAL NOT NULL CHECK (gross_margin_pct <= 100),
    is_month_start_peak INTEGER NOT NULL CHECK (is_month_start_peak IN (0, 1))
);

CREATE TABLE alerts (
    alert_id        INTEGER PRIMARY KEY,
    date            TEXT NOT NULL REFERENCES daily_kpi (date),
    kpi             TEXT NOT NULL CHECK (kpi IN
                        ('revenue_pkr', 'orders', 'aov_pkr',
                         'returns_rate_pct', 'gross_margin_pct')),
    value           REAL NOT NULL,
    expected        REAL NOT NULL,
    deviation       REAL NOT NULL,          -- % for money/count KPIs, pp for rates
    deviation_unit  TEXT NOT NULL CHECK (deviation_unit IN ('%', 'pp')),
    robust_z        REAL NOT NULL,
    ewma_z          REAL NOT NULL,
    severity        TEXT NOT NULL CHECK (severity IN ('warning', 'critical')),
    rule_fired      TEXT NOT NULL CHECK (rule_fired IN ('robust_z', 'ewma')),
    incident_id     TEXT NOT NULL,
    ground_truth    TEXT NOT NULL           -- planted event id or 'none' (SAMPLE scoring)
);

CREATE TABLE thresholds (
    rule        TEXT PRIMARY KEY,
    value       REAL NOT NULL,
    description TEXT NOT NULL
);

-- SAMPLE-only scoring labels (planted ground truth). On a real
-- client deployment this table does not exist; alerts are judged
-- by the runbook, not by labels.
CREATE TABLE ground_truth_labels (
    date                TEXT NOT NULL,
    kpi                 TEXT NOT NULL CHECK (kpi IN
                            ('revenue_pkr', 'orders', 'aov_pkr',
                             'returns_rate_pct',
                             'gross_margin_pct')),
    is_anomaly          INTEGER NOT NULL CHECK (is_anomaly IN (0, 1)),
    event_id            TEXT NOT NULL DEFAULT '',
    is_month_start_peak INTEGER NOT NULL CHECK (is_month_start_peak IN (0, 1)),
    PRIMARY KEY (date, kpi)
);

CREATE INDEX idx_alerts_kpi_date ON alerts (kpi, date);
CREATE INDEX idx_alerts_severity ON alerts (severity);

CREATE VIEW v_alert_counts AS
SELECT kpi, severity, COUNT(*) AS alerts
FROM alerts
GROUP BY kpi, severity;

CREATE VIEW v_dow_profile AS
SELECT day_of_week,
       COUNT(*) AS days,
       ROUND(AVG(revenue_pkr)) AS avg_revenue_pkr,
       ROUND(AVG(orders), 1) AS avg_orders,
       ROUND(AVG(returns_rate_pct), 2) AS avg_returns_pct,
       ROUND(AVG(gross_margin_pct), 2) AS avg_margin_pct
FROM daily_kpi
GROUP BY day_of_week;
