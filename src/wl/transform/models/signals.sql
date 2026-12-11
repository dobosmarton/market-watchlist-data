MODEL (
    name marts.signals,
    kind VIEW
);

-- What deserves attention, one row per signal, for the agent to start from.
-- standing = true: a condition that holds as of the latest data, dated by that data;
-- standing = false: an event on that date. The thresholds are in `limits`, and those for
-- revenue and margins in `bucket_limits`, by the kind of company (marts.profile's strategy).
-- Sources: prices, financials, SEC filings and Form 4s, BaFin directors' dealings, the
-- announcements of Oslo Børs (NewsWeb) and Nasdaq Nordic, the results calendar, our own
-- research notes (research/<slug>.yaml), our own trades (trades.yaml) and the decision score.
-- held marks every row of a company we hold shares of; the position rows say what a holding
-- has to decide on, a small bet bought past its size limits among them (marts.size_limits),
-- and the score rows say which companies to consider buying or selling.
-- Calendar rows and checks can lie ahead of today; the `signals` tool shows the next weeks.
WITH limits AS (
    SELECT
        10 AS cross_bars_limit,         -- crosses within the last 10 trading days
        5 AS extreme_bars_limit,        -- new 52-week highs or lows within the last 5
        -20.0 AS drawdown_limit,        -- % at least this far below the 52-week high
        15.0 AS move_1m_limit,          -- % a month's return at least this large either way
        2.0 AS volume_limit,            -- the last 5 sessions' volume against the 50 before
        100.0 AS margin_range_limit,    -- % margins beyond this (tiny revenue) are not compared
        10.0 AS share_count_limit,      -- % the share count grew in the latest fiscal year
        25.0 AS burn_change_limit,      -- % cash burn against a year before, either way
        4.0 AS leverage_limit,          -- net debt over EBITDA
        3 AS cash_lag_years,            -- fiscal years in a row of cash flow below net income
        250000.0 AS insider_sale_limit, -- EUR one person sold in the open market in a month
        90 AS cluster_days,             -- open-market buys each within this many days of the
        2 AS cluster_insiders,          -- one before, by at least this many people
        -15.0 AS holding_down_limit,    -- % a holding at least this far below its cost
        30.0 AS holding_up_limit        -- % a holding at least this far above its cost
),
-- Revenue and margin thresholds by the kind of company: an established company's 15% growth
-- would be a slowdown for an emerging one, whose margins also swing more on a smaller base;
-- a pre-revenue company's revenue and margins say nothing yet. Against the year before, the
-- fiscal year's or the latest twelve months':
--   revenue_falling_limit, revenue_growing_limit  % revenue change
--   margin_change_limit   points of operating margin change, either way
--   acceleration_limit    % the latest quarter's growth on the same quarter a year before is
--                         above or below the twelve months', as growth factors: 1 + 22% on
--                         1 + 10% is 11% faster, as is 1 + 344% on 1 + 300%
bucket_limits AS (
    SELECT * FROM (VALUES
        ('established', -5.0, 15.0, 2.0, 10.0),
        ('emerging', 0.0, 50.0, 10.0, 20.0),
        ('pre_revenue', NULL, NULL, NULL, NULL)
    ) AS t(
        strategy, revenue_falling_limit, revenue_growing_limit, margin_change_limit,
        acceleration_limit
    )
),
p AS (SELECT * FROM marts.price_signals CROSS JOIN limits),
f AS (
    SELECT
        s.*,
        l.*,
        b.* EXCLUDE (strategy),
        r.bank,
        coalesce(r.burns_cash, FALSE) AS burns_cash,
        -- the latest twelve months against the twelve months a year before, where the
        -- company's own interim figures give both; else against the latest fiscal year
        coalesce(s.yoy_basis = 'ttm' AND s.yoy_revenue_growth_pct IS NOT NULL, FALSE)
            AS revenue_year_on_year,
        coalesce(s.yoy_basis = 'ttm' AND s.yoy_op_margin_change_pp IS NOT NULL, FALSE)
            AS margin_year_on_year,
        ((1 + s.quarter_revenue_growth_pct / 100) / (1 + s.yoy_revenue_growth_pct / 100) - 1)
            * 100 AS revenue_acceleration_pct
    FROM marts.fundamental_signals AS s
    CROSS JOIN limits AS l
    JOIN marts.profile AS r USING (slug)
    JOIN bucket_limits AS b ON b.strategy = r.strategy
),
d AS (SELECT * FROM marts.dilution CROSS JOIN limits),
-- open-market buys, one row per person and filing
buys AS (
    SELECT
        slug, person, role, id, max(trade_date) AS date, sum(shares) AS shares,
        sum(value) / sum(shares) AS avg_price, any_value(ccy) AS ccy,
        sum(value_eur) AS value_eur, any_value(url) AS url, any_value(source) AS source
    FROM marts.insider_trades
    WHERE code = 'P' AND NOT derivative
    GROUP BY slug, person, role, id
),
-- open-market sales, one row per person and calendar month
sales AS (
    SELECT
        slug, person, role, date_trunc('month', trade_date) AS month, max(trade_date) AS date,
        sum(shares) AS shares, sum(value_eur) AS value_eur, bool_and(planned) AS planned,
        arg_max(url, trade_date) AS url, any_value(source) AS source
    FROM marts.insider_trades
    WHERE code = 'S' AND NOT derivative
    GROUP BY slug, person, role, month
),
insiders AS (
    SELECT
        'buy' AS side, slug, person, role, date, shares, value_eur, url, source,
        coalesce(printf(' at %.2f %s', avg_price, ccy), '') AS detail
    FROM buys
    UNION ALL
    SELECT
        'sale', slug, person, role, date, shares, value_eur, url, source,
        printf(
            ' in %s%s', strftime(month, '%B %Y'),
            CASE WHEN planned THEN ', under a 10b5-1 plan' ELSE '' END
        )
    FROM sales CROSS JOIN limits
    WHERE value_eur >= insider_sale_limit
),
-- runs of open-market buys, each within cluster_days of the one before: in the studies,
-- several insiders buying at once said more than one alone
buy_runs AS (
    SELECT
        *,
        sum(CASE WHEN gap_days > cluster_days THEN 1 ELSE 0 END) OVER (
            PARTITION BY slug ORDER BY date, person ROWS UNBOUNDED PRECEDING
        ) AS run
    FROM (
        SELECT
            *,
            date_diff('day', lag(date) OVER (PARTITION BY slug ORDER BY date, person), date)
                AS gap_days
        FROM buys
    ) AS b
    CROSS JOIN limits
),
clusters AS (
    SELECT
        slug, run, min(date) AS first_date, max(date) AS date,
        count(DISTINCT person) AS insiders, sum(value_eur) AS value_eur,
        arg_max(url, date) AS url, any_value(source) AS source
    FROM buy_runs
    GROUP BY slug, run
),
-- Filings and announcements by what they say. Exchange categories are used loosely (results
-- filed as "additional regulated information", contracts as press releases), so general news
-- is an `announcement` unless its title is only an invitation, presentation or calendar.
-- Buy-back reports, ex-dates, share counts and a foreign issuer's 6-K stay in raw_filings.
-- An SEC offering is a registration (S-1, F-1), a shelf (S-3, F-3) or a prospectus (424B).
filed AS (
    SELECT
        *,
        CASE
            WHEN source = 'sec' AND form LIKE '8-K%' THEN 'current_report'
            WHEN source = 'sec' AND (form LIKE '%13D%' OR form LIKE '%13G%') THEN 'major_holder'
            WHEN source = 'sec' AND regexp_matches(form, '^([SF]-[13]|424B)') THEN 'offering'
            WHEN source = 'sec' AND regexp_matches(form, '^(10-K|10-Q|20-F|40-F)')
                THEN 'new_report'
            WHEN source = 'sec' THEN NULL
            WHEN lower(form) LIKE '%managers%transaction%' THEN 'insider_notice'
            WHEN lower(form) LIKE '%inside information%' THEN 'inside_information'
            WHEN lower(form) LIKE '%major sharehold%' THEN 'major_holder'
            WHEN regexp_matches(lower(form), '(financial|interim|annual|audit) report')
                THEN 'new_report'
            WHEN regexp_matches(
                    lower(form),
                    'additional regulated information|press release|investor news'
                    || '|company announcement|board/management'
                )
                AND NOT regexp_matches(
                    lower(title), 'invitation|presentation|webcast|conference call|calendar'
                )
                THEN 'announcement'
        END AS kind
    FROM main.raw_filings
),
-- the latest results day up to the latest close: "today" as far as the data goes
reported AS (
    SELECT cal.slug, max(cal.date) AS date
    FROM marts.calendar AS cal
    WHERE cal.kind = 'results'
        AND cal.date <= (SELECT max(px.date) FROM main.raw_prices AS px)
    GROUP BY cal.slug
),
-- a company that reported after our last review: the notes need another round
review_due AS (
    SELECT
        r.slug, rep.date, r.last_review, r.open_checks,
        (SELECT any_value(cal.url) FROM marts.calendar AS cal
         WHERE cal.slug = r.slug AND cal.kind = 'results' AND cal.date = rep.date) AS url
    FROM marts.research AS r
    JOIN reported AS rep USING (slug)
    WHERE r.last_review IS NULL OR r.last_review < rep.date
),
-- the shares we held of a company on a given day: the last trade up to that day
held_on AS (
    SELECT r.slug, r.date,
        (SELECT arg_max(t.shares_after, t.seq) FROM marts.trades AS t
         WHERE t.slug = r.slug AND t.date <= r.date) AS shares
    FROM (
        SELECT slug, date FROM main.raw_reviews
        UNION
        SELECT slug, judged FROM main.raw_checks WHERE judged IS NOT NULL
    ) AS r
),
-- the small bet traded last: the one that took the small bets past their cap
newest_small_bet AS (
    SELECT slug, last_trade
    FROM marts.positions
    WHERE bet = 'small bet'
    ORDER BY last_trade DESC, slug
    LIMIT 1
),
found AS (
    SELECT
        slug, sma200_cross_date AS date, 'price' AS category,
        CASE WHEN above_sma200 THEN 'crossed_above_sma200' ELSE 'crossed_below_sma200' END
            AS kind,
        printf(
            'Closed %s its 200-day average (now %+.1f%% from it)',
            CASE WHEN above_sma200 THEN 'above' ELSE 'below' END, vs_sma200_pct
        ) AS title,
        vs_sma200_pct AS value, FALSE AS standing, 'prices' AS source, NULL AS url
    FROM p WHERE sma200_cross_bars_ago < cross_bars_limit

    UNION ALL
    SELECT
        slug, ma_cross_date, 'price', ma_cross || '_cross',
        printf(
            '50-day average crossed %s the 200-day (%s cross)',
            CASE WHEN ma_cross = 'golden' THEN 'above' ELSE 'below' END, ma_cross
        ),
        (sma50 / sma200 - 1) * 100, FALSE, 'prices', NULL
    FROM p WHERE ma_cross_bars_ago < cross_bars_limit

    UNION ALL
    SELECT
        slug, new_high_date, 'price', 'new_52w_high',
        printf('New 52-week high: %.2f %s', wk52_high, ccy), wk52_high, FALSE, 'prices', NULL
    FROM p WHERE new_high_bars_ago < extreme_bars_limit

    UNION ALL
    SELECT
        slug, new_low_date, 'price', 'new_52w_low',
        printf('New 52-week low: %.2f %s', wk52_low, ccy), wk52_low, FALSE, 'prices', NULL
    FROM p WHERE new_low_bars_ago < extreme_bars_limit

    UNION ALL
    SELECT
        slug, price_date, 'price', 'drawdown',
        printf('%.1f%% below its 52-week high of %.2f %s', -drawdown_pct, wk52_high, ccy),
        drawdown_pct, TRUE, 'prices', NULL
    FROM p WHERE drawdown_pct <= drawdown_limit

    UNION ALL
    SELECT
        slug, price_date, 'price', 'big_move_1m',
        printf('%+.1f%% over the last month (rank %d of the watchlist)', return_1m_pct, rank_1m),
        return_1m_pct, TRUE, 'prices', NULL
    FROM p WHERE abs(return_1m_pct) >= move_1m_limit

    UNION ALL
    SELECT
        slug, price_date, 'price', 'volume_spike',
        printf('Volume %.1fx its usual level over the last 5 sessions', volume_ratio),
        volume_ratio, TRUE, 'prices', NULL
    FROM p WHERE volume_ratio >= volume_limit

    UNION ALL
    SELECT
        slug, period_end, 'fundamental',
        CASE
            WHEN revenue_growth_pct <= revenue_falling_limit THEN 'revenue_falling'
            ELSE 'revenue_growing'
        END,
        printf('Revenue %+.1f%% in fiscal %d', revenue_growth_pct, fiscal_year),
        revenue_growth_pct, TRUE, 'financials', NULL
    FROM f
    WHERE revenue_growth_pct <= revenue_falling_limit
        OR revenue_growth_pct >= revenue_growing_limit

    UNION ALL
    SELECT
        slug, period_end, 'fundamental',
        CASE WHEN op_margin_change_pp < 0 THEN 'margin_down' ELSE 'margin_up' END,
        printf(
            'Operating margin %+.1f points in fiscal %d, to %.1f%%',
            op_margin_change_pp, fiscal_year, op_margin_pct
        ),
        op_margin_change_pp, TRUE, 'financials', NULL
    FROM f
    WHERE abs(op_margin_change_pp) >= margin_change_limit
        AND abs(op_margin_pct) <= margin_range_limit
        AND abs(op_margin_pct - op_margin_change_pp) <= margin_range_limit

    -- the same two over the latest twelve months, which move after every quarter's results,
    -- the fiscal year's once a year: against the twelve months a year before, else against
    -- the latest fiscal year
    UNION ALL
    SELECT
        slug, yoy_end, 'fundamental',
        CASE
            WHEN yoy_revenue_growth_pct <= revenue_falling_limit THEN 'revenue_falling'
            ELSE 'revenue_growing'
        END,
        printf(
            'Revenue over the twelve months to %s %+.1f%% on the twelve months before',
            strftime(yoy_end, '%-d %b %Y'), yoy_revenue_growth_pct
        ),
        yoy_revenue_growth_pct, TRUE, 'financials', NULL
    FROM f
    WHERE revenue_year_on_year
        AND (yoy_revenue_growth_pct <= revenue_falling_limit
            OR yoy_revenue_growth_pct >= revenue_growing_limit)

    UNION ALL
    SELECT
        slug, ttm_end, 'fundamental',
        CASE
            WHEN ttm_revenue_change_pct <= revenue_falling_limit THEN 'revenue_falling'
            ELSE 'revenue_growing'
        END,
        printf(
            'Revenue over the twelve months to %s %+.1f%% against fiscal %d',
            strftime(ttm_end, '%-d %b %Y'), ttm_revenue_change_pct, fiscal_year
        ),
        ttm_revenue_change_pct, TRUE,
        CASE WHEN ttm_source = 'filed' THEN 'financials' ELSE ttm_source END, NULL
    FROM f
    WHERE NOT revenue_year_on_year
        AND (ttm_revenue_change_pct <= revenue_falling_limit
            OR ttm_revenue_change_pct >= revenue_growing_limit)

    UNION ALL
    SELECT
        slug, yoy_end, 'fundamental',
        CASE WHEN yoy_op_margin_change_pp < 0 THEN 'margin_down' ELSE 'margin_up' END,
        printf(
            'Operating margin over the twelve months to %s %+.1f points on the twelve months '
            || 'before, to %.1f%%',
            strftime(yoy_end, '%-d %b %Y'), yoy_op_margin_change_pp, yoy_op_margin_pct
        ),
        yoy_op_margin_change_pp, TRUE, 'financials', NULL
    FROM f
    WHERE margin_year_on_year
        AND abs(yoy_op_margin_change_pp) >= margin_change_limit
        AND abs(yoy_op_margin_pct) <= margin_range_limit
        AND abs(yoy_op_margin_pct - yoy_op_margin_change_pp) <= margin_range_limit

    UNION ALL
    SELECT
        slug, ttm_end, 'fundamental',
        CASE WHEN ttm_op_margin_change_pp < 0 THEN 'margin_down' ELSE 'margin_up' END,
        printf(
            'Operating margin over the twelve months to %s %+.1f points against fiscal %d, '
            || 'to %.1f%%',
            strftime(ttm_end, '%-d %b %Y'), ttm_op_margin_change_pp, fiscal_year,
            ttm_op_margin_pct
        ),
        ttm_op_margin_change_pp, TRUE,
        CASE WHEN ttm_source = 'filed' THEN 'financials' ELSE ttm_source END, NULL
    FROM f
    WHERE NOT margin_year_on_year
        AND abs(ttm_op_margin_change_pp) >= margin_change_limit
        AND abs(ttm_op_margin_pct) <= margin_range_limit
        AND abs(ttm_op_margin_pct - ttm_op_margin_change_pp) <= margin_range_limit

    -- the latest quarter's growth on the same quarter a year before, well above or below the
    -- twelve months': growth turning, which the twelve months show only later
    UNION ALL
    SELECT
        slug, quarter_end, 'fundamental',
        CASE WHEN revenue_acceleration_pct > 0 THEN 'revenue_accelerating' ELSE 'revenue_slowing' END,
        printf(
            'Revenue in the quarter to %s %+.1f%% on the same quarter a year before, against '
            || '%+.1f%% over the twelve months',
            strftime(quarter_end, '%-d %b %Y'), quarter_revenue_growth_pct,
            yoy_revenue_growth_pct
        ),
        revenue_acceleration_pct, TRUE, 'financials', NULL
    FROM f
    WHERE revenue_year_on_year AND abs(revenue_acceleration_pct) >= acceleration_limit

    -- the breakouts of a company that has yet to earn its keep: the latest twelve months (or
    -- fiscal year) in profit, or with cash coming in, after the twelve months before were not
    UNION ALL
    SELECT
        slug, yoy_op_income_end, 'fundamental', 'turned_profitable',
        printf(
            'Operating profit of %.1fm %s over the twelve months to %s, after a loss of %.1fm '
            || 'the twelve months before',
            yoy_op_income / 1e6, ccy, strftime(yoy_op_income_end, '%-d %b %Y'),
            -yoy_prior_op_income / 1e6
        ),
        yoy_op_income, TRUE, 'financials', NULL
    FROM f
    WHERE yoy_op_income > 0 AND yoy_prior_op_income < 0

    UNION ALL
    SELECT
        slug, yoy_cfo_end, 'fundamental', 'cash_flow_positive',
        printf(
            'Operating cash flow of %.1fm %s over the twelve months to %s, after an outflow of '
            || '%.1fm the twelve months before',
            yoy_cfo / 1e6, ccy, strftime(yoy_cfo_end, '%-d %b %Y'), -yoy_prior_cfo / 1e6
        ),
        yoy_cfo, TRUE, 'financials', NULL
    FROM f
    WHERE yoy_cfo > 0 AND yoy_prior_cfo < 0 AND NOT bank

    UNION ALL
    SELECT
        slug, yoy_cfo_end, 'fundamental',
        CASE WHEN yoy_burn_change_pct < 0 THEN 'burn_falling' ELSE 'burn_rising' END,
        printf(
            'Cash burn over the twelve months to %s %+.0f%% on the twelve months before, to '
            || '%.1fm %s',
            strftime(yoy_cfo_end, '%-d %b %Y'), yoy_burn_change_pct, yoy_burn / 1e6, ccy
        ),
        yoy_burn_change_pct, TRUE, 'financials', NULL
    FROM f
    WHERE burns_cash AND NOT bank AND abs(yoy_burn_change_pct) >= burn_change_limit

    -- a bank's debt is its raw material and its cash flows are its trade
    UNION ALL
    SELECT
        v.slug, v.fin_period_end, 'fundamental', 'leverage_high',
        printf('Net debt %.1f times EBITDA', v.net_debt_ebitda),
        v.net_debt_ebitda, TRUE, 'financials', NULL
    FROM marts.valuation AS v
    JOIN marts.profile AS r USING (slug)
    CROSS JOIN limits AS l
    WHERE v.net_debt_ebitda > l.leverage_limit AND NOT r.bank

    UNION ALL
    SELECT
        q.slug, q.period_end, 'fundamental', 'cash_conversion_low',
        printf(
            'Operating cash flow below net income in each of the last %d fiscal years '
            || '(%.0f%% of it in all)',
            q.cash_years, q.cash_conversion * 100
        ),
        q.cash_conversion, TRUE, 'financials', NULL
    FROM marts.quality AS q
    JOIN marts.profile AS r USING (slug)
    CROSS JOIN limits AS l
    WHERE q.cash_lags_profit AND q.cash_years >= l.cash_lag_years AND NOT r.bank

    UNION ALL
    SELECT
        slug, period_end, 'fundamental', 'dilution',
        printf('Share count %+.1f%% in fiscal %d', growth_1y_pct, fiscal_year),
        growth_1y_pct, TRUE, 'financials', NULL
    FROM d WHERE growth_1y_pct >= share_count_limit

    UNION ALL
    SELECT
        slug, date, 'insider', 'insider_' || side,
        printf(
            '%s%s %s %s shares%s%s', person,
            CASE WHEN role <> '' THEN ' (' || role || ')' ELSE '' END,
            CASE WHEN side = 'buy' THEN 'bought' ELSE 'sold' END,
            format('{:,}', round(shares)::BIGINT),
            CASE
                WHEN value_eur >= 1e6 THEN printf(' (about EUR %.1fm)', value_eur / 1e6)
                WHEN value_eur IS NOT NULL THEN printf(' (about EUR %.0fk)', value_eur / 1e3)
                ELSE ''
            END,
            detail
        ),
        value_eur, FALSE, source, url
    FROM insiders

    UNION ALL
    SELECT
        slug, date, 'insider', 'insider_cluster',
        printf(
            '%d insiders bought shares in the open market %s', insiders,
            CASE
                WHEN first_date = date THEN 'on ' || strftime(date, '%-d %b %Y')
                ELSE printf(
                    'between %s and %s',
                    strftime(first_date, '%-d %b %Y'), strftime(date, '%-d %b %Y')
                )
            END
        ),
        value_eur, FALSE, source, url
    FROM clusters CROSS JOIN limits
    WHERE insiders >= cluster_insiders

    UNION ALL
    SELECT
        slug, date,
        CASE WHEN kind = 'insider_notice' THEN 'insider' ELSE 'filing' END,
        kind,
        CASE WHEN kind = 'insider_notice' THEN 'Insider notice: ' || title ELSE title END,
        NULL, FALSE, source, url
    FROM filed
    WHERE kind IS NOT NULL

    UNION ALL
    SELECT slug, date, 'calendar', kind, title, NULL, FALSE, source, url
    FROM marts.calendar

    UNION ALL
    SELECT
        slug, date, 'research', 'view_' || change, note, NULL, FALSE, 'research', source_url
    FROM main.raw_reviews
    WHERE change IN ('strengthened', 'weakened', 'mixed')

    UNION ALL
    SELECT slug, due, 'research', 'check_due', 'Check due: ' || question, NULL, FALSE,
        'research', NULL
    FROM main.raw_checks
    WHERE status = 'open' AND due IS NOT NULL

    UNION ALL
    SELECT
        slug, date, 'research', 'review_due',
        printf(
            'Reported on %s, after the last review (%s); %d open checks to judge',
            strftime(date, '%d %b %Y'),
            coalesce(strftime(last_review, '%d %b %Y'), 'none'),
            open_checks
        ),
        open_checks, TRUE, 'research', url
    FROM review_due

    UNION ALL
    SELECT
        r.slug, r.date, 'position', 'holding_' || r.change,
        'Held while the thesis ' || r.change || ': ' || r.note, h.shares, FALSE, 'research',
        r.source_url
    FROM main.raw_reviews AS r
    JOIN held_on AS h USING (slug, date)
    WHERE r.change IN ('strengthened', 'weakened', 'mixed') AND h.shares > 0

    UNION ALL
    SELECT
        k.slug, k.judged, 'position', 'holding_check_' || k.status,
        'Held while a check ' || CASE k.status WHEN 'partly' THEN 'partly passed' ELSE 'failed' END
            || ': ' || k.question || coalesce(' Result: ' || k.result, ''),
        h.shares, FALSE, 'research', NULL
    FROM main.raw_checks AS k
    JOIN held_on AS h ON h.slug = k.slug AND h.date = k.judged
    WHERE k.status IN ('failed', 'partly') AND h.shares > 0

    UNION ALL
    SELECT
        o.slug, o.price_date, 'position',
        CASE WHEN o.gain_pct < 0 THEN 'holding_down' ELSE 'holding_up' END,
        printf('Holding %s%.1f%% against its cost of %.2f %s a share (%s%.1f%% in EUR)',
            CASE WHEN o.gain_pct > 0 THEN '+' ELSE '' END, o.gain_pct, o.avg_cost, o.ccy,
            CASE WHEN o.gain_eur_pct > 0 THEN '+' ELSE '' END, o.gain_eur_pct),
        o.gain_pct, TRUE, 'trades', NULL
    FROM marts.positions AS o
    CROSS JOIN limits AS l
    WHERE o.gain_pct <= l.holding_down_limit OR o.gain_pct >= l.holding_up_limit

    UNION ALL
    SELECT
        o.slug, o.last_trade, 'position', 'small_bet_over_limit',
        printf(
            'A small bet costing %.1f%% of the capital, above the %.0f%% limit for one',
            o.capital_pct, z.small_bet_limit_pct
        ),
        o.capital_pct, TRUE, 'trades', NULL
    FROM marts.positions AS o
    CROSS JOIN marts.size_limits AS z
    WHERE o.bet = 'small bet' AND o.capital_pct > z.small_bet_limit_pct

    UNION ALL
    SELECT
        n.slug, n.last_trade, 'position', 'small_bets_over_cap',
        printf(
            'Small bets together costing %.1f%% of the capital (%d of them), above the %.0f%% cap',
            z.small_bets_pct, z.small_bets, z.small_bets_limit_pct
        ),
        z.small_bets_pct, TRUE, 'trades', NULL
    FROM newest_small_bet AS n
    CROSS JOIN marts.size_limits AS z
    WHERE z.small_bets_pct > z.small_bets_limit_pct

    UNION ALL
    -- the decision score's verdict, for the companies it says to act on, and the ones that
    -- would score buy once our research forms a view
    SELECT
        slug, as_of, 'score', CASE WHEN action = 'research first' THEN 'research' ELSE verdict END,
        printf('Score %d of 100: %s. %s', round(score)::INTEGER, action, reasons),
        score, TRUE, 'score', NULL
    FROM marts.scores
    WHERE verdict IN ('buy', 'sell') OR action = 'research first'
)
SELECT
    s.slug,
    c.name,
    s.date,
    s.category,
    s.kind,
    s.title,
    s.value::DOUBLE AS value,
    s.standing,
    s.url,
    s.source,
    s.slug IN (SELECT slug FROM marts.positions) AS held
FROM found AS s
JOIN main.companies AS c USING (slug)
