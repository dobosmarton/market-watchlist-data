MODEL (
    name marts.score_weights,
    kind VIEW
);

-- The decision score's rulesets: the parts each one weighs, and how much. A ruleset's weights
-- add up to 1; a part it does not list is not scored for its companies. marts.score_parts
-- picks each company's ruleset:
--   early_stage   its industry is valued on price to net cash: companies living on the cash
--                 they raised, judged on that cash against peers, on how long it lasts and
--                 on how many shares they issue for it, with no own history yet
--   cash_burning  it makes an operating loss with cash going out (marts.funding), in an
--                 industry not valued on P/E: the usual parts, how long its cash lasts and
--                 how fast its share count grows
--   established   every other company: cheap on its own history and against its peers, and
--                 how good and how safe the business is
-- Quality, strength and dilution take their weight from the two industry readings, which are
-- untested judgement: cheapness with quality, and share issuance by small loss-makers, are
-- better-tested findings.
SELECT * FROM (VALUES
    ('established', 'thesis', 0.30),
    ('established', 'quality', 0.20),
    ('established', 'history', 0.15),
    ('established', 'peers', 0.15),
    ('established', 'strength', 0.10),
    ('established', 'long_term', 0.05),
    ('established', 'hype', 0.05),
    ('cash_burning', 'thesis', 0.30),
    ('cash_burning', 'history', 0.20),
    ('cash_burning', 'peers', 0.15),
    ('cash_burning', 'funding', 0.15),
    ('cash_burning', 'dilution', 0.10),
    ('cash_burning', 'long_term', 0.05),
    ('cash_burning', 'hype', 0.05),
    ('early_stage', 'thesis', 0.35),
    ('early_stage', 'peers', 0.15),
    ('early_stage', 'funding', 0.20),
    ('early_stage', 'dilution', 0.10),
    ('early_stage', 'long_term', 0.10),
    ('early_stage', 'hype', 0.10)
) AS t(ruleset, part, weight)
