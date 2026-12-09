MODEL (
    name marts.funding,
    kind VIEW
);

-- How long each company's cash lasts: one row per company with a fiscal year.
-- burns_cash: an operating loss and cash going out of operations over the same period.
-- cash_burn: capex less operating cash flow over that period (capex never tagged counts as
-- none). The period is the trailing twelve months where filed interim figures make operating
-- income, operating cash flow and capex all trailing, else the latest fiscal year: never a
-- trailing flow beside a fiscal year's (marts.fin_ttm can pair them), and never a data
-- source's quarters (ttm_source 'yahoo'), whose figures stay out of the decision score.
-- runway_years: cash and short-term investments of the newest filed balance sheet (as of
-- balance_sheet_end) over a year's burn, for a company that burns cash.
WITH figures AS (
    SELECT
        t.slug, t.ccy, t.cash, t.short_term_investments, t.balance_sheet_end,
        coalesce(
            t.basis = 'ttm' AND t.ttm_source = 'filed'
            AND list_contains(t.ttm_figures, 'op_income')
            AND list_contains(t.ttm_figures, 'cfo')
            AND (list_contains(t.ttm_figures, 'capex') OR y.capex IS NULL),
            FALSE
        ) AS trailing,
        t.period_end AS ttm_end, t.op_income AS ttm_op_income, t.cfo AS ttm_cfo,
        t.capex AS ttm_capex,
        y.period_end AS fiscal_year_end, y.op_income AS fy_op_income, y.cfo AS fy_cfo,
        y.capex AS fy_capex
    FROM marts.fin_ttm AS t
    JOIN marts.fin_annual AS y ON y.slug = t.slug AND y.period_end = t.fiscal_year_end
),

period AS (
    SELECT
        slug, ccy, cash, short_term_investments, balance_sheet_end,
        CASE WHEN trailing THEN 'ttm' ELSE 'annual' END AS basis,
        CASE WHEN trailing THEN ttm_end ELSE fiscal_year_end END AS period_end,
        CASE WHEN trailing THEN ttm_op_income ELSE fy_op_income END AS op_income,
        CASE WHEN trailing THEN ttm_cfo ELSE fy_cfo END AS cfo,
        CASE WHEN trailing THEN ttm_capex ELSE fy_capex END AS capex
    FROM figures
),

burning AS (
    SELECT
        *,
        coalesce(op_income < 0 AND cfo < 0, FALSE) AS burns_cash,
        coalesce(capex, 0) - cfo AS burn
    FROM period
)

SELECT
    slug, basis, period_end, ccy, op_income, cfo, capex, burns_cash,
    CASE WHEN burns_cash THEN burn END AS cash_burn,
    cash, short_term_investments, balance_sheet_end,
    CASE
        WHEN burns_cash AND burn > 0 AND cash IS NOT NULL
            THEN (cash + coalesce(short_term_investments, 0)) / burn
    END AS runway_years
FROM burning
