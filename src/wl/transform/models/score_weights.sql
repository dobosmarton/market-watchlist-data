MODEL (
    name marts.score_weights,
    kind VIEW
);

-- The decision score's rulesets: the parts each one weighs, and how much. A ruleset's weights
-- add up to 1; a part it does not list is not scored for its companies. marts.score_parts
-- picks each company's ruleset:
--   early_stage   its industry is valued on price to net cash: companies living on the cash
--                 they raised, judged on that cash against peers and on how long it lasts,
--                 with no own history yet
--   cash_burning  it makes an operating loss with cash going out (marts.funding), in an
--                 industry not valued on P/E: the usual parts, and how long its cash lasts
--   established   every other company
SELECT * FROM (VALUES
    ('established', 'thesis', 0.30),
    ('established', 'history', 0.25),
    ('established', 'peers', 0.20),
    ('established', 'long_term', 0.15),
    ('established', 'hype', 0.10),
    ('cash_burning', 'thesis', 0.30),
    ('cash_burning', 'history', 0.20),
    ('cash_burning', 'peers', 0.15),
    ('cash_burning', 'funding', 0.15),
    ('cash_burning', 'long_term', 0.10),
    ('cash_burning', 'hype', 0.10),
    ('early_stage', 'thesis', 0.35),
    ('early_stage', 'peers', 0.15),
    ('early_stage', 'funding', 0.20),
    ('early_stage', 'long_term', 0.15),
    ('early_stage', 'hype', 0.15)
) AS t(ruleset, part, weight)
