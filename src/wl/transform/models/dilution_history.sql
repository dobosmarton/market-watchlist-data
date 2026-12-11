MODEL (
    name marts.dilution_history,
    kind VIEW
);

-- How fast each company's share count grew, as each fiscal year's annual report left it: one
-- row per company and fiscal year with a share count. The newest (latest) is marts.dilution,
-- which the score's dilution part grades (marts.measured_parts); the backtest of that part
-- reads the older ones.
-- The count is each fiscal year's weighted average of basic shares (diluted where no basic
-- count is filed), on today's share basis (marts.share_basis), so a split is not growth.
-- growth_1y_pct compares the year with the one before (ending 11-13 months earlier);
-- growth_3y_pct is the yearly rate over three years (33-39 months). A year that began before
-- the company's first monthly close is no base: its weighted count holds the shares from
-- before the listing for only part of the year, so the listing would show as growth.
-- growth_pct is the faster of the two rates, which the score reads; the signal reads
-- growth_1y_pct.
WITH listed AS (
    SELECT slug, min(date) AS since FROM main.raw_prices_monthly GROUP BY slug
),

filed AS (
    SELECT
        f.slug, f.period_end, f.fiscal_year,
        coalesce(f.shares_basic, f.shares_diluted) * b.basis_factor AS shares,
        coalesce(f.period_end - INTERVAL 1 YEAR >= l.since, TRUE) AS listed_all_year
    FROM marts.fin_annual AS f
    JOIN marts.share_basis AS b USING (slug, period_end)
    LEFT JOIN listed AS l USING (slug)
),

-- NaN compares above every number, so a count must be finite as well as positive
counts AS (
    SELECT *, row_number() OVER (PARTITION BY slug ORDER BY period_end DESC) = 1 AS latest
    FROM filed
    WHERE isfinite(shares) AND shares > 0
),

rates AS (
    SELECT
        n.slug, n.period_end, n.fiscal_year, n.shares,
        (n.shares / p.shares - 1) * 100 AS growth_1y_pct,
        (power(n.shares / o.shares, 1.0 / 3) - 1) * 100 AS growth_3y_pct,
        n.latest
    FROM counts AS n
    LEFT JOIN counts AS p
        ON p.slug = n.slug AND p.listed_all_year
        AND date_diff('month', p.period_end, n.period_end) BETWEEN 11 AND 13
    LEFT JOIN counts AS o
        ON o.slug = n.slug AND o.listed_all_year
        AND date_diff('month', o.period_end, n.period_end) BETWEEN 33 AND 39
)

SELECT
    slug, period_end, fiscal_year, shares, growth_1y_pct, growth_3y_pct,
    greatest(growth_1y_pct, growth_3y_pct) AS growth_pct,
    latest
FROM rates
