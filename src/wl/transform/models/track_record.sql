MODEL (
    name marts.track_record,
    kind VIEW
);

-- How the logged verdicts did, per horizon, verdict and benchmark (peers or index), over
-- the outcomes known so far (marts.score_outcomes):
--   hit_pct     a buy that beat the benchmark, or a sell that lagged it, as a share of
--               that verdict's outcomes (none for hold)
--   meaningful  at least min_months months of outcomes: below that, mostly noise
-- verdict 'none' collects scores without a verdict (missing thesis or valuation).
WITH limits AS (
    SELECT 12 AS min_months
),

outcomes AS (
    SELECT
        horizon, month, slug, coalesce(verdict, 'none') AS verdict,
        excess_peers_pct, excess_index_pct
    FROM marts.score_outcomes
),

-- one row per benchmark
against AS (
    SELECT horizon, month, slug, verdict, 'peers' AS benchmark, excess_peers_pct AS excess
    FROM outcomes
    WHERE excess_peers_pct IS NOT NULL

    UNION ALL

    SELECT horizon, month, slug, verdict, 'index', excess_index_pct
    FROM outcomes
    WHERE excess_index_pct IS NOT NULL
)

SELECT
    a.horizon, a.verdict, a.benchmark,
    count(*) AS observations,
    count(DISTINCT a.slug) AS companies,
    count(DISTINCT a.month) AS months,
    min(a.month) AS since,
    avg(a.excess) AS avg_excess_pct,
    median(a.excess) AS median_excess_pct,
    CASE a.verdict
        WHEN 'buy' THEN 100.0 * avg(CASE WHEN a.excess > 0 THEN 1 ELSE 0 END)
        WHEN 'sell' THEN 100.0 * avg(CASE WHEN a.excess < 0 THEN 1 ELSE 0 END)
    END AS hit_pct,
    count(DISTINCT a.month) >= any_value(l.min_months) AS meaningful
FROM against AS a
CROSS JOIN limits AS l
GROUP BY a.horizon, a.verdict, a.benchmark
