MODEL (
    name marts.peer_sensitivity,
    kind VIEW
);

-- How far one peer moves a company's peer comparison, one row per company compared on its
-- peers (marts.peer_valuation's basis 'peers'). Over the very peers its median is taken over
-- (marts.peers_compared): median_low and median_high, the lowest and the highest median with
-- any one peer left out; low_without and high_without, the peer whose leaving out gives each;
-- relative_low_pct and relative_high_pct, how far the company's multiple sits above (+) or
-- below (-) each, as relative_pct does against the median. With as few peers as a comparison
-- needs (min_peers in peer_valuation), one fewer would leave the aggregated average to stand
-- in; the medians still show how far one peer moves it.
WITH left_out AS (
    SELECT o.industry, o.name AS without, median(c.value) AS median
    FROM marts.peers_compared AS o
    JOIN marts.peers_compared AS c ON c.industry = o.industry AND c.symbol <> o.symbol
    GROUP BY o.industry, o.symbol, o.name
),

spread AS (
    SELECT
        industry,
        min(median) AS median_low,
        arg_min(without, median) AS low_without,
        max(median) AS median_high,
        arg_max(without, median) AS high_without
    FROM left_out
    GROUP BY industry
)

SELECT
    v.slug, v.industry, v.metric, v.value, v.peers_used AS peers, v.peer_median AS median,
    s.median_low, s.median_high, s.low_without, s.high_without, v.relative_pct,
    (v.value / s.median_low - 1) * 100 AS relative_low_pct,
    (v.value / s.median_high - 1) * 100 AS relative_high_pct
FROM marts.peer_valuation AS v
JOIN spread AS s USING (industry)
WHERE v.basis = 'peers'
