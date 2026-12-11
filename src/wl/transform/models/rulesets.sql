MODEL (
    name marts.rulesets,
    kind VIEW
);

-- How the companies of each ruleset are held (marts.score_weights holds its parts): an
-- established company as a position, an emerging or a pre-revenue one as a small bet, of a
-- fixed small size (marts.size_limits) and added to only on proof (marts.scores). A
-- pre-revenue company's progress part is the record of its checks (progress_from_checks),
-- where the others' is graded from their figures (marts.measured_parts). The score log keeps
-- the ruleset of each score, so the names logged before the rulesets took the strategies'
-- names are here too.
SELECT * FROM (VALUES
    ('established', 'position', FALSE),
    ('emerging', 'small bet', FALSE),
    ('pre_revenue', 'small bet', TRUE),
    -- logged on 9 December 2026, before the progress part: early-stage companies, valued on
    -- price to cash, and cash burners, both small bets today
    ('early_stage', 'small bet', FALSE),
    ('cash_burning', 'small bet', FALSE)
) AS t(ruleset, bet, progress_from_checks)
