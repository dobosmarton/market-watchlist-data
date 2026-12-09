MODEL (
    name marts.listing_multiples,
    kind VIEW
);

-- Every valuation multiple of a listed share, a watchlist company or an industry peer, is
-- worked out here and only here: one row per share, basis and metric (ev_ebitda, pe,
-- ev_sales, price_cash). The basis says whose figures it divides by:
--   ttm       a data source's raw trailing twelve-month amounts (raw_listing_figures; its
--             ready-made ratios are never used, since they can mix the listing's and the
--             accounts' currency)
--   reported  the amounts typed in from a peer's latest annual report (raw_peers.rep_*),
--             one set per industry file that lists the peer (industry is set for these only)
-- Both are priced at today's market cap (raw_listing_figures), converted into the figures'
-- currency at the latest ECB rates; a listing that trades in that currency needs no rate (the
-- ECB publishes none for some, such as TWD). The enterprise value adds debt, takes off cash,
-- short-term investments (typed for peers; a data source's cash includes them already) and
-- equity-accounted stakes, whose profit EBITDA leaves out. A peer's typed one-off gains come
-- off its EBITDA, as ours do (marts.fin_annual). A multiple on a loss or a negative EBITDA is
-- empty. price_cash is the market cap over net cash (cash and short-term investments less
-- debt), empty without net cash: below 1, the share trades below the cash the company holds.
WITH metrics AS (
    SELECT * FROM (VALUES ('ev_ebitda'), ('pe'), ('ev_sales'), ('price_cash')) AS t(metric)
),

rate AS (
    SELECT quote, eur_rate FROM marts.fx_latest
),

figures AS (
    SELECT
        symbol, CAST(NULL AS VARCHAR) AS industry, 'ttm' AS basis, source,
        fin_ccy AS ccy, revenue, ebitda, net_income, cash, debt,
        CAST(NULL AS DOUBLE) AS associates, CAST(NULL AS DOUBLE) AS short_term_investments
    FROM main.raw_listing_figures

    UNION ALL

    SELECT
        symbol, industry, 'reported', 'report',
        rep_ccy, rep_revenue, rep_ebitda - coalesce(rep_one_off_gains, 0), rep_net_income,
        rep_cash, rep_debt, rep_associates, rep_short_term_investments
    FROM main.raw_peers
    WHERE rep_period_end IS NOT NULL
),

-- today's market cap in the figures' currency
priced AS (
    SELECT
        f.*,
        l.slug,
        CASE
            WHEN l.ccy = f.ccy THEN l.market_cap
            ELSE l.market_cap * fig.eur_rate / quoted.eur_rate
        END AS market_cap
    FROM figures AS f
    JOIN main.raw_listing_figures AS l USING (symbol)
    LEFT JOIN rate AS quoted ON quoted.quote = l.ccy
    LEFT JOIN rate AS fig ON fig.quote = f.ccy
),

valued AS (
    SELECT
        *,
        market_cap + coalesce(debt, 0) - cash - coalesce(short_term_investments, 0)
            - coalesce(associates, 0) AS enterprise_value,
        cash + coalesce(short_term_investments, 0) - coalesce(debt, 0) AS net_cash
    FROM priced
)

SELECT
    v.symbol, v.slug, v.industry, v.basis, v.source, v.ccy, v.market_cap,
    v.enterprise_value, m.metric,
    CASE m.metric
        WHEN 'ev_ebitda' THEN CASE WHEN v.ebitda > 0 THEN v.enterprise_value / v.ebitda END
        WHEN 'pe' THEN CASE WHEN v.net_income > 0 THEN v.market_cap / v.net_income END
        WHEN 'ev_sales' THEN CASE WHEN v.revenue > 0 THEN v.enterprise_value / v.revenue END
        WHEN 'price_cash' THEN CASE WHEN v.net_cash > 0 THEN v.market_cap / v.net_cash END
    END AS value
FROM valued AS v
CROSS JOIN metrics AS m
