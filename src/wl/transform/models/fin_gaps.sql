MODEL (
    name marts.fin_gaps,
    kind VIEW
);

-- Concepts missing from each company's latest fiscal year, and companies with no annual
-- figures at all (missing lists every concept). Also a market cap far from the data
-- source's (both in EUR), which points at a wrong share count: a split, a unit, a class of
-- shares left out. `wl gaps` prints this after a refresh.
WITH limits AS (
    -- below it, timing and the pre-funded warrants we count and a data source leaves out
    -- explain most of the difference
    SELECT 25 AS market_cap_tolerance_pct
),
latest AS (
    SELECT * FROM marts.fin_annual
    QUALIFY row_number() OVER (PARTITION BY slug ORDER BY period_end DESC) = 1
),
listed AS (
    -- how far (%) our market cap is from the data source's latest
    SELECT
        v.slug, f.source,
        (v.market_cap_eur / (f.market_cap / x.eur_rate) - 1) * 100 AS market_cap_gap_pct
    FROM marts.valuation AS v
    JOIN main.raw_listing_figures AS f ON f.slug = v.slug
    JOIN marts.fx_latest AS x ON x.quote = f.ccy
    QUALIFY row_number() OVER (PARTITION BY v.slug ORDER BY f.as_of DESC) = 1
),
checked AS (
    SELECT
        c.slug,
        l.period_end,
        list_filter([
            CASE WHEN l.revenue IS NULL THEN 'revenue' END,
            CASE WHEN l.op_income IS NULL THEN 'op_income' END,
            CASE WHEN l.net_income IS NULL THEN 'net_income' END,
            CASE WHEN l.cfo IS NULL THEN 'cfo' END,
            CASE WHEN l.capex IS NULL THEN 'capex' END,
            CASE WHEN l.dna IS NULL THEN 'dna' END,
            CASE WHEN l.cash IS NULL THEN 'cash' END,
            CASE WHEN l.debt IS NULL THEN 'debt' END,
            CASE WHEN l.shares_diluted IS NULL THEN 'shares_diluted' END,
            -- isfinite first: a NaN gap sorts above every number
            CASE
                WHEN isfinite(s.market_cap_gap_pct)
                 AND abs(s.market_cap_gap_pct) > lim.market_cap_tolerance_pct
                    THEN printf(
                        'market cap %+.0f%% against %s''s: check the share count',
                        s.market_cap_gap_pct, s.source
                    )
            END
        ], lambda gap: gap IS NOT NULL) AS missing
    FROM main.companies AS c
    LEFT JOIN latest AS l USING (slug)
    LEFT JOIN listed AS s USING (slug)
    CROSS JOIN limits AS lim
)
SELECT * FROM checked
WHERE len(missing) > 0
ORDER BY slug
