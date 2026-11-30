MODEL (
    name marts.own_valuation,
    kind VIEW
);

-- Today's multiple against the company's own past: one row per company and metric that has
-- both a value today and a history (marts.valuation_history).
-- percentile: the share of past months at or below today's value, so 10 means cheaper than
-- in nine months out of ten and 90 dearer than in nine out of ten. low and high are the 10th
-- and 90th percentiles of the past, months how many month-ends the history has.
WITH today AS (
    SELECT slug, metric, value, date, fin_period_end
    FROM marts.valuation_history
    WHERE latest
),

past AS (
    SELECT slug, metric, value, date
    FROM marts.valuation_history
    WHERE NOT latest
)

SELECT
    t.slug,
    t.metric,
    t.value AS current,
    t.date AS as_of,
    t.fin_period_end,
    count(*) AS months,
    min(p.date) AS since,
    100.0 * count(*) FILTER (WHERE p.value <= t.value) / count(*) AS percentile,
    quantile_cont(p.value, 0.1) AS low,
    median(p.value) AS median,
    quantile_cont(p.value, 0.9) AS high
FROM today AS t
JOIN past AS p USING (slug, metric)
GROUP BY t.slug, t.metric, t.value, t.date, t.fin_period_end
