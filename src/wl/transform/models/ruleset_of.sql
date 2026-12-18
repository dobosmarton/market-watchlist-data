MODEL (
    name marts.ruleset_of,
    kind VIEW
);

-- Which ruleset scores each company (its weights in marts.score_weights): its strategy, as
-- marts.profile screens it from its figures or the owner sets it, and established for a
-- company with no fiscal year on file yet; progress_from_checks from marts.rulesets.
-- marts.score_parts scores each company on it and marts.backtests weighs the parts tried on
-- the past into their composite with it, so both read the same ruleset.
SELECT p.slug, r.ruleset, r.progress_from_checks
FROM marts.profile AS p
JOIN marts.rulesets AS r ON r.ruleset = coalesce(p.strategy, 'established')
