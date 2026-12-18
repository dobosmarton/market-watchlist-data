MODEL (
    name marts.view_record,
    kind VIEW
);

-- What followed each research review that moved our view (raw_reviews: strengthened, weakened
-- or mixed), per horizon, change and benchmark (peers or index, split as marts.track_record
-- splits them). Each such review is an observation at its month-end, with what followed from
-- there (marts.forward_returns): the review was known by the month-end, so nothing after it is
-- used. A company with two such reviews in one month counts once, with the later. It measures
-- the view, which carries the largest weight of a score, from the first research round on,
-- months before the score log began; a horizon that has not passed yet has no row.
--   reviews         the observations
--   months          the month-ends with a review
--   avg_excess_pct  the average excess return over the benchmark
--   hit_pct         a strengthened view that beat the benchmark, or a weakened one that lagged
--                   it, as a share of that change's reviews (none for mixed)
--   meaningful      at least min_months months with a review: below that, mostly noise
-- A review's month-end can fall weeks after the news it reacted to; never fit a weight to it.
WITH limits AS (
    SELECT 12 AS min_months
),

moved AS (
    SELECT slug, last_day(date) AS month, change
    FROM main.raw_reviews
    WHERE change IN ('strengthened', 'weakened', 'mixed')
    QUALIFY row_number() OVER (PARTITION BY slug, last_day(date) ORDER BY date DESC) = 1
),

outcomes AS (
    SELECT m.slug, m.month, m.change, f.horizon, f.excess_peers_pct, f.excess_index_pct
    FROM moved AS m
    JOIN marts.forward_returns AS f USING (slug, month)
),

-- one row per benchmark
against AS (
    SELECT horizon, month, slug, change, 'peers' AS benchmark, excess_peers_pct AS excess
    FROM outcomes
    WHERE excess_peers_pct IS NOT NULL

    UNION ALL

    SELECT horizon, month, slug, change, 'index', excess_index_pct
    FROM outcomes
    WHERE excess_index_pct IS NOT NULL
)

SELECT
    a.horizon, a.change, a.benchmark,
    count(*) AS reviews,
    count(DISTINCT a.month) AS months,
    avg(a.excess) AS avg_excess_pct,
    CASE a.change
        WHEN 'strengthened' THEN 100.0 * avg(CASE WHEN a.excess > 0 THEN 1 ELSE 0 END)
        WHEN 'weakened' THEN 100.0 * avg(CASE WHEN a.excess < 0 THEN 1 ELSE 0 END)
    END AS hit_pct,
    count(DISTINCT a.month) >= any_value(l.min_months) AS meaningful
FROM against AS a
CROSS JOIN limits AS l
GROUP BY a.horizon, a.change, a.benchmark
