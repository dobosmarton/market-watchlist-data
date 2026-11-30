MODEL (
    name marts.month_closes,
    kind VIEW
);

-- Month-end closes with dividends reinvested (Yahoo's adjusted close), which the track
-- record's returns run on. One row per key and month-end:
--   company  a watchlist company (key = slug), also in EUR at that day's ECB rate
--   peer     an industry peer (key = Yahoo symbol), in its own currency only: peers are
--            compared in their own currencies, so currency moves do not count
--   index    the benchmark index (key = Yahoo symbol), in EUR
WITH companies AS (
    SELECT
        p.slug AS key, 'company' AS kind, p.date, p.adj_close, p.ccy,
        p.adj_close / CASE
            WHEN p.ccy = 'EUR' THEN 1.0
            -- the ECB rate of that day, or the last one before it
            ELSE (
                SELECT arg_max(fx.rate, fx.date)
                FROM main.raw_fx AS fx
                WHERE fx.base = 'EUR' AND fx.quote = p.ccy AND fx.date <= p.date
            )
        END AS adj_close_eur
    FROM main.raw_prices_monthly AS p
    WHERE p.adj_close > 0
),

market AS (
    SELECT
        symbol AS key, kind, date, adj_close, ccy,
        CASE WHEN ccy = 'EUR' THEN adj_close END AS adj_close_eur
    FROM main.raw_market_closes
)

SELECT * FROM companies
UNION ALL SELECT * FROM market
