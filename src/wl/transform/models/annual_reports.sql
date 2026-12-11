MODEL (
    name marts.annual_reports,
    kind VIEW
);

-- When each annual report is taken as known, for anything that looks back at what was known
-- on a past day (marts.valuation_history, marts.measured_backtest): one row per company and
-- fiscal year, from known_from (report_lag_days after the year end) until the next report's
-- known_from (known_until, NULL for the latest).
WITH limits AS (
    SELECT 90 AS report_lag_days
),

reports AS (
    SELECT f.slug, f.period_end, f.period_end + l.report_lag_days AS known_from
    FROM marts.fin_annual AS f
    CROSS JOIN limits AS l
)

SELECT *, lead(known_from) OVER (PARTITION BY slug ORDER BY period_end) AS known_until
FROM reports
