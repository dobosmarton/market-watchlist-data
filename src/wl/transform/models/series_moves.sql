MODEL (
    name marts.series_moves,
    kind VIEW
);

-- The sector series each industry file names (raw_industry_series): a commodity future, or a
-- fund standing in for a price (its name says proxy). Per industry and series, the last daily
-- close from Yahoo (raw_series_closes) and its change over 1, 3 and 12 months, counted in
-- trading days as in price_signals: 21 closes is about a month, 63 three and 252 a year. A
-- change without its full window stays null, and a series without closes has none.
WITH closes AS (
    SELECT
        symbol,
        date,
        close,
        ccy,
        source,
        row_number() OVER (PARTITION BY symbol ORDER BY date DESC) AS newest,
        lag(close, 21) OVER (PARTITION BY symbol ORDER BY date) AS close_1m,
        lag(close, 63) OVER (PARTITION BY symbol ORDER BY date) AS close_3m,
        lag(close, 252) OVER (PARTITION BY symbol ORDER BY date) AS close_12m
    FROM main.raw_series_closes
)
SELECT
    s.industry,
    s.symbol,
    s.name,
    c.date,
    c.close,
    c.ccy,
    100 * (c.close - c.close_1m) / c.close_1m AS change_1m_pct,
    100 * (c.close - c.close_3m) / c.close_3m AS change_3m_pct,
    100 * (c.close - c.close_12m) / c.close_12m AS change_12m_pct,
    c.source
FROM main.raw_industry_series AS s
LEFT JOIN closes AS c ON c.symbol = s.symbol AND c.newest = 1
