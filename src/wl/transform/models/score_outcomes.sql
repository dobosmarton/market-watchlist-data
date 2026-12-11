MODEL (
    name marts.score_outcomes,
    kind VIEW
);

-- How each logged score did: one observation per company and month (the last score logged
-- that month, from score_log), for each horizon, with what followed from that month-end
-- (marts.forward_returns). The score was known by the month-end, so nothing after it is
-- used. due is the month-end the outcome is known by; until then the returns are empty.
-- The part scores are carried along, so the record can be read part by part, and so is the
-- ruleset the score was made on (scores logged before rulesets were all established), with how
-- its companies are held (bet: a position or a small bet, marts.rulesets).
WITH cohorts AS (
    SELECT
        slug, last_day(as_of) AS month, as_of, score, verdict, held,
        coalesce(ruleset, 'established') AS ruleset
    FROM main.score_log
    QUALIFY row_number() OVER (PARTITION BY slug, last_day(as_of) ORDER BY as_of DESC) = 1
),

parts AS (
    SELECT
        slug, as_of,
        max(score) FILTER (WHERE part = 'thesis') AS thesis,
        max(score) FILTER (WHERE part = 'history') AS history,
        max(score) FILTER (WHERE part = 'peers') AS peers,
        max(score) FILTER (WHERE part = 'long_term') AS long_term,
        max(score) FILTER (WHERE part = 'hype') AS hype,
        max(score) FILTER (WHERE part = 'funding') AS funding,
        max(score) FILTER (WHERE part = 'dilution') AS dilution,
        max(score) FILTER (WHERE part = 'quality') AS quality,
        max(score) FILTER (WHERE part = 'strength') AS strength,
        max(score) FILTER (WHERE part = 'progress') AS progress
    FROM main.score_part_log
    GROUP BY slug, as_of
)

SELECT
    c.slug, c.month, c.as_of, h.horizon, last_day(c.month + to_months(h.horizon)) AS due,
    c.score, c.verdict, c.held, c.ruleset, b.bet,
    p.thesis, p.history, p.peers, p.long_term, p.hype, p.funding, p.dilution, p.quality,
    p.strength, p.progress,
    r.return_pct, r.return_eur_pct, r.peers_return_pct, r.peers_used, r.index_return_pct,
    r.excess_peers_pct, r.excess_index_pct
FROM cohorts AS c
CROSS JOIN marts.return_horizons AS h
LEFT JOIN marts.rulesets AS b USING (ruleset)
LEFT JOIN parts AS p USING (slug, as_of)
LEFT JOIN marts.forward_returns AS r
    ON r.slug = c.slug AND r.month = c.month AND r.horizon = h.horizon
