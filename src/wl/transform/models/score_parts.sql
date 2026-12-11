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
--               industry average at half strength when too few peers have figures
--   funding     how many years its cash lasts at its own burn (marts.funding), for a
--               company that burns cash: under two years counts against, more counts for,
--               up to funding_cap (a long runway is no reason to buy)
--   dilution    how fast its share count grows (marts.dilution: the faster of the last year
--               and the yearly rate over three): dilution_neutral_pct a year scores 0, each
--               dilution_step_pct more a point against, up to dilution_cap for a flat count
--   long_term   the industry's structural trend over five to ten years
--   hype        the market's mood around the industry: peak hype counts against
-- Each company is scored on one ruleset (see ruleset_of), whose weights are in
-- marts.score_weights; a part its ruleset does not list has no row. A part without its data
-- has no row either, nor one whose figure is not a finite number (a NaN would clamp to a full
-- +2 or -2, since it sorts above every number); marts.scores re-weights the rest. metric names
-- the multiple behind the history and peers parts; scale_version and ruleset are logged with
-- each part.
WITH limits AS (
    SELECT
        2.0 AS score_cap,           -- a part scores from -score_cap to +score_cap
        36 AS min_history_months,   -- three years of month-ends
        25.0 AS history_step,       -- percentile points per score point (50th = 0)
        25.0 AS peers_step,         -- % from the peer median per score point
        0.5 AS broad_strength,      -- the aggregated average counts this much of the peers'
        0.5 AS checks_strength,     -- at most this much of a score point from the checks
        2.0 AS runway_neutral_years, -- years of cash that score 0
        1.0 AS runway_step_years,   -- years of cash per score point
        1.0 AS funding_cap,         -- the most a long runway counts for
        10.0 AS dilution_neutral_pct, -- % a year the share count grows at a score of 0
        10.0 AS dilution_step_pct,  -- % a year per score point
        1.0 AS dilution_cap,        -- the most a flat or shrinking share count counts for
        -- raise it when what a part's points mean changes (a step, a cap, a mapping), so the
        -- track record can tell logged scores on different scales apart
        1 AS scale_version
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
        greatest(-l.score_cap, least(l.score_cap,
            -v.relative_pct / l.peers_step
            * CASE v.basis WHEN 'broad' THEN l.broad_strength ELSE 1.0 END
        )) AS score,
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
    UNION ALL SELECT * FROM long_term
    UNION ALL SELECT * FROM hype
)

-- a part the company's ruleset does not list drops out here
SELECT p.slug, p.part, p.metric, w.weight, p.score, p.reason, l.scale_version, r.ruleset
FROM parts AS p
JOIN ruleset_of AS r USING (slug)
JOIN marts.score_weights AS w ON w.ruleset = r.ruleset AND w.part = p.part
CROSS JOIN limits AS l
