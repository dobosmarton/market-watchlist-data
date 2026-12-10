MODEL (
    name marts.valuation_history,
    kind VIEW
);

-- Each company's valuation multiples month by month, and today's (latest = true), all worked
-- out the same way so today can be compared with the company's own past:
-- the month's last close, the share count and balance sheet of the latest annual report that
-- was out by then (report_lag_days after the fiscal year end; the weighted basic count, or the
-- diluted one where no basic count is filed, as for marts.fin_ttm's market_cap_shares), money
-- in the reporting currency at that day's ECB rate. One row per company, date and metric:
--   ev_ebitda        enterprise value / EBITDA of that fiscal year
--   ev_ebitda_cycle  enterprise value / average EBITDA of up to five fiscal years (at least
--                    three), so a cyclical company's peak year does not make it look cheap
--   pe               market cap / net income
--   ev_sales         enterprise value / revenue
-- A multiple on a loss or on negative EBITDA is not meaningful and has no row.
WITH limits AS (
    SELECT
        90 AS report_lag_days,     -- an annual report is taken as known this long after year end
        3 AS cycle_min_years,      -- fiscal years the cycle-adjusted multiple needs (of up to 5)
        1.3 AS share_split_ratio   -- as in share_basis: smaller ratios are distributions
),

annual AS (
    SELECT
        f.slug, f.period_end, f.ccy, f.revenue, f.net_income, f.ebitda,
        coalesce(f.shares_basic, f.shares_diluted) * b.basis_factor AS shares,
        CASE
            WHEN f.cash IS NOT NULL
                THEN coalesce(f.debt, 0) - f.cash - coalesce(f.short_term_investments, 0)
        END AS net_debt,
        -- the average of this fiscal year and up to four before it
        avg(f.ebitda) OVER cycle AS ebitda_cycle,
        count(f.ebitda) OVER cycle AS cycle_years,
        f.period_end + l.report_lag_days AS known_from,
        lead(f.period_end + l.report_lag_days) OVER (PARTITION BY f.slug ORDER BY f.period_end)
            AS known_until
    FROM marts.fin_annual AS f
    JOIN marts.share_basis AS b USING (slug, period_end)
    CROSS JOIN limits AS l
    WINDOW cycle AS (
        PARTITION BY f.slug ORDER BY f.period_end ROWS BETWEEN 4 PRECEDING AND CURRENT ROW
    )
),

closes AS (
    SELECT slug, date, close, FALSE AS latest FROM main.raw_prices_monthly
    UNION ALL
    SELECT slug, price_date, price, TRUE FROM marts.price_stats
),
-- the source lowers older closes for a distribution (a spin-off, a stock dividend) although
-- the share count stayed the same; multiplying its ratio back gives the price paid then
prices AS (
    SELECT
        p.slug, p.date, p.latest,
        p.close * coalesce((
            SELECT product(s.ratio) FROM main.raw_splits AS s
            WHERE s.slug = p.slug AND s.date > p.date
                AND s.ratio < l.share_split_ratio AND s.ratio > 1 / l.share_split_ratio
        ), 1.0) AS price
    FROM closes AS p
    CROSS JOIN limits AS l
),

valued AS (
    SELECT
        p.slug, p.date, p.latest, a.period_end, a.revenue, a.net_income, a.ebitda, a.net_debt,
        a.ebitda_cycle, a.cycle_years,
        a.shares * p.price * CASE
            WHEN c.quote_ccy = a.ccy THEN 1.0
            -- quote currency to reporting currency, through EUR, at the rates of that day
            ELSE
                CASE WHEN a.ccy = 'EUR' THEN 1.0 ELSE (
                    SELECT arg_max(fx.rate, fx.date) FROM main.raw_fx AS fx
                    WHERE fx.base = 'EUR' AND fx.quote = a.ccy AND fx.date <= p.date
                ) END
                / CASE WHEN c.quote_ccy = 'EUR' THEN 1.0 ELSE (
                    SELECT arg_max(fx.rate, fx.date) FROM main.raw_fx AS fx
                    WHERE fx.base = 'EUR' AND fx.quote = c.quote_ccy AND fx.date <= p.date
                ) END
        END AS market_cap
    FROM prices AS p
    JOIN main.companies AS c USING (slug)
    JOIN annual AS a
        ON a.slug = p.slug AND a.known_from <= p.date
        AND (a.known_until IS NULL OR p.date < a.known_until)
),

multiples AS (
    SELECT
        v.slug, v.date, v.latest, v.period_end,
        CASE WHEN v.ebitda > 0 THEN (v.market_cap + v.net_debt) / v.ebitda END AS ev_ebitda,
        CASE WHEN v.ebitda_cycle > 0 AND v.cycle_years >= l.cycle_min_years
            THEN (v.market_cap + v.net_debt) / v.ebitda_cycle END AS ev_ebitda_cycle,
        CASE WHEN v.net_income > 0 THEN v.market_cap / v.net_income END AS pe,
        CASE WHEN v.revenue > 0 THEN (v.market_cap + v.net_debt) / v.revenue END AS ev_sales
    FROM valued AS v
    CROSS JOIN limits AS l
),

long AS (
    SELECT slug, date, latest, period_end, 'ev_ebitda' AS metric, ev_ebitda AS value FROM multiples
    UNION ALL
    SELECT slug, date, latest, period_end, 'ev_ebitda_cycle', ev_ebitda_cycle FROM multiples
    UNION ALL
    SELECT slug, date, latest, period_end, 'pe', pe FROM multiples
    UNION ALL
    SELECT slug, date, latest, period_end, 'ev_sales', ev_sales FROM multiples
)

SELECT slug, date, metric, value, latest, period_end AS fin_period_end
FROM long
WHERE value IS NOT NULL
