MODEL (
    name marts.quality,
    kind VIEW
);

-- How good each company's business is, from its own annual figures: one row per company with
-- a fiscal year. The score's quality part grades these on fixed thresholds (score_parts).
--   roc_pct           return on capital: operating profit over equity plus net debt (debt
--                     less cash and short-term investments), the median of the last five
--                     fiscal years whose capital is positive (roc_years of them)
--   roe_pct           return on equity, the same median over years with positive equity
--                     (roe_years): a bank's measure, since its debt is its raw material
--   cash_conversion   operating cash flow over net income across the last three fiscal years
--                     (cash_years); NULL unless each of them made a profit, as the ratio means
--                     nothing over a loss
--   fcf_after_sbc_margin_pct  free cash flow less share-based pay over revenue across the same
--                     years; NULL unless each of them filed its share-based pay, since most
--                     IFRS filers tag none and counting it as 0 would flatter them
WITH limits AS (SELECT 5 AS return_years, 3 AS cash_years),

ranked AS (
    SELECT
        *,
        equity + coalesce(debt, 0) - cash - coalesce(short_term_investments, 0) AS capital,
        row_number() OVER (PARTITION BY slug ORDER BY period_end DESC) AS recency
    FROM marts.fin_annual
),

returns AS (
    SELECT
        r.slug,
        median(r.op_income / r.capital * 100) FILTER (WHERE r.capital > 0) AS roc_pct,
        count(r.op_income) FILTER (WHERE r.capital > 0) AS roc_years,
        median(r.net_income / r.equity * 100) FILTER (WHERE r.equity > 0) AS roe_pct,
        count(r.net_income) FILTER (WHERE r.equity > 0) AS roe_years
    FROM ranked AS r
    CROSS JOIN limits AS l
    WHERE r.recency <= l.return_years
    GROUP BY r.slug
),

cash AS (
    SELECT
        r.slug,
        max(r.fiscal_year) AS fiscal_year,
        count(*) AS cash_years,
        CASE WHEN count(*) FILTER (WHERE r.net_income > 0 AND r.cfo IS NOT NULL) = count(*)
            THEN sum(r.cfo) / sum(r.net_income)
        END AS cash_conversion,
        CASE
            WHEN count(*) FILTER (
                WHERE r.fcf IS NOT NULL AND r.share_based_pay IS NOT NULL AND r.revenue > 0
            ) = count(*)
            THEN (sum(r.fcf) - sum(r.share_based_pay)) / sum(r.revenue) * 100
        END AS fcf_after_sbc_margin_pct
    FROM ranked AS r
    CROSS JOIN limits AS l
    WHERE r.recency <= l.cash_years
    GROUP BY r.slug
)

SELECT
    c.slug, c.fiscal_year, r.roc_pct, r.roc_years, r.roe_pct, r.roe_years, c.cash_years,
    c.cash_conversion, c.fcf_after_sbc_margin_pct
FROM cash AS c
JOIN returns AS r USING (slug)
