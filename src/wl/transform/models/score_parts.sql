MODEL (
    name marts.score_parts,
    kind VIEW
);

-- The decision score's parts, one row per company and part, each scored from -2 (against
-- buying) to +2 (for buying) with the reason in words. Every comparison is with something
-- that belongs to the company: our own research, its own past and figures, its own industry.
--   thesis      our view (research notes) and the record of its checks
--   history     today's multiple against the company's own monthly history (at least
--               min_history_months); a cyclical industry uses the cycle-adjusted multiple
--   peers       the same multiple against its industry's peer median, or the aggregated
--               industry average at half strength when too few peers have figures, on a log
--               scale: half the median counts as far for as double the median against
--   quality     how good the business is (marts.quality), on fixed thresholds: return on
--               capital, cash conversion and free cash flow after share-based pay, averaged
--               (no part without the return); a bank on its return on equity alone
--   strength    how safe its balance sheet is (marts.strength): its debt (the worse of net
--               debt over EBITDA and interest cover) and its share count over three years,
--               averaged; a bank on its share count alone
--   funding     how many years its cash lasts at its own burn (marts.funding), for a
--               company that burns cash: under two years counts against, more counts for,
--               up to funding_cap (a long runway is no reason to buy)
--   dilution    how fast its share count grows (marts.dilution: the faster of the last year
--               and the yearly rate over three): dilution_neutral_pct a year scores 0, each
--               dilution_step_pct more a point against, up to dilution_cap for a flat count
--   long_term   the industry's structural trend over five to ten years
--   hype        the market's mood around the industry: peak hype counts against
-- Each company is scored on one ruleset (see ruleset_of), whose weights are in
-- marts.score_weights; a part its ruleset does not list has no row. Cheap needs quality:
-- while a company's quality part is negative, its history and peers parts count only
-- against it, never for. A part without its data has no row either, nor one whose figure is
-- not a finite number (a NaN would clamp to a full +2 or -2, since it sorts above every
-- number); marts.scores re-weights the rest. metric names the multiple behind the history
-- and peers parts; scale_version and ruleset are logged with each part.
WITH limits AS (
    SELECT
        2.0 AS score_cap,           -- a part scores from -score_cap to +score_cap
        36 AS min_history_months,   -- three years of month-ends
        25.0 AS history_step,       -- percentile points per score point (50th = 0)
        1.25 AS peers_step_ratio,   -- times the peer median per point against; its inverse
                                    -- (0.8 times) is a point for
        0.5 AS broad_strength,      -- the aggregated average counts this much of the peers'
        0.5 AS checks_strength,     -- at most this much of a score point from the checks
        2.0 AS runway_neutral_years, -- years of cash that score 0
        1.0 AS runway_step_years,   -- years of cash per score point
        1.0 AS funding_cap,         -- the most a long runway counts for
        10.0 AS dilution_neutral_pct, -- % a year the share count grows at a score of 0
        10.0 AS dilution_step_pct,  -- % a year per score point
        1.0 AS dilution_cap,        -- the most a flat or shrinking share count counts for
        10.0 AS return_neutral_pct, -- % return on capital (on equity for a bank) scoring 0
        5.0 AS return_step_pct,     -- % of return per score point
        1.0 AS conversion_neutral,  -- operating cash flow per unit of net income scoring 0
        0.25 AS conversion_step,    -- per score point
        5.0 AS fcf_margin_neutral_pct, -- % of revenue left after capex and share-based pay
        5.0 AS fcf_margin_step_pct, -- % of revenue per score point
        2.0 AS leverage_neutral,    -- net debt over EBITDA scoring 0
        1.0 AS leverage_step,       -- turns of EBITDA per score point
        4.0 AS cover_neutral,       -- operating profit over interest scoring 0
        1.5 AS cover_step,          -- turns of interest per score point
        3.0 AS share_step_pct,      -- % a year the share count grows per point against
        -- the most a warning counts for: high cash conversion, low debt, a high cover and
        -- buybacks show a danger is absent, which is no reason to buy
        1.0 AS warning_cap,
        -- raise it when what a part's points mean changes (a step, a cap, a mapping), so the
        -- track record can tell logged scores on different scales apart. 2: peers on a log
        -- scale, history and peers capped at 0 while quality is negative
        2 AS scale_version
),

