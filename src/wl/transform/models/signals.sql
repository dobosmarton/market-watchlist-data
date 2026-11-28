MODEL (
    name marts.signals,
    kind VIEW
);

-- What deserves attention, one row per signal, for the agent to start from.
-- standing = true: a condition that holds as of the latest data, dated by that data;
-- standing = false: an event on that date. The thresholds are in `limits`.
-- Sources: prices, financials, SEC filings and Form 4s, BaFin directors' dealings, the
-- announcements of Oslo Børs (NewsWeb) and Nasdaq Nordic, the results calendar, our own
-- research notes (research/<slug>.yaml) and our own trades (trades.yaml).
-- held marks every row of a company we hold shares of; the position rows say what a holding
-- has to decide on, and buy_candidate points at companies we do not hold.
-- Calendar rows and checks can lie ahead of today; the `signals` tool shows the next weeks.
WITH limits AS (
    SELECT
        10 AS cross_bars_limit,         -- crosses within the last 10 trading days
        5 AS extreme_bars_limit,        -- new 52-week highs or lows within the last 5
        -20.0 AS drawdown_limit,        -- % at least this far below the 52-week high
        15.0 AS move_1m_limit,          -- % a month's return at least this large either way
        2.0 AS volume_limit,            -- the last 5 sessions' volume against the 50 before
        -5.0 AS revenue_falling_limit,  -- % latest fiscal year against the one before
        15.0 AS revenue_growing_limit,  -- %
        2.0 AS margin_change_limit,     -- points of operating margin change, either way
        100.0 AS margin_range_limit,    -- % margins beyond this (tiny revenue) are not compared
        250000.0 AS insider_sale_limit, -- EUR one person sold in the open market in a month
        -15.0 AS holding_down_limit,    -- % a holding at least this far below its cost
        30.0 AS holding_up_limit,       -- % a holding at least this far above its cost
        40.0 AS candidate_range_limit   -- % of the 52-week range: at or below counts as low
),
p AS (SELECT * FROM marts.price_signals CROSS JOIN limits),
f AS (SELECT * FROM marts.fundamental_signals CROSS JOIN limits),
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
-- Filings and announcements by what they say. Exchange categories are used loosely (results
-- filed as "additional regulated information", contracts as press releases), so general news
-- is an `announcement` unless its title is only an invitation, presentation or calendar.
-- Buy-back reports, ex-dates, share counts and a foreign issuer's 6-K stay in raw_filings.
filed AS (
    SELECT
        *,
        CASE
            WHEN source = 'sec' AND form LIKE '6-K%' THEN NULL
            WHEN source = 'sec' AND form LIKE '8-K%' THEN 'current_report'
            WHEN source = 'sec' AND (form LIKE '%13D%' OR form LIKE '%13G%') THEN 'major_holder'
            WHEN source = 'sec' THEN 'new_report'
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
-- companies we do not hold whose thesis strengthened and that look cheap on a quick screen:
-- low in their 52-week range, or cheaper than the middle of the watchlist
medians AS (
    SELECT
        median(ev_ebitda) FILTER (WHERE ev_ebitda > 0) AS ev_ebitda_median,
        median(fcf_yield_pct) AS fcf_yield_median
    FROM marts.valuation
),
screened AS (
    SELECT
        v.slug, v.price_date AS date,
        -- a figure the company lacks is a reason that does not apply, not an unknown
        coalesce(v.wk52_pos <= l.candidate_range_limit, FALSE) AS low_in_range,
        coalesce(v.ev_ebitda > 0 AND v.ev_ebitda < m.ev_ebitda_median, FALSE) AS low_ev_ebitda,
        coalesce(v.fcf_yield_pct > m.fcf_yield_median, FALSE) AS high_fcf_yield,
        v.wk52_pos, v.ev_ebitda, v.fcf_yield_pct, m.ev_ebitda_median, m.fcf_yield_median
    FROM marts.valuation AS v
    JOIN marts.research AS r USING (slug)
    CROSS JOIN medians AS m
    CROSS JOIN limits AS l
    WHERE r.view = 'strengthened'
        AND v.slug NOT IN (SELECT slug FROM marts.positions)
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
        CASE WHEN revenue_growth_pct < 0 THEN 'revenue_falling' ELSE 'revenue_growing' END,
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
        slug, date, 'position', 'buy_candidate',
        -- the reasons that apply, joined by '; ' (each ends with one, and the last is trimmed)
        'Not held, thesis strengthened, and ' || rtrim(
            CASE WHEN low_in_range
                THEN printf('at %.0f%% of its 52-week range; ', wk52_pos) ELSE '' END
            || CASE WHEN low_ev_ebitda
                THEN printf('EV/EBITDA %.1f against a watchlist median of %.1f; ',
                    ev_ebitda, ev_ebitda_median) ELSE '' END
            || CASE WHEN high_fcf_yield
                THEN printf('FCF yield %.1f%% against a median of %.1f%%; ',
                    fcf_yield_pct, fcf_yield_median) ELSE '' END,
            '; '
        ) || '. A prompt to look closer; the valuation is still open.',
        low_in_range::INTEGER + low_ev_ebitda::INTEGER + high_fcf_yield::INTEGER,
        TRUE, 'research', NULL
    FROM screened
    WHERE low_in_range OR low_ev_ebitda OR high_fcf_yield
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
