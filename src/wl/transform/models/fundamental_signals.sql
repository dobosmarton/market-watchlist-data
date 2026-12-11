MODEL (
    name marts.fundamental_signals,
    kind VIEW
);

-- Growth and margin trend per company: its latest fiscal year against the year before and
-- three years before, in the reporting currency. A comparison needs that earlier year on
-- file (ending 11-13 or 33-39 months before), so a missing year leaves it null.
-- The ttm_ columns compare the trailing twelve months (marts.fin_ttm, to ttm_end) with that
-- latest fiscal year, so they move after every quarter; null where the figure is not trailing.
-- That mixes overlapping periods, so where the company's own interim figures allow, the yoy_
-- columns compare the latest twelve months with the twelve months a year before
-- (marts.year_on_year; yoy_basis 'ttm', else 'annual': the two latest fiscal years), each
-- flow to its own period end, and quarter_ the latest quarter with the same one a year
-- before. A figure worked out from two flows needs both on the same basis and period:
--   yoy_op_margin_pct and its change   operating income over revenue
--   yoy_burn and its change            capex less operating cash flow, where it is above 0
--                                      in both periods; capex the fiscal year never tagged
--                                      counts as none, as in marts.funding
WITH latest AS (
    SELECT * FROM marts.fin_annual
    QUALIFY row_number() OVER (PARTITION BY slug ORDER BY period_end DESC) = 1
),

yoy AS (
    SELECT
        r.slug,
        r.basis AS yoy_basis,
        r.period_end AS yoy_end,
        r.value AS revenue,
        r.prior_value AS prior_revenue,
        r.quarter_end,
        r.quarter_value AS quarter_revenue,
        r.prior_quarter_value AS prior_quarter_revenue,
        o.period_end AS op_income_end,
        o.value AS op_income,
        o.prior_value AS prior_op_income,
        o.basis = r.basis AND o.period_end = r.period_end AS margin_comparable,
        c.period_end AS cfo_end,
        c.value AS cfo,
        c.prior_value AS prior_cfo,
        coalesce(x.value, 0) - c.value AS burn,
        coalesce(x.prior_value, 0) - c.prior_value AS prior_burn,
        x.value IS NULL OR (x.basis = c.basis AND x.period_end = c.period_end)
            AS burn_comparable
    FROM marts.year_on_year AS r
    JOIN marts.year_on_year AS o ON o.slug = r.slug AND o.concept = 'op_income'
    JOIN marts.year_on_year AS c ON c.slug = r.slug AND c.concept = 'cfo'
    JOIN marts.year_on_year AS x ON x.slug = r.slug AND x.concept = 'capex'
    WHERE r.concept = 'revenue'
)
SELECT
    l.slug,
    l.period_end,
    l.fiscal_year,
    l.ccy,
    l.revenue,
    (l.revenue / nullif(p.revenue, 0) - 1) * 100 AS revenue_growth_pct,
    -- growth from a loss means nothing
    CASE WHEN p.net_income > 0 THEN (l.net_income / p.net_income - 1) * 100 END
        AS net_income_growth_pct,
    l.op_margin_pct,
    l.op_margin_pct - p.op_margin_pct AS op_margin_change_pp,
    l.fcf / nullif(l.revenue, 0) * 100 AS fcf_margin_pct,
    CASE WHEN l.revenue > 0 AND o.revenue > 0
        THEN (power(l.revenue / o.revenue, 1.0 / 3) - 1) * 100 END AS revenue_cagr_3y_pct,
    CASE WHEN len(t.ttm_figures) > 0 THEN t.period_end END AS ttm_end,
    t.ttm_source,
    CASE WHEN list_contains(t.ttm_figures, 'revenue')
        THEN (t.revenue / nullif(l.revenue, 0) - 1) * 100 END AS ttm_revenue_change_pct,
    CASE WHEN list_contains(t.ttm_figures, 'op_margin_pct') THEN t.op_margin_pct END
        AS ttm_op_margin_pct,
    CASE WHEN list_contains(t.ttm_figures, 'op_margin_pct')
        THEN t.op_margin_pct - l.op_margin_pct END AS ttm_op_margin_change_pp,
    y.yoy_basis,
    y.yoy_end,
    CASE WHEN y.prior_revenue > 0 THEN (y.revenue / y.prior_revenue - 1) * 100 END
        AS yoy_revenue_growth_pct,
    CASE WHEN y.margin_comparable THEN y.op_income / nullif(y.revenue, 0) * 100 END
        AS yoy_op_margin_pct,
    CASE WHEN y.margin_comparable
        THEN (y.op_income / nullif(y.revenue, 0) - y.prior_op_income / nullif(y.prior_revenue, 0))
            * 100
    END AS yoy_op_margin_change_pp,
    y.quarter_end,
    CASE WHEN y.prior_quarter_revenue > 0
        THEN (y.quarter_revenue / y.prior_quarter_revenue - 1) * 100 END
        AS quarter_revenue_growth_pct,
    y.op_income_end AS yoy_op_income_end,
    y.op_income AS yoy_op_income,
    y.prior_op_income AS yoy_prior_op_income,
    y.cfo_end AS yoy_cfo_end,
    y.cfo AS yoy_cfo,
    y.prior_cfo AS yoy_prior_cfo,
    CASE WHEN y.burn_comparable THEN y.burn END AS yoy_burn,
    CASE WHEN y.burn_comparable AND y.burn > 0 AND y.prior_burn > 0
        THEN (y.burn / y.prior_burn - 1) * 100 END AS yoy_burn_change_pct
FROM latest AS l
LEFT JOIN marts.fin_ttm AS t ON t.slug = l.slug AND t.fiscal_year_end = l.period_end
LEFT JOIN yoy AS y ON y.slug = l.slug
LEFT JOIN marts.fin_annual AS p
    ON p.slug = l.slug AND date_diff('month', p.period_end, l.period_end) BETWEEN 11 AND 13
LEFT JOIN marts.fin_annual AS o
    ON o.slug = l.slug AND date_diff('month', o.period_end, l.period_end) BETWEEN 33 AND 39
