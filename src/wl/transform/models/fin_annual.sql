MODEL (
    name marts.fin_annual,
    kind VIEW
);

-- One row per company and fiscal year with the mapped concepts in the reporting currency.
-- Cash and debt come from marts.balance_sheet (basis 'annual'), where debt is worked out; net
-- debt takes off cash and short-term investments, and is NULL where no cash was filed.
-- EBITDA adds back the write-downs inside operating profit (write_downs), as the peers'
-- figures typed from their reports do: a D&A line that includes them, else the write-downs
-- net of reversals, else the largest of the aggregate and the sum of the asset classes; all
-- from the filing that gives the year's operating income. It also leaves out one-off gains
-- typed under `adjustments:` in financials/<slug>.yaml (one_off_gains), which no filing tags.
-- Gross profit is the filed line, else revenue less the cost of revenue.
WITH revenue_years AS (
    SELECT DISTINCT slug, period_end FROM marts.fin_annual_long WHERE concept = 'revenue'
),
flows AS (
    -- fiscal years are anchored on the period end of the revenue line, and of the net income
    -- line where no revenue year ends within 11 months (one fiscal year): a company without
    -- revenue (a clinical-stage biotech) still has its years, while a net income for another
    -- 12-month span (a changed fiscal year end) adds no second year. Revenue stays null there,
    -- never 0, which would read as a fall to nothing.
    SELECT slug, period_end FROM revenue_years
    UNION
    SELECT n.slug, n.period_end
    FROM marts.fin_annual_long AS n
    WHERE n.concept = 'net_income'
      AND NOT EXISTS (
          SELECT 1 FROM revenue_years AS r
          WHERE r.slug = n.slug AND abs(date_diff('day', r.period_end, n.period_end)) < 335
      )
),
wide AS (
    SELECT
        y.slug,
        y.period_end,
        year(y.period_end) AS fiscal_year,
        max(CASE WHEN l.concept = 'revenue' THEN l.value END) AS revenue,
        max(CASE WHEN l.concept = 'op_income' THEN l.value END) AS op_income,
        max(CASE WHEN l.concept = 'net_income' THEN l.value END) AS net_income,
        max(CASE WHEN l.concept = 'gross_profit' THEN l.value END) AS gross_profit_reported,
        max(CASE WHEN l.concept = 'cost_of_revenue' THEN l.value END) AS cost_of_revenue,
        max(CASE WHEN l.concept = 'interest_expense' THEN l.value END) AS interest_expense,
        max(CASE WHEN l.concept = 'cfo' THEN l.value END) AS cfo,
        max(CASE WHEN l.concept = 'share_based_pay' THEN l.value END) AS share_based_pay,
        max(CASE WHEN l.concept = 'capex' THEN l.value END) AS capex,
        max(CASE WHEN l.concept = 'dna' THEN l.value END) AS dna_reported,
        max(CASE WHEN l.concept = 'dep_ppe' THEN l.value END) AS dep_ppe,
        max(CASE WHEN l.concept = 'dep_rou' THEN l.value END) AS dep_rou,
        max(CASE WHEN l.concept = 'amort' THEN l.value END) AS amort,
        max(CASE WHEN l.concept = 'dna_impairment' THEN l.value END) AS dna_impairment,
        max(CASE WHEN l.concept = 'one_off_gains' THEN l.value END) AS one_off_gains,
        any_value(b.cash) AS cash,
        any_value(b.short_term_investments) AS short_term_investments,
        any_value(b.debt_total) AS debt_total,
        any_value(b.debt_noncurrent) AS debt_noncurrent,
        any_value(b.debt_current) AS debt_current,
        any_value(b.debt) AS balance_sheet_debt,
        max(CASE WHEN l.concept = 'equity' THEN l.value END) AS equity,
        max(CASE WHEN l.concept = 'total_assets' THEN l.value END) AS total_assets,
        max(CASE WHEN l.concept = 'shares_diluted' THEN l.value END) AS shares_reported,
        max(CASE WHEN l.concept = 'shares_basic' THEN l.value END) AS shares_basic,
        max(CASE WHEN l.concept = 'eps_diluted' THEN l.value END) AS eps_diluted,
        -- the year's revenue line names the filing, else its net income line
        coalesce(
            max(l.source) FILTER (WHERE l.concept = 'revenue'),
            max(l.source) FILTER (WHERE l.concept = 'net_income'),
            max(l.source)
        ) AS source,
        coalesce(
            max(l.source_url) FILTER (WHERE l.concept = 'revenue'),
            max(l.source_url) FILTER (WHERE l.concept = 'net_income'),
            max(l.source_url)
        ) AS source_url
    FROM flows AS y
    LEFT JOIN marts.fin_annual_long AS l ON l.slug = y.slug AND l.period_end = y.period_end
    LEFT JOIN marts.balance_sheet AS b
        ON b.slug = y.slug AND b.period_end = y.period_end AND b.basis = 'annual'
    GROUP BY ALL
),
summed AS (
    -- some filers tag depreciation and amortisation only as separate lines, or only with
    -- the write-downs in one line
    SELECT
        * EXCLUDE (dna_reported, dep_ppe, dep_rou, amort, dna_impairment),
        coalesce(
            dna_reported, dep_ppe + coalesce(dep_rou, 0) + coalesce(amort, 0), dna_impairment
        ) AS dna
    FROM wide
),
write_down_lines AS (
    -- only lines of the filing that gives the year's operating income: a later report that
    -- restates the year (a business moved to discontinued operations) can leave out a
    -- write-down an earlier report tagged, which must not come back beside its figures
    SELECT
        w.slug,
        w.period_end,
        max(w.value) FILTER (WHERE w.concept = 'dna_impairment') AS dna_impairment,
        max(w.value) FILTER (WHERE w.concept = 'impairment_net') AS impairment_net,
        max(w.value) FILTER (WHERE w.concept = 'impairment') AS impairment_total,
        -- goodwill and intangibles plus tangible assets: one row per concept, so a sum of two
        sum(w.value) FILTER (
            WHERE w.concept IN ('impairment_intangible', 'impairment_tangible')
        ) AS impairment_by_class
    FROM marts.fin_annual_long AS w
    JOIN marts.fin_annual_long AS o
        ON o.slug = w.slug AND o.period_end = w.period_end AND o.concept = 'op_income'
       AND o.accession IS NOT DISTINCT FROM w.accession
    WHERE w.concept IN (
        'dna_impairment', 'impairment_net', 'impairment', 'impairment_intangible',
        'impairment_tangible'
    )
    GROUP BY w.slug, w.period_end
),
adjusted AS (
    SELECT
        s.*,
        CASE
            -- a D&A line that includes them gives them as its difference from D&A
            WHEN d.dna_impairment IS NOT NULL THEN d.dna_impairment - s.dna
            ELSE coalesce(d.impairment_net, greatest(d.impairment_total, d.impairment_by_class))
        END AS write_downs
    FROM summed AS s
    LEFT JOIN write_down_lines AS d USING (slug, period_end)
)
SELECT
    w.* EXCLUDE (shares_reported, balance_sheet_debt, gross_profit_reported, cost_of_revenue),
    c.reporting_ccy AS ccy,
    coalesce(w.gross_profit_reported, w.revenue - w.cost_of_revenue) AS gross_profit,
    -- most ESEF filers tag diluted EPS but not the share count behind it
    coalesce(w.shares_reported, w.net_income / nullif(w.eps_diluted, 0)) AS shares_diluted,
    w.balance_sheet_debt AS debt,
    coalesce(w.balance_sheet_debt, 0) - w.cash - coalesce(w.short_term_investments, 0)
        AS net_debt,
    w.op_income / nullif(w.revenue, 0) * 100 AS op_margin_pct,
    w.cfo - w.capex AS fcf,
    w.op_income + w.dna + coalesce(w.write_downs, 0) - coalesce(w.one_off_gains, 0) AS ebitda
FROM adjusted AS w
JOIN main.companies AS c USING (slug)
