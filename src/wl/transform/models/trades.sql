MODEL (
    name marts.trades,
    kind VIEW
);

-- Our own trades, each with the position it leaves: the shares held and their cost basis in
-- the trading currency and in EUR, and what a sell realised.
-- Cost is average cost with fees included: a buy adds what it cost, a sell takes out its
-- share of the basis (so the average cost per share stays put) and realises the proceeds,
-- net of the fee, minus that share. A holding ends when the shares reach zero; a later buy
-- starts a new one (holding = 1, 2, ...) whose cost owes nothing to the earlier one.
-- EUR amounts use the rate of the trade's own day: the one typed in the file, else the ECB
-- reference rate on or before that day (NULL when the stored rates do not reach back that far).
WITH limits AS (
    -- a share count closer to zero than this is rounding, not a holding
    -- (SHARE_ROUNDING in wl/sources/trades.py, which refuses a sell beyond it)
    SELECT 1e-9 AS share_rounding
),
rated AS (
    SELECT
        t.id, t.seq, t.slug, t.date, t.side, t.shares, t.price, t.ccy, t.fee, t.note,
        CASE
            WHEN t.ccy = 'EUR' THEN 1.0
            ELSE coalesce(
                t.eur_rate,
                (SELECT arg_max(fx.rate, fx.date) FROM main.raw_fx AS fx
                 WHERE fx.base = 'EUR' AND fx.quote = t.ccy AND fx.date <= t.date)
            )
        END AS eur_rate,
        CASE WHEN t.side = 'buy' THEN t.shares ELSE -t.shares END AS share_change,
        t.shares * t.price AS amount,
        -- what a buy cost, or what a sell brought in, after the fee
        CASE WHEN t.side = 'buy' THEN t.shares * t.price + t.fee
             ELSE t.shares * t.price - t.fee END AS net_amount
    FROM main.raw_trades AS t
),
running AS (
    SELECT *, sum(share_change) OVER (PARTITION BY slug ORDER BY seq) AS held
    FROM rated
),
-- emptied: this trade sold the position out
flagged AS (
    SELECT r.*, r.held < l.share_rounding AS emptied
    FROM running AS r
    CROSS JOIN limits AS l
),
holdings AS (
    -- the number of earlier trades that emptied the position, plus one
    SELECT
        *,
        1 + coalesce(sum(emptied::INTEGER) OVER (
            PARTITION BY slug ORDER BY seq ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ), 0) AS holding
    FROM flagged
),
kept AS (
    -- the share of the basis a sell leaves in place; the sell that empties the position
    -- leaves none and is handled below, so it counts as 1 here to keep the product usable
    SELECT
        *,
        CASE WHEN side = 'sell' AND NOT emptied THEN held / (held + shares) ELSE 1.0 END
            AS kept_share
    FROM holdings
),
scaled AS (
    -- the share of the holding's basis that the sells so far left in place: the running
    -- product of kept_share, as exp of a running sum of logs (SQL has no product window)
    SELECT *, exp(sum(ln(kept_share)) OVER (PARTITION BY slug, holding ORDER BY seq)) AS kept_so_far
    FROM kept
),
based AS (
    -- basis after a trade = each earlier buy's cost, scaled by the sells that came after it
    SELECT
        *,
        CASE WHEN emptied THEN 0.0 ELSE kept_so_far * sum(
            CASE WHEN side = 'buy' THEN net_amount / kept_so_far ELSE 0.0 END
        ) OVER (PARTITION BY slug, holding ORDER BY seq) END AS cost_basis,
        CASE WHEN emptied THEN 0.0 ELSE kept_so_far * sum(
            CASE WHEN side = 'buy' THEN net_amount / eur_rate / kept_so_far ELSE 0.0 END
        ) OVER (PARTITION BY slug, holding ORDER BY seq) END AS cost_basis_eur
    FROM scaled
),
realised AS (
    SELECT
        *,
        lag(cost_basis, 1, 0.0) OVER (PARTITION BY slug, holding ORDER BY seq) AS basis_before,
        lag(cost_basis_eur, 1, 0.0) OVER (PARTITION BY slug, holding ORDER BY seq)
            AS basis_eur_before
    FROM based
)
SELECT
    r.id, r.seq, r.slug, c.name, r.date, r.side, r.shares, r.price, r.ccy, r.fee, r.amount,
    r.eur_rate, r.note, r.holding,
    CASE WHEN r.emptied THEN 0.0 ELSE r.held END AS shares_after,
    r.cost_basis,
    r.cost_basis_eur,
    CASE WHEN r.side = 'sell' THEN r.net_amount - (r.basis_before - r.cost_basis) END AS realised,
    CASE WHEN r.side = 'sell'
        THEN r.net_amount / r.eur_rate - (r.basis_eur_before - r.cost_basis_eur) END
        AS realised_eur
FROM realised AS r
JOIN main.companies AS c USING (slug)
