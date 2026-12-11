MODEL (
    name marts.size_limits,
    kind VIEW
);

-- The owner's size rule for small bets (marts.profile's bet), and where they stand against it:
-- one row. Most small companies fail and a few pay for the rest, so each small bet gets a
-- fixed small size and all of them together a cap, both at cost and as shares of the capital
-- stated in trades.yaml (capital_eur, cash included); without it nothing is checked. A winner
-- growing past its size is not over it: only buying more is.
--   small_bet_limit_pct   the most one small bet may cost
--   small_bets_limit_pct  the most all small bets together may cost
--   small_bets, small_bets_cost_eur and small_bets_pct  the small bets held, what they cost
--                         and its share of the capital
WITH limits AS (
    SELECT 2.0 AS small_bet_limit_pct, 20.0 AS small_bets_limit_pct
),

capital AS (
    SELECT (SELECT capital_eur FROM main.raw_capital) AS capital_eur  -- null without one
),

small_bets AS (
    SELECT count(*) AS small_bets, coalesce(sum(cost_eur), 0) AS cost_eur
    FROM marts.positions
    WHERE bet = 'small bet'
)

SELECT
    c.capital_eur,
    l.small_bet_limit_pct,
    l.small_bets_limit_pct,
    b.small_bets,
    b.cost_eur AS small_bets_cost_eur,
    b.cost_eur / c.capital_eur * 100 AS small_bets_pct
FROM limits AS l
CROSS JOIN capital AS c
CROSS JOIN small_bets AS b
