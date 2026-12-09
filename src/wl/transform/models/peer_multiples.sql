MODEL (
    name marts.peer_multiples,
    kind VIEW
);

-- Each industry peer's multiple on the metric its industry file names (ev_ebitda, pe,
-- ev_sales or price_cash), on both bases of marts.listing_multiples:
--   reported  over the figures typed in from its latest annual report
--   ttm       over a data source's raw trailing twelve-month amounts
-- A typed `value` replaces both. peer_data is the industry's basis: 'reported' once at least
-- min_peers peers have a reported or typed multiple, else 'ttm'; value is the multiple
-- on that basis, the one the comparison uses. Excluded peers stay listed, with no value.
-- market_cap_eur and change_52w_pct describe the peer for the peers list. A negative
-- multiple (an enterprise value below zero: net cash above the market cap) counts, as the
-- cheapest there is; a loss or negative EBITDA gives none (marts.listing_multiples).
WITH limits AS (
    SELECT 3 AS min_peers  -- as in peer_valuation
),

valued AS (
    SELECT
        p.industry, p.symbol, p.name, p.excluded, i.metric, p.value AS typed,
        t.value AS ttm, r.value AS reported, p.rep_period_end, p.rep_source_url
    FROM main.raw_peers AS p
    JOIN main.raw_industries AS i ON i.key = p.industry
    LEFT JOIN marts.listing_multiples AS t
        ON t.symbol = p.symbol AND t.basis = 'ttm' AND t.metric = i.metric
    LEFT JOIN marts.listing_multiples AS r
        ON r.symbol = p.symbol AND r.industry = p.industry AND r.basis = 'reported'
        AND r.metric = i.metric
),

basis AS (
    SELECT
        industry,
        CASE
            WHEN count(*) FILTER (WHERE excluded IS NULL AND coalesce(typed, reported) IS NOT NULL)
                >= any_value(l.min_peers) THEN 'reported'
            ELSE 'ttm'
        END AS peer_data
    FROM valued
    CROSS JOIN limits AS l
    GROUP BY industry
),

market AS (
    SELECT
        f.symbol,
        f.market_cap / x.eur_rate AS market_cap_eur,
        f.change_52w * 100 AS change_52w_pct
    FROM main.raw_listing_figures AS f
    LEFT JOIN marts.fx_latest AS x ON x.quote = f.ccy
)

SELECT
    v.industry, v.symbol, v.name, v.excluded, v.metric, b.peer_data,
    v.typed, v.ttm, v.reported, v.rep_period_end, v.rep_source_url,
    CASE
        WHEN v.excluded IS NOT NULL THEN NULL
        WHEN b.peer_data = 'reported' THEN coalesce(v.typed, v.reported)
        ELSE coalesce(v.typed, v.ttm)
    END AS value,
    m.market_cap_eur, m.change_52w_pct
FROM valued AS v
JOIN basis AS b USING (industry)
LEFT JOIN market AS m USING (symbol)
