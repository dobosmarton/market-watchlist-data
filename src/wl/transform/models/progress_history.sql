MODEL (
    name marts.progress_history,
    kind VIEW
);

-- How far each company moved toward paying its own way in each fiscal year, against the
-- fiscal year before it: one row per company and pair of consecutive fiscal years on file.
-- The pair ending in the company's latest fiscal year (latest) is marts.progress, which the
-- score's progress part grades for an emerging company (marts.measured_parts); the backtest
-- of that part reads the older ones.
--   revenue_growth_pct        revenue growth, where the year before had revenue
--   gross_margin_pct          gross profit over revenue in the year
--   gross_margin_change_pts   the change in gross margin, in percentage points
--   incremental_margin        the change in operating profit for each unit of revenue added:
--                             above 0, new revenue reached operating profit; below 0, costs
--                             grew faster. NULL when revenue did not grow, since a fall in
--                             revenue makes the ratio's sign meaningless
--   burn_change_pct           the change in cash burn (free cash flow going out), where the
--                             year before burned cash: below 0 the burn fell, below -100
--                             free cash flow turned positive
WITH ranked AS (
    SELECT
        slug, fiscal_year, period_end, revenue, gross_profit, op_income, fcf,
        row_number() OVER (PARTITION BY slug ORDER BY period_end DESC) AS recency
    FROM marts.fin_annual
),

paired AS (
    SELECT
        n.slug, n.fiscal_year, n.period_end, p.fiscal_year AS prior_year,
        n.revenue, p.revenue AS prior_revenue,
        n.gross_profit / nullif(n.revenue, 0) * 100 AS gross_margin_pct,
        p.gross_profit / nullif(p.revenue, 0) * 100 AS prior_gross_margin_pct,
        n.op_income, p.op_income AS prior_op_income,
        n.fcf, p.fcf AS prior_fcf,
        n.recency = 1 AS latest
    FROM ranked AS n
    JOIN ranked AS p
        ON p.slug = n.slug AND p.recency = n.recency + 1 AND p.fiscal_year = n.fiscal_year - 1
)

SELECT
    slug, fiscal_year, prior_year,
    CASE WHEN prior_revenue > 0 THEN (revenue / prior_revenue - 1) * 100 END
        AS revenue_growth_pct,
    gross_margin_pct,
    CASE WHEN revenue > 0 AND prior_revenue > 0 THEN gross_margin_pct - prior_gross_margin_pct END
        AS gross_margin_change_pts,
    CASE WHEN revenue > prior_revenue
        THEN (op_income - prior_op_income) / (revenue - prior_revenue)
    END AS incremental_margin,
    fcf, prior_fcf,
    CASE WHEN prior_fcf < 0 THEN (prior_fcf - fcf) / abs(prior_fcf) * 100 END AS burn_change_pct,
    period_end, latest
FROM paired
