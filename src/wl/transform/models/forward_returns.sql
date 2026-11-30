MODEL (
    name marts.forward_returns,
    kind VIEW
);

-- What followed each month-end for each watchlist company, over each horizon: its return,
-- dividends included, against its industry's peers and against the benchmark index.
--   return_pct        in its own currency
--   return_eur_pct    in EUR (ECB month-end rates)
--   peers_return_pct  the median return of its industry's peers (not excluded), each in its
--                     own currency, when at least min_peers have both closes
--   index_return_pct  the benchmark index, in EUR
--   excess_peers_pct  return_pct - peers_return_pct
--   excess_index_pct  return_eur_pct - index_return_pct
-- A horizon that has not passed yet has no row. All in percentage points.
WITH limits AS (
    SELECT 3 AS min_peers  -- as in peer_valuation
),

-- each month-end paired with the month-end each horizon later
spans AS (
    SELECT
        s.key, s.kind, s.date AS month, h.horizon,
        s.adj_close AS start_close, s.adj_close_eur AS start_eur,
        e.adj_close AS end_close, e.adj_close_eur AS end_eur
    FROM marts.month_closes AS s
    CROSS JOIN marts.return_horizons AS h
    JOIN marts.month_closes AS e
        ON e.key = s.key AND e.date = last_day(s.date + to_months(h.horizon))
),

company AS (
    SELECT
        key AS slug, month, horizon,
        (end_close / start_close - 1) * 100 AS return_pct,
        (end_eur / start_eur - 1) * 100 AS return_eur_pct
    FROM spans
    WHERE kind = 'company'
),

peer_returns AS (
    SELECT
        m.slug, s.month, s.horizon,
        median((s.end_close / s.start_close - 1) * 100) AS median_pct,
        count(*) AS peers_used
    FROM main.raw_industry_members AS m
    JOIN main.raw_peers AS p ON p.industry = m.industry AND p.excluded IS NULL
    JOIN spans AS s ON s.key = p.symbol AND s.kind = 'peer'
    GROUP BY m.slug, s.month, s.horizon
),

-- the peers' median counts only when enough of them have both closes
peers AS (
    SELECT
        r.slug, r.month, r.horizon, r.peers_used,
        CASE WHEN r.peers_used >= l.min_peers THEN r.median_pct END AS peers_return_pct
    FROM peer_returns AS r
    CROSS JOIN limits AS l
),

benchmark AS (
    SELECT month, horizon, (end_eur / start_eur - 1) * 100 AS index_return_pct
    FROM spans
    WHERE kind = 'index'
)

SELECT
    c.slug, c.month, c.horizon, c.return_pct, c.return_eur_pct,
    p.peers_return_pct, coalesce(p.peers_used, 0) AS peers_used, b.index_return_pct,
    c.return_pct - p.peers_return_pct AS excess_peers_pct,
    c.return_eur_pct - b.index_return_pct AS excess_index_pct
FROM company AS c
LEFT JOIN peers AS p USING (slug, month, horizon)
LEFT JOIN benchmark AS b USING (month, horizon)