-- the scales: how many points each reading is worth
view_points AS (
    SELECT * FROM (VALUES
        ('strengthened', 1.5), ('mixed', -0.5), ('weakened', -1.5)
    ) AS t(view, points)  -- open or unchanged: 0
),

trend_points AS (
    SELECT * FROM (VALUES
        ('strong_tailwind', 2.0), ('tailwind', 1.0), ('neutral', 0.0), ('headwind', -1.0),
        ('strong_headwind', -2.0)
    ) AS t(level, points)
),

hype_points AS (
    SELECT * FROM (VALUES
        ('peak', -2.0), ('building', -1.0), ('deflating', -0.5), ('none', 0.0),
        ('washed_out', 1.0)
    ) AS t(level, points)
),

labels AS (
    SELECT * FROM (VALUES
        ('ev_ebitda', 'EV/EBITDA'), ('ev_ebitda_cycle', 'EV/EBITDA on 5-year average EBITDA'),
        ('pe', 'P/E'), ('ev_sales', 'EV/Sales'), ('price_cash', 'Price to net cash')
    ) AS t(metric, label)
),

industry AS (
    SELECT m.slug, i.key, i.name, i.metric, i.cyclical, i.long_term_level, i.long_term_summary,
        i.long_term_reviewed, i.hype_level, i.hype_summary, i.hype_reviewed
    FROM main.raw_industry_members AS m
    JOIN main.raw_industries AS i ON i.key = m.industry
),

-- ---------------------------------------------------------------- thesis
checked AS (
    SELECT
        slug,
        count(*) FILTER (WHERE status = 'passed') AS passed,
        count(*) FILTER (WHERE status = 'partly') AS partly,
        count(*) FILTER (WHERE status = 'failed') AS failed,
        count(*) FILTER (WHERE status IN ('passed', 'partly', 'failed')) AS judged
    FROM main.raw_checks
    GROUP BY slug
),

thesis AS (
    SELECT
        r.slug, 'thesis' AS part, NULL AS metric,
        greatest(-l.score_cap, least(l.score_cap,
            coalesce(v.points, 0.0)
            + CASE WHEN k.judged > 0
                THEN l.checks_strength * (k.passed + 0.5 * k.partly - k.failed) / k.judged
                ELSE 0.0 END
        )) AS score,
        CASE r.view
            WHEN 'open' THEN 'No research round has moved our view yet'
            ELSE printf('Our view is %s since %s', r.view, strftime(r.view_since, '%-d %b %Y'))
        END
        || CASE WHEN k.judged > 0
            THEN printf('; of the checks judged, %d passed, %d partly and %d failed',
                k.passed, k.partly, k.failed)
            ELSE '; no check has been judged yet' END
        || '.' AS reason
    FROM marts.research AS r
    CROSS JOIN limits AS l
    LEFT JOIN view_points AS v USING (view)
    LEFT JOIN checked AS k USING (slug)
),

-- ---------------------------------------------------------------- history
-- the multiple each company is judged on against its past: its industry's (EV/EBITDA
-- without one), cycle-adjusted for a cyclical industry once that series is long enough
history_metric AS (
    SELECT
        c.slug,
        CASE
            WHEN i.cyclical AND i.metric = 'ev_ebitda' AND cyc.months >= l.min_history_months
                THEN 'ev_ebitda_cycle'
            ELSE coalesce(i.metric, 'ev_ebitda')
        END AS metric
    FROM main.companies AS c
    CROSS JOIN limits AS l
    LEFT JOIN industry AS i USING (slug)
    LEFT JOIN marts.own_valuation AS cyc ON cyc.slug = c.slug AND cyc.metric = 'ev_ebitda_cycle'
),

history AS (
    SELECT
        h.slug, 'history' AS part, h.metric,
        greatest(-l.score_cap, least(l.score_cap, (50 - h.percentile) / l.history_step))
            AS score,
        printf('%s of %.1f is higher than in %.0f%% of the months since %s',
            n.label, h.current, h.percentile, strftime(h.since, '%b %Y'))
        || printf(' (its usual range %.1f to %.1f).', h.low, h.high) AS reason
    FROM history_metric AS m
    JOIN marts.own_valuation AS h USING (slug, metric)
    JOIN labels AS n USING (metric)
    CROSS JOIN limits AS l
    WHERE h.months >= l.min_history_months AND isfinite(h.current)
),

