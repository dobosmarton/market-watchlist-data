MODEL (
    name marts.quality_history,
    kind VIEW
);

-- How good each company's business was, as each fiscal year's annual report left it: one row
-- per company and fiscal year, measured over that year and the years before it. The newest
-- (latest) is marts.quality, which the score's quality part grades on fixed thresholds
-- (marts.measured_parts); the backtest of that part reads the older ones.
--   roc_pct           return on capital: operating profit over equity plus net debt (debt
--                     less cash and short-term investments), the median of the last five
--                     fiscal years whose capital is positive (roc_years of them)
--   roe_pct           return on equity, the same median over years with positive equity
--                     (roe_years): a bank's measure, since its debt is its raw material
--   cash_conversion   operating cash flow over net income across the last three fiscal years
--                     (cash_years); NULL unless each of them made a profit, as the ratio means
--                     nothing over a loss
--   cash_lags_profit  operating cash flow below net income in each of those years, the warning
--                     of profits not backed by cash; NULL unless each made a profit
--   fcf_after_sbc_margin_pct  free cash flow less share-based pay over revenue across the same
--                     years; NULL unless each of them filed its share-based pay, since most
--                     IFRS filers tag none and counting it as 0 would flatter them
WITH yearly AS (
    SELECT
        *,
        CASE WHEN capital > 0 THEN op_income / capital * 100 END AS roc,
        CASE WHEN equity > 0 THEN net_income / equity * 100 END AS roe,
        -- cash against profit means nothing over a loss
        coalesce(net_income > 0 AND cfo IS NOT NULL, FALSE) AS profit_with_cash_flow,
        coalesce(fcf IS NOT NULL AND share_based_pay IS NOT NULL AND revenue > 0, FALSE)
            AS fcf_after_sbc_filed
    FROM (
        SELECT
            *,
            equity + net_debt AS capital,
            row_number() OVER (PARTITION BY slug ORDER BY period_end DESC) = 1 AS latest
        FROM marts.fin_annual
    ) AS f
),

measured AS (
    SELECT
        slug, fiscal_year, period_end, latest,
        median(roc) OVER returns AS roc_pct,
        count(roc) OVER returns AS roc_years,
        median(roe) OVER returns AS roe_pct,
        count(roe) OVER returns AS roe_years,
        count(*) OVER cash AS cash_years,
        bool_and(profit_with_cash_flow) OVER cash AS profit_each_year,
        sum(cfo) OVER cash / sum(net_income) OVER cash AS cfo_over_net_income,
        bool_and(cfo < net_income) OVER cash AS cfo_below_net_income,
        bool_and(fcf_after_sbc_filed) OVER cash AS fcf_after_sbc_each_year,
        (sum(fcf) OVER cash - sum(share_based_pay) OVER cash) / sum(revenue) OVER cash * 100
            AS fcf_after_sbc_pct
    FROM yearly
    WINDOW
        -- the year and the four before it
        returns AS (
            PARTITION BY slug ORDER BY period_end ROWS BETWEEN 4 PRECEDING AND CURRENT ROW
        ),
        -- the year and the two before it
        cash AS (PARTITION BY slug ORDER BY period_end ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)
)

SELECT
    slug, fiscal_year, period_end, roc_pct, roc_years, roe_pct, roe_years, cash_years,
    CASE WHEN profit_each_year THEN cfo_over_net_income END AS cash_conversion,
    CASE WHEN profit_each_year THEN cfo_below_net_income END AS cash_lags_profit,
    CASE WHEN fcf_after_sbc_each_year THEN fcf_after_sbc_pct END AS fcf_after_sbc_margin_pct,
    latest
FROM measured
