MODEL (
    name marts.part_record,
    kind VIEW
);

-- How well each part of the score foretold what followed, per source, horizon, part, scale
-- version and benchmark (peers or index):
--   source              logged: the parts as logged (score_outcomes); backtest: the parts
--                       tried on the past (marts.backtests), the own-history part
--                       (history_backtest), those graded from filed figures
--                       (measured_backtest) and their composite
--   scale_version       what the part's points meant (score_parts): points logged on
--                       different scales are measured apart; the backtest uses today's, and
--                       the composite the company's highest
--   mean_ic             the rank correlation between the part's score and the excess
--                       return among the companies of a month (at least min_companies),
--                       averaged over the months: above 0, a higher part score went with a
--                       better return
--   positive_months_pct the share of months whose correlation was above 0
--   high/mid/low        the average excess return where the part said +1 or more, between,
--                       and -1 or less, with how many observations each
--   meaningful          at least min_months months: below that, the numbers are mostly noise
-- Monthly observations over longer horizons overlap, so neighbouring months are not
-- independent; read the backtest as a direction, not as proof. The part composite is the
-- backtested parts together on today's weights: its scores cluster near zero, so its high and
-- low buckets are thin and mean_ic is the figure to read.
WITH limits AS (
    SELECT
        3 AS min_companies,
        12 AS min_months,
        1.0 AS high_from,  -- a part score this high or higher counts as "for"
        -1.0 AS low_to     -- this low or lower counts as "against"
),

-- the own history, the parts graded from filed figures and their composite (marts.backtests)
backtests AS (
    SELECT slug, part, month, horizon, part_score, excess_peers_pct, excess_index_pct
    FROM marts.backtests
),

-- the scale of each backtested part's points: today's, and the company's highest for the
-- composite, which is no part of the score (score_parts read once: it takes long to plan)
versions AS (
    SELECT slug, part, scale_version FROM marts.score_parts
),

scales AS (
    SELECT slug, part, scale_version FROM versions

    UNION ALL

    SELECT slug, 'composite', max(scale_version) FROM versions GROUP BY slug
),

observations AS (
    SELECT
        'logged' AS source, o.horizon, o.month, o.slug, p.part, p.scale_version, p.score,
        o.excess_peers_pct, o.excess_index_pct
    FROM marts.score_outcomes AS o
    JOIN main.score_part_log AS p ON p.slug = o.slug AND p.as_of = o.as_of

    UNION ALL

    SELECT
        'backtest', b.horizon, b.month, b.slug, b.part, s.scale_version, b.part_score,
        b.excess_peers_pct, b.excess_index_pct
    FROM backtests AS b
    JOIN scales AS s USING (slug, part)
),

-- one row per benchmark
against AS (
    SELECT
        source, horizon, month, slug, part, scale_version, score,
        'peers' AS benchmark, excess_peers_pct AS excess
    FROM observations
    WHERE excess_peers_pct IS NOT NULL

    UNION ALL

    SELECT source, horizon, month, slug, part, scale_version, score, 'index', excess_index_pct
    FROM observations
    WHERE excess_index_pct IS NOT NULL
),

-- what the part said: for (high), against (low) or neither (mid)
bucketed AS (
    SELECT
        a.*,
        CASE
            WHEN a.score >= l.high_from THEN 'high'
            WHEN a.score <= l.low_to THEN 'low'
            ELSE 'mid'
        END AS bucket
    FROM against AS a
    CROSS JOIN limits AS l
),

-- average ranks, so tied scores (an industry's shared readings) share their rank
ranked AS (
    SELECT
        *,
        (rank() OVER by_score + count(*) OVER by_score) / 2.0 AS score_rank,
        (rank() OVER by_excess + count(*) OVER by_excess) / 2.0 AS excess_rank
    FROM against
    WINDOW
        by_score AS (
            PARTITION BY source, horizon, part, scale_version, benchmark, month ORDER BY score
        ),
        by_excess AS (
            PARTITION BY source, horizon, part, scale_version, benchmark, month ORDER BY excess
        )
),

monthly AS (
    SELECT
        source, horizon, part, scale_version, benchmark, month,
        corr(score_rank, excess_rank) AS ic
    FROM ranked
    GROUP BY source, horizon, part, scale_version, benchmark, month
    HAVING count(*) >= (SELECT min_companies FROM limits)
),

correlation AS (
    SELECT
        source, horizon, part, scale_version, benchmark,
        avg(ic) AS mean_ic,
        count(ic) AS months,
        100.0 * avg(CASE WHEN ic > 0 THEN 1 ELSE 0 END) FILTER (WHERE ic IS NOT NULL)
            AS positive_months_pct
    FROM monthly
    GROUP BY source, horizon, part, scale_version, benchmark
),

buckets AS (
    SELECT
        source, horizon, part, scale_version, benchmark,
        avg(excess) FILTER (WHERE bucket = 'high') AS high_avg_excess_pct,
        count(*) FILTER (WHERE bucket = 'high') AS high_n,
        avg(excess) FILTER (WHERE bucket = 'mid') AS mid_avg_excess_pct,
        count(*) FILTER (WHERE bucket = 'mid') AS mid_n,
        avg(excess) FILTER (WHERE bucket = 'low') AS low_avg_excess_pct,
        count(*) FILTER (WHERE bucket = 'low') AS low_n
    FROM bucketed
    GROUP BY source, horizon, part, scale_version, benchmark
)

SELECT
    b.source, b.horizon, b.part, b.scale_version, b.benchmark,
    c.mean_ic, coalesce(c.months, 0) AS months, c.positive_months_pct,
    b.high_avg_excess_pct, b.high_n, b.mid_avg_excess_pct, b.mid_n,
    b.low_avg_excess_pct, b.low_n,
    coalesce(c.months, 0) >= l.min_months AS meaningful
FROM buckets AS b
CROSS JOIN limits AS l
LEFT JOIN correlation AS c USING (source, horizon, part, scale_version, benchmark)
