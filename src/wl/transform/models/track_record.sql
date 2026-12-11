MODEL (
    name marts.track_record,
    kind VIEW
);

-- How the logged verdicts did, per horizon, bet, verdict and benchmark (peers or index), over
-- the outcomes known so far (marts.score_outcomes). Returns are in the benchmark's terms: in
-- the company's own currency against its peers, in EUR against the index.
--   bet               how the company was held when scored (marts.rulesets): a position or a
--                     small bet
--   hit_pct           a position's buy that beat the benchmark, or its sell that lagged it, as
--                     a share of that verdict's outcomes (none for hold). None for small bets:
--                     most of them lose and a few pay for the rest, so the share that won says
--                     little; read avg_return_pct and worst_return_pct instead
--   avg_return_pct    the average return: with equal stakes, the gain of all of them together
--   worst_return_pct  the largest single loss (the lowest return)
--   meaningful        at least min_months months of outcomes: below that, mostly noise
-- verdict 'none' collects scores without a verdict (missing thesis or valuation).
WITH limits AS (
    SELECT 12 AS min_months
),

outcomes AS (
    SELECT
        horizon, month, slug, bet, coalesce(verdict, 'none') AS verdict,
        return_pct, return_eur_pct, excess_peers_pct, excess_index_pct
    FROM marts.score_outcomes
),

-- one row per benchmark
against AS (
    SELECT
        horizon, month, slug, bet, verdict, 'peers' AS benchmark, return_pct,
        excess_peers_pct AS excess
    FROM outcomes
    WHERE excess_peers_pct IS NOT NULL

    UNION ALL

    SELECT horizon, month, slug, bet, verdict, 'index', return_eur_pct, excess_index_pct
    FROM outcomes
    WHERE excess_index_pct IS NOT NULL
)

SELECT
    a.horizon, a.bet, a.verdict, a.benchmark,
    count(*) AS observations,
    count(DISTINCT a.slug) AS companies,
    count(DISTINCT a.month) AS months,
    min(a.month) AS since,
    avg(a.excess) AS avg_excess_pct,
    median(a.excess) AS median_excess_pct,
    CASE WHEN a.bet = 'position' THEN
        CASE a.verdict
            WHEN 'buy' THEN 100.0 * avg(CASE WHEN a.excess > 0 THEN 1 ELSE 0 END)
            WHEN 'sell' THEN 100.0 * avg(CASE WHEN a.excess < 0 THEN 1 ELSE 0 END)
        END
    END AS hit_pct,
    avg(a.return_pct) AS avg_return_pct,
    min(a.return_pct) AS worst_return_pct,
    count(DISTINCT a.month) >= any_value(l.min_months) AS meaningful
FROM against AS a
CROSS JOIN limits AS l
GROUP BY a.horizon, a.bet, a.verdict, a.benchmark