-- ---------------------------------------------------------------- peers
peers AS (
    SELECT
        v.slug, 'peers' AS part, v.metric,
        CASE
            WHEN v.value <= 0 THEN l.score_cap  -- its enterprise value is below its net cash
            ELSE greatest(-l.score_cap, least(l.score_cap,
                -ln(1 + v.relative_pct / 100) / ln(l.peers_step_ratio)
                * CASE v.basis WHEN 'broad' THEN l.broad_strength ELSE 1.0 END
            ))
        END AS score,
        CASE
            WHEN v.metric = 'price_cash' AND v.value < 1
                THEN printf('It trades below its net cash: its price to net cash of %.1f is '
                    || '%.0f%% %s ', v.value, abs(v.relative_pct),
                    CASE WHEN v.relative_pct < 0 THEN 'below' ELSE 'above' END)
            WHEN v.value < 0 THEN printf('It trades below its net cash: its enterprise value '
                || 'is negative, so its %s of %.1f is below ', n.label, v.value)
            ELSE printf('%s of %.1f is %.0f%% %s ', n.label, v.value, abs(v.relative_pct),
                CASE WHEN v.relative_pct < 0 THEN 'below' ELSE 'above' END)
        END
        || CASE v.basis
            WHEN 'peers' THEN printf('the median of %d %s peers (%.1f, %s)', v.peers_used,
                v.industry_name, v.peer_median,
                CASE v.peer_data WHEN 'reported' THEN 'from their annual reports'
                    ELSE 'on trailing twelve-month figures' END)
            ELSE printf('the %s average for %s (%.1f, %d firms)', v.benchmark_region,
                v.benchmark_industry, v.benchmark, v.benchmark_firms)
                || CASE
                    WHEN NOT v.trusted THEN printf('; its peers wait for figures from their '
                        || 'reports, since its multiple on trailing figures is %.0f%% off its '
                        || 'own report', abs(v.ttm_gap_pct))
                    ELSE '; too few peers with figures'
                END
        END
        || '.' AS reason
    FROM marts.peer_valuation AS v
    JOIN labels AS n USING (metric)
    CROSS JOIN limits AS l
    WHERE v.basis IS NOT NULL AND isfinite(v.relative_pct)
),

-- ---------------------------------------------------------------- the industry readings
long_term AS (
    SELECT
        i.slug, 'long_term' AS part, NULL AS metric,
        p.points AS score,
        printf('%s: %s (reviewed %s). ', i.name, replace(i.long_term_level, '_', ' '),
            strftime(i.long_term_reviewed, '%-d %b %Y'))
        || i.long_term_summary AS reason
    FROM industry AS i
    JOIN trend_points AS p ON p.level = i.long_term_level
),

hype AS (
    SELECT
        i.slug, 'hype' AS part, NULL AS metric,
        p.points AS score,
        printf('%s: %s (reviewed %s). ', i.name, replace(i.hype_level, '_', ' '),
            strftime(i.hype_reviewed, '%-d %b %Y'))
        || i.hype_summary AS reason
    FROM industry AS i
    JOIN hype_points AS p ON p.level = i.hype_level
),

-- ---------------------------------------------------------------- funding
funding AS (
    SELECT
        f.slug, 'funding' AS part, NULL AS metric,
        greatest(-l.score_cap, least(l.funding_cap,
            (f.runway_years - l.runway_neutral_years) / l.runway_step_years
        )) AS score,
        printf('Cash and short-term investments of %.0fm %s (%s) last %.1f years at a burn of '
            || '%.0fm a year (%s to %s).',
            (f.cash + coalesce(f.short_term_investments, 0)) / 1e6, f.ccy,
            strftime(f.balance_sheet_end, '%-d %b %Y'), f.runway_years, f.cash_burn / 1e6,
            CASE f.basis WHEN 'ttm' THEN 'twelve months' ELSE 'fiscal year' END,
            strftime(f.period_end, '%-d %b %Y')) AS reason
    FROM marts.funding AS f
    CROSS JOIN limits AS l
    WHERE f.burns_cash AND isfinite(f.runway_years)
),

