MODEL (
    name marts.composite_backtest,
    kind VIEW
);

-- The parts tried on the past taken together, one row per company, month-end and horizon: the
-- weighted average of the part scores the backtests give that month (the own history and the
-- parts graded from filed figures) on the weights of the company's ruleset today, the weights
-- of missing parts shared among the rest, in a month with at least two parts; with the excess
-- return that followed over peers and index. Worked out in marts.backtests, with what it
-- leaves out and why it is no ground for a weight or a threshold.
SELECT slug, month, horizon, part_score, excess_peers_pct, excess_index_pct
FROM marts.backtests
WHERE part = 'composite'
