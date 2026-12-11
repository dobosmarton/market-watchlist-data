MODEL (
    name marts.profile,
    kind VIEW
);

-- What kind of company each one is, screened from its own figures: one row per company.
-- screen: established with a profit in most of its last three fiscal years on file (operating
-- profit, else net income for a filer without the line, such as a bank; one year on file, as
-- for a spin-off, counts as most), or positive free cash flow in most of them: a company that
-- funds itself, though paying in shares keeps it at a loss (its quality parts weigh that);
-- else emerging with revenue of at least EUR 50m in its latest fiscal year (at the latest
-- rate); else pre_revenue. A company with no fiscal year has none.
-- settled: a profit in each of its last three fiscal years, so not on cash flow alone, not a
-- turnaround and not a record shorter than three years; the score asks more of a company
-- that is not settled before it says buy (marts.scores).
-- strategy is the watchlist entry's `strategy:` where the owner set one, else the screen; it
-- is the decision score's ruleset (marts.score_parts).
-- bet: how the strategy is held. An emerging or pre-revenue company is a small bet, of a fixed
-- small size (marts.size_limits) and added to only on proof (marts.scores); an established
-- company, or one without a fiscal year, a position.
-- bank: its industry is valued on P/E, as a bank's or an insurer's is: its debt is its raw
-- material and its cash flows are its trade, so the score and the signals leave both alone.
-- burns_cash and runway_years are marts.funding's.
WITH limits AS (
    SELECT 3 AS years, 50e6 AS emerging_revenue_eur
),
recent AS (
    SELECT slug, period_end, ccy, revenue, coalesce(op_income, net_income) AS profit, fcf
    FROM marts.fin_annual
    QUALIFY row_number() OVER (PARTITION BY slug ORDER BY period_end DESC)
        <= (SELECT years FROM limits)
),
record AS (
    SELECT
        slug,
        max(period_end) AS fiscal_year_end,
        count(*) AS years,
        count(*) FILTER (WHERE profit > 0) AS profitable_years,
        count(*) FILTER (WHERE fcf > 0) AS positive_fcf_years,
        arg_max(ccy, period_end) AS ccy,
        arg_max(revenue, period_end) AS revenue
    FROM recent
    GROUP BY slug
),
in_eur AS (
    SELECT r.*, r.revenue / x.eur_rate AS revenue_eur
    FROM record AS r
    LEFT JOIN marts.fx_latest AS x ON x.quote = r.ccy
),
screened AS (
    SELECT
        e.*,
        CASE
            WHEN e.profitable_years > e.years / 2 OR e.positive_fcf_years > e.years / 2
                THEN 'established'
            WHEN e.revenue_eur >= l.emerging_revenue_eur THEN 'emerging'
            ELSE 'pre_revenue'
        END AS screen,
        e.profitable_years = l.years AS settled
    FROM in_eur AS e
    CROSS JOIN limits AS l
),
chosen AS (
    SELECT c.slug, coalesce(c.strategy, s.screen) AS strategy
    FROM main.companies AS c
    LEFT JOIN screened AS s ON s.slug = c.slug
)
SELECT
    c.slug,
    k.strategy,
    CASE WHEN k.strategy IN ('emerging', 'pre_revenue') THEN 'small bet' ELSE 'position' END
        AS bet,
    s.screen,
    c.strategy IS NOT NULL AS set_in_watchlist,
    s.settled, s.fiscal_year_end, s.years, s.profitable_years, s.positive_fcf_years, s.ccy,
    s.revenue, s.revenue_eur,
    c.slug IN (
        SELECT m.slug
        FROM main.raw_industry_members AS m
        JOIN main.raw_industries AS i ON i.key = m.industry
        WHERE i.metric = 'pe'
    ) AS bank,
    f.burns_cash, f.runway_years
FROM main.companies AS c
JOIN chosen AS k ON k.slug = c.slug
LEFT JOIN screened AS s ON s.slug = c.slug
LEFT JOIN marts.funding AS f ON f.slug = c.slug