-- ---------------------------------------------------------------- dilution
dilution AS (
    SELECT
        d.slug, 'dilution' AS part, NULL AS metric,
        greatest(-l.score_cap, least(l.dilution_cap,
            (l.dilution_neutral_pct - d.growth_pct) / l.dilution_step_pct
        )) AS score,
        CASE
            WHEN d.growth_1y_pct IS NULL THEN printf(
                'Share count %+.0f%% a year over the three years to fiscal %d.',
                d.growth_3y_pct, d.fiscal_year)
            WHEN d.growth_3y_pct IS NULL THEN printf(
                'Share count %+.0f%% in fiscal %d.', d.growth_1y_pct, d.fiscal_year)
            ELSE printf(
                'Share count %+.0f%% in fiscal %d, %+.0f%% a year over three years.',
                d.growth_1y_pct, d.fiscal_year, d.growth_3y_pct)
        END AS reason
    FROM marts.dilution AS d
    CROSS JOIN limits AS l
    WHERE isfinite(d.growth_pct)
),

-- ---------------------------------------------------------------- quality and strength
-- a bank (its industry valued on P/E) lives on its debt and its cash flows are its trade, so
-- it is judged on its return on equity and its share count alone
banks AS (SELECT slug FROM industry WHERE metric = 'pe'),

-- each input of the two parts with its scale: direction 1 when more is better, -1 when less
-- is; cap the most it counts for; applies_to all companies, banks or the others. Rows of one
-- input are alternatives (return) or measures of one danger (debt), shown in position order.
inputs AS (
    SELECT
        q.slug, 'quality' AS part, 'return' AS input, 1 AS position, 'others' AS applies_to,
        q.roc_pct AS figure, 1 AS direction, l.return_neutral_pct AS neutral,
        l.return_step_pct AS step, l.score_cap AS cap,
        printf('return on capital of %.0f%% (median of %d fiscal year%s)', q.roc_pct,
            q.roc_years, CASE WHEN q.roc_years = 1 THEN '' ELSE 's' END) AS text
    FROM marts.quality AS q CROSS JOIN limits AS l

    UNION ALL
    SELECT
        q.slug, 'quality', 'return', 1, 'banks', q.roe_pct, 1, l.return_neutral_pct,
        l.return_step_pct, l.score_cap,
        printf('return on equity of %.0f%% (median of %d fiscal year%s)', q.roe_pct,
            q.roe_years, CASE WHEN q.roe_years = 1 THEN '' ELSE 's' END)
    FROM marts.quality AS q CROSS JOIN limits AS l

    UNION ALL
    SELECT
        q.slug, 'quality', 'conversion', 2, 'others', q.cash_conversion, 1,
        l.conversion_neutral, l.conversion_step, l.warning_cap,
        printf('operating cash flow %.1f times net income over %d fiscal year%s',
            q.cash_conversion, q.cash_years, CASE WHEN q.cash_years = 1 THEN '' ELSE 's' END)
    FROM marts.quality AS q CROSS JOIN limits AS l

    UNION ALL
    SELECT
        q.slug, 'quality', 'free_cash_flow', 3, 'others', q.fcf_after_sbc_margin_pct, 1,
        l.fcf_margin_neutral_pct, l.fcf_margin_step_pct, l.score_cap,
        printf('free cash flow after share-based pay %.0f%% of revenue over %d fiscal year%s',
            q.fcf_after_sbc_margin_pct, q.cash_years,
            CASE WHEN q.cash_years = 1 THEN '' ELSE 's' END)
    FROM marts.quality AS q CROSS JOIN limits AS l

    UNION ALL
    SELECT
        s.slug, 'strength', 'debt', 1, 'others',
        CASE
            WHEN s.net_debt <= 0 THEN 0.0
            WHEN s.ebitda <= 0 THEN CAST('Infinity' AS DOUBLE)
            ELSE s.net_debt_ebitda
        END,
        -1, l.leverage_neutral, l.leverage_step, l.warning_cap,
        CASE
            WHEN s.net_debt <= 0 THEN 'net cash'
            WHEN s.ebitda <= 0 THEN 'net debt and no EBITDA to carry it'
            ELSE printf('net debt %.1f times EBITDA', s.net_debt_ebitda)
        END
    FROM marts.strength AS s CROSS JOIN limits AS l

    UNION ALL
    SELECT
        s.slug, 'strength', 'debt', 2, 'others', s.interest_cover, 1, l.cover_neutral,
        l.cover_step, l.warning_cap,
        printf('operating profit %.1f times its interest in fiscal %d', s.interest_cover,
            s.fiscal_year)
    FROM marts.strength AS s CROSS JOIN limits AS l
    WHERE coalesce(s.net_debt > 0, TRUE)  -- with net cash, its cash could repay the debt

    UNION ALL
    SELECT
        s.slug, 'strength', 'shares', 3, 'all', s.share_growth_3y_pct, -1, 0.0,
        l.share_step_pct, l.warning_cap,
        printf('share count %+.1f%% a year over three years', s.share_growth_3y_pct)
    FROM marts.strength AS s CROSS JOIN limits AS l
),

