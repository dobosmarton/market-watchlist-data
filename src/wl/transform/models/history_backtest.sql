MODEL (
    name marts.history_backtest,
    kind VIEW
);

-- The own-history part tried on the past: at each month-end, today's multiple of that day
-- against only the months before it (as marts.own_valuation does today, so nothing later
-- is used), turned into the part's score as marts.score_parts does, with what followed
-- (marts.forward_returns). The fundamentals are those known by then (valuation_history).
-- Biased all the same: these are companies chosen today, and the multiple each company is
-- judged on is today's choice (score_parts' history metric).
WITH limits AS (
    SELECT
        36 AS min_history_months,  -- as in score_parts
        25.0 AS history_step,      -- as in score_parts
        2.0 AS score_cap           -- as in score_parts
),

judged_on AS (
    SELECT slug, metric FROM marts.score_parts WHERE part = 'history'
),

series AS (
    SELECT v.slug, v.metric, v.date, v.value
    FROM marts.valuation_history AS v
    JOIN judged_on USING (slug, metric)
    WHERE NOT v.latest
),

-- each month-end against the months before it
ranked AS (
    SELECT
        t.slug, t.metric, t.date AS month, t.value,
        count(*) AS months_before,
        100.0 * count(*) FILTER (WHERE p.value <= t.value) / count(*) AS percentile
    FROM series AS t
    JOIN series AS p ON p.slug = t.slug AND p.date < t.date
    GROUP BY t.slug, t.metric, t.date, t.value
),

scored AS (
    SELECT
        r.*,
        greatest(-l.score_cap, least(l.score_cap, (50 - r.percentile) / l.history_step))
            AS part_score
    FROM ranked AS r
    CROSS JOIN limits AS l
    WHERE r.months_before >= l.min_history_months
)

SELECT
    s.slug, s.metric, s.month, s.value, s.months_before, s.percentile, s.part_score,
    f.horizon, f.return_pct, f.return_eur_pct, f.peers_return_pct, f.index_return_pct,
    f.excess_peers_pct, f.excess_index_pct
FROM scored AS s
JOIN marts.forward_returns AS f USING (slug, month)
