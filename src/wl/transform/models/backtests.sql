MODEL (
    name marts.backtests,
    kind VIEW
);

-- Every part of the score tried on the past, one row per company, part, month-end and horizon,
-- with what followed (the same in every part's row of a month and horizon):
--   history      the own-history part (marts.history_backtest)
--   quality, strength, progress, dilution
--                the parts graded from filed figures (marts.measured_backtest)
--   composite    those parts together: the weighted average of the parts tried that month, on
--                the weights of the company's ruleset today (marts.ruleset_of,
--                marts.score_weights), the weights of missing parts shared among the rest as
--                marts.scores does; only in a month with at least min_parts parts
-- The composite tests the weighting of the parts that can be tried, not the whole score: our
-- view, the peers and the industry readings have no past on file and are left out, and
-- cheapness is not checked against quality as score_parts checks it. Biased as the backtests
-- it is made of (companies chosen today, on today's ruleset and thresholds): read it as a
-- direction, and never fit a weight or a threshold to it.
-- The two backtests are read here once for marts.part_record and marts.composite_backtest
-- alike: a view read twice in one query is planned twice, and these take long to plan.
WITH limits AS (
    SELECT 2 AS min_parts
),

tried AS (
    SELECT slug, 'history' AS part, month, horizon, part_score, excess_peers_pct, excess_index_pct
    FROM marts.history_backtest

    UNION ALL

    SELECT slug, part, month, horizon, part_score, excess_peers_pct, excess_index_pct
    FROM marts.measured_backtest
),

composite AS (
    SELECT
        t.slug, 'composite' AS part, t.month, t.horizon,
        sum(w.weight * t.part_score) / sum(w.weight) AS part_score,
        any_value(t.excess_peers_pct) AS excess_peers_pct,
        any_value(t.excess_index_pct) AS excess_index_pct
    FROM tried AS t
    JOIN marts.ruleset_of AS r USING (slug)
    JOIN marts.score_weights AS w ON w.ruleset = r.ruleset AND w.part = t.part
    GROUP BY t.slug, t.month, t.horizon
    HAVING count(*) >= (SELECT min_parts FROM limits)
)

SELECT * FROM tried
UNION ALL
SELECT * FROM composite
