MODEL (
    name marts.strength,
    kind VIEW
);

-- How safe each company's balance sheet is, and whether it hands shares back: one row per
-- company. The score's strength part grades these on fixed thresholds (marts.measured_parts).
--   net_debt, ebitda   marts.valuation's (trailing twelve months where interim reports allow),
--                      in the reporting currency (ccy); net_debt_ebitda is NULL without a
--                      positive EBITDA
--   interest_cover     the latest fiscal year's operating profit over its interest expense,
--                      NULL where none was filed (marts.strength_history)
--   share_growth_3y_pct  the share count's yearly growth over three years (marts.dilution)
WITH latest AS (
    SELECT slug, fiscal_year, interest_cover FROM marts.strength_history WHERE latest
)

SELECT
    c.slug, v.reporting_ccy AS ccy, v.net_debt, v.ebitda, v.net_debt_ebitda,
    y.fiscal_year, y.interest_cover,
    d.growth_3y_pct AS share_growth_3y_pct
FROM main.companies AS c
LEFT JOIN marts.valuation AS v USING (slug)
LEFT JOIN latest AS y USING (slug)
LEFT JOIN marts.dilution AS d USING (slug)
