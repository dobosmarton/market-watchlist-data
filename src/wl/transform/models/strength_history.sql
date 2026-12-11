MODEL (
    name marts.strength_history,
    kind VIEW
);

-- How safe each company's balance sheet was, as each fiscal year's annual report showed it:
-- one row per company and fiscal year, in the reporting currency (ccy). marts.strength reads
-- the latest (latest) for the interest cover, but takes today's debt from the trailing twelve
-- months where interim reports allow; the backtest of the strength part reads every row.
--   net_debt, ebitda      the year's (marts.fin_annual); net_debt_ebitda is NULL without a
--                         positive EBITDA
--   interest_cover        operating profit over interest expense, NULL where none was filed
--   share_growth_3y_pct   the share count's yearly growth over the three years to the year's
--                         end (marts.dilution_history)
SELECT
    f.slug, f.ccy, f.fiscal_year, f.period_end,
    f.net_debt, f.ebitda,
    CASE WHEN f.ebitda > 0 THEN f.net_debt / f.ebitda END AS net_debt_ebitda,
    CASE WHEN f.interest_expense > 0 THEN f.op_income / f.interest_expense END AS interest_cover,
    d.growth_3y_pct AS share_growth_3y_pct,
    row_number() OVER (PARTITION BY f.slug ORDER BY f.period_end DESC) = 1 AS latest
FROM marts.fin_annual AS f
LEFT JOIN marts.dilution_history AS d USING (slug, period_end)
