MODEL (
    name marts.score_weights,
    kind VIEW
);

-- The decision score's rulesets: the parts each one weighs, and how much. A ruleset's weights
-- add up to 1; a part it does not list is not scored for its companies. A company's ruleset
-- is its strategy (marts.profile; see ruleset_of in marts.score_parts):
--   established   cheap on its own history and against its peers, and how good and how safe
--                 the business is
--   emerging      revenue but no lasting profit, a small bet: the progress its figures show,
--                 how long its cash lasts, how many shares it issues and its peers
--   pre_revenue   a small bet on milestones: our view and the record of its checks (its
--                 progress) carry half the weight, its cash and share count most of the rest,
--                 and its peers little, since cheap against peers' cash says little here
-- Quality, strength and dilution take their weight from the two industry readings, which are
-- untested judgement: cheapness with quality, and share issuance by small loss-makers, are
-- better-tested findings. Progress replaces own history for the small bets: a company
-- changing this fast has no past multiple worth comparing with.
SELECT * FROM (VALUES
    ('established', 'thesis', 0.30),
    ('established', 'quality', 0.20),
    ('established', 'history', 0.15),
    ('established', 'peers', 0.15),
    ('established', 'strength', 0.10),
    ('established', 'long_term', 0.05),
    ('established', 'hype', 0.05),
    ('emerging', 'thesis', 0.30),
    ('emerging', 'progress', 0.20),
    ('emerging', 'peers', 0.15),
    ('emerging', 'funding', 0.15),
    ('emerging', 'dilution', 0.10),
    ('emerging', 'long_term', 0.05),
    ('emerging', 'hype', 0.05),
    ('pre_revenue', 'thesis', 0.30),
    ('pre_revenue', 'progress', 0.20),
    ('pre_revenue', 'funding', 0.20),
    ('pre_revenue', 'dilution', 0.10),
    ('pre_revenue', 'peers', 0.10),
    ('pre_revenue', 'long_term', 0.05),
    ('pre_revenue', 'hype', 0.05)
) AS t(ruleset, part, weight)
