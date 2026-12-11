MODEL (
    name marts.measured_backtest,
    kind VIEW
);

-- The parts graded from a company's own filed figures (marts.measured_parts: quality,
-- strength, progress and dilution) tried on the past: at each month-end, each of those parts
-- the company is scored on today, graded on the latest annual report out by then
-- (marts.annual_reports), with what followed (marts.forward_returns): never the progress of a
-- company whose progress part is the record of its checks (marts.rulesets). The thresholds are
-- today's, set before the test: it asks whether a part points the right way, and is no ground
-- for fitting the thresholds to the past. A month whose latest report lacks a part's figures
-- has no grade for it, as today's score would have none.
-- Biased all the same: these are companies chosen today, each tried on the parts of today's
-- ruleset; and the past debt is the fiscal year's, where today's uses the trailing twelve
-- months where interim reports allow.
WITH scored AS (
    SELECT DISTINCT s.slug, s.part
    FROM marts.score_parts AS s
    JOIN marts.rulesets AS r USING (ruleset)
    WHERE NOT (s.part = 'progress' AND r.progress_from_checks)
),

graded AS (
    SELECT m.slug, m.part, m.period_end, m.score, r.known_from, r.known_until
    FROM marts.measured_parts AS m
    JOIN marts.annual_reports AS r USING (slug, period_end)
    JOIN scored USING (slug, part)
)

SELECT
    g.slug, g.part, f.month, g.period_end, g.score AS part_score,
    f.horizon, f.return_pct, f.return_eur_pct, f.peers_return_pct, f.index_return_pct,
    f.excess_peers_pct, f.excess_index_pct
FROM graded AS g
JOIN marts.forward_returns AS f
    ON f.slug = g.slug AND f.month >= g.known_from
    AND (g.known_until IS NULL OR f.month < g.known_until)