-- each input graded; a NULL figure drops out, as does a NaN, while an infinite one (debt and
-- no EBITDA) takes the full score. The two debt measures warn of one danger, so the worse
-- of them counts.
graded AS (
    SELECT
        i.slug, i.part, i.input,
        min(i.position) AS position,
        min(greatest(-l.score_cap, least(i.cap,
            i.direction * (i.figure - i.neutral) / i.step
        ))) AS score,
        string_agg(i.text, ', ' ORDER BY i.position) AS text
    FROM inputs AS i
    CROSS JOIN limits AS l
    LEFT JOIN banks AS b USING (slug)
    WHERE NOT isnan(i.figure)
        AND i.applies_to IN ('all', CASE WHEN b.slug IS NULL THEN 'others' ELSE 'banks' END)
    GROUP BY i.slug, i.part, i.input
),

-- each part is the average of its graded inputs. Cash conversion and free cash flow refine a
-- return: on their own they make no quality part, as high conversion only rules out a danger.
quality_and_strength AS (
    SELECT
        slug, part, NULL AS metric,
        avg(score) AS score,
        CASE part WHEN 'quality' THEN 'Quality: ' ELSE 'Strength: ' END
        || string_agg(text, '; ' ORDER BY position) || '.' AS reason
    FROM graded
    GROUP BY slug, part
    HAVING part = 'strength' OR bool_or(input = 'return')
),

-- ---------------------------------------------------------------- the ruleset
-- which ruleset scores a company (weights in marts.score_weights): early_stage when its
-- industry is valued on price to net cash; cash_burning when it burns cash and its industry
-- is not valued on P/E (a bank's operating cash flow says nothing of its funding); else
-- established
ruleset_of AS (
    SELECT
        c.slug,
        CASE
            WHEN i.metric = 'price_cash' THEN 'early_stage'
            WHEN f.burns_cash AND coalesce(i.metric, '') <> 'pe' THEN 'cash_burning'
            ELSE 'established'
        END AS ruleset
    FROM main.companies AS c
    LEFT JOIN industry AS i USING (slug)
    LEFT JOIN marts.funding AS f USING (slug)
),

parts AS (
    SELECT * FROM thesis
    UNION ALL SELECT * FROM history
    UNION ALL SELECT * FROM peers
    UNION ALL SELECT * FROM funding
    UNION ALL SELECT * FROM dilution
    UNION ALL SELECT * FROM quality_and_strength
    UNION ALL SELECT * FROM long_term
    UNION ALL SELECT * FROM hype
),

-- a part the company's ruleset does not list drops out here
weighed AS (
    SELECT p.*, w.weight, r.ruleset
    FROM parts AS p
    JOIN ruleset_of AS r USING (slug)
    JOIN marts.score_weights AS w ON w.ruleset = r.ruleset AND w.part = p.part
),

-- cheap needs quality: cheapness alone picks companies that are cheap for a reason
backed AS (
    SELECT
        w.*,
        w.part IN ('history', 'peers') AND w.score > 0 AND w.slug IN (
            SELECT slug FROM weighed WHERE part = 'quality' AND score < 0
        ) AS cheap_without_quality
    FROM weighed AS w
)

SELECT
    b.slug, b.part, b.metric, b.weight,
    CASE WHEN b.cheap_without_quality THEN 0.0 ELSE b.score END AS score,
    b.reason || CASE WHEN b.cheap_without_quality
        THEN ' It counts for nothing while the quality part is negative.' ELSE '' END AS reason,
    l.scale_version, b.ruleset
FROM backed AS b
CROSS JOIN limits AS l
