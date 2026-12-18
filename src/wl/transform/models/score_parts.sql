MODEL (
    name marts.score_parts,
    kind VIEW
);

-- The decision score's parts, one row per company and part, each scored from -2 (against
-- buying) to +2 (for buying) with the reason in words. Every comparison is with something
-- that belongs to the company: our own research, its own past and figures, its own industry.
--   thesis      our view (research notes) and the record of its checks, which a
--               pre-revenue company's progress part holds instead
--   history     today's multiple against the company's own monthly history (at least
--               min_history_months); a cyclical industry uses the cycle-adjusted multiple
--   peers       the same multiple against its industry's peer median, or the aggregated
--               industry average at half strength when too few peers have figures, on a log
--               scale: half the median counts as far for as double the median against.
--               Where the industry has an aggregated average, the peer reading counts only
--               as far as the average agrees: nothing when the two point opposite ways, else
--               the weaker of the two, so one peer more or less cannot flip a thin median
--   quality     how good the business is, from its own figures (marts.measured_parts)
--   strength    how safe its balance sheet is, from its own figures (marts.measured_parts)
--   progress    how far it moved toward paying its own way over its latest fiscal year
--               (marts.measured_parts); for a pre-revenue company, whose milestones are its
--               progress, the record of its checks at full strength
--   funding     how many years its cash lasts at its own burn (marts.funding), for a
--               company that burns cash: under two years counts against, more counts for,
--               up to funding_cap (a long runway is no reason to buy); never a bank's
--   dilution    how fast its share count grows (marts.measured_parts)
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
        -- raise it when what a part's points mean changes (a step, a cap, a mapping), so the
        -- track record can tell logged scores on different scales apart. 2: peers on a log
        -- scale, history and peers capped at 0 while quality is negative. 3: a pre-revenue
        -- company's checks leave its thesis part for its progress part. 4: the peers part
        -- counts only as far as the aggregated industry average agrees
        4 AS scale_version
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

-- a bank (marts.profile) has no burn to fund
banks AS (SELECT slug FROM marts.profile WHERE bank),

-- ---------------------------------------------------------------- the ruleset
-- which ruleset scores a company (marts.ruleset_of, which the composite backtest reads too).
-- Where its progress is the record of its checks (marts.rulesets), they leave its thesis part.
ruleset_of AS (
    SELECT slug, ruleset, progress_from_checks FROM marts.ruleset_of
),

-- ---------------------------------------------------------------- thesis
-- record: the checks judged, from -1 (all failed) to +1 (all passed), partly counting half
checked AS (
    SELECT *, CASE WHEN judged > 0 THEN (passed + 0.5 * partly - failed) / judged END AS record
    FROM (
        SELECT
            slug,
            count(*) FILTER (WHERE status = 'passed') AS passed,
            count(*) FILTER (WHERE status = 'partly') AS partly,
            count(*) FILTER (WHERE status = 'failed') AS failed,
            count(*) FILTER (WHERE status IN ('passed', 'partly', 'failed')) AS judged
        FROM main.raw_checks
        GROUP BY slug
    )
),

-- the reason names the grounds the view rests on (marts.research's view_grounds)
thesis AS (
    SELECT
        r.slug, 'thesis' AS part, NULL AS metric,
        greatest(-l.score_cap, least(l.score_cap,
            coalesce(v.points, 0.0)
            + CASE WHEN o.progress_from_checks THEN 0.0
                ELSE coalesce(l.checks_strength * k.record, 0.0) END
        )) AS score,
        CASE r.view
            WHEN 'open' THEN 'No research round has moved our view yet'
            ELSE printf('Our view is %s since %s', r.view, strftime(r.view_since, '%-d %b %Y'))
        END
        || CASE WHEN r.view_grounds IS NULL THEN '' ELSE ', on ' || r.view_grounds END
        || CASE
            WHEN o.progress_from_checks THEN ''
            WHEN k.judged > 0 THEN printf('; of the checks judged, %d passed, %d partly and '
                || '%d failed', k.passed, k.partly, k.failed)
            ELSE '; no check has been judged yet'
        END
        || '.' AS reason
    FROM marts.research AS r
    JOIN ruleset_of AS o USING (slug)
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
-- the points against what the company is compared with (the peer median, or the aggregated
-- average at half strength), and, beside a peer median, against the aggregated average; a
-- multiple at or below zero has no logarithm and scores as the cheapest there is
peer_readings AS (
    SELECT
        v.*,
        CASE WHEN v.value > 0 THEN greatest(-l.score_cap, least(l.score_cap,
            -ln(1 + v.relative_pct / 100) / ln(l.peers_step_ratio)
            * CASE v.basis WHEN 'broad' THEN l.broad_strength ELSE 1.0 END
        )) END AS compared_points,
        -- least and greatest skip a NULL, so an industry without an average is ruled out here
        CASE WHEN v.value > 0 AND v.basis = 'peers' AND v.average_relative_pct IS NOT NULL
            THEN greatest(-l.score_cap, least(l.score_cap,
                -ln(1 + v.average_relative_pct / 100) / ln(l.peers_step_ratio)
            ))
        END AS average_points
    FROM marts.peer_valuation AS v
    CROSS JOIN limits AS l
    WHERE v.basis IS NOT NULL AND isfinite(v.relative_pct)
),

-- how the aggregated average bears on the reading, decided once for the score and its reason
peer_agreement AS (
    SELECT
        *,
        CASE
            WHEN average_points IS NULL THEN 'no_average'
            WHEN compared_points * average_points < 0 THEN 'opposite'
            WHEN abs(average_points) < abs(compared_points) THEN 'weaker'
            ELSE 'as_strong'
        END AS agreement
    FROM peer_readings
),

peers AS (
    SELECT
        v.slug, 'peers' AS part, v.metric,
        CASE
            WHEN v.value <= 0 THEN l.score_cap  -- its enterprise value is below its net cash
            WHEN v.agreement = 'opposite' THEN 0.0
            WHEN v.agreement = 'weaker' THEN sign(v.compared_points) * abs(v.average_points)
            ELSE v.compared_points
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
            ELSE printf('the %s average for %s (%.1f, %d firms, %s)', v.benchmark_region,
                v.benchmark_industry, v.benchmark, v.benchmark_firms,
                strftime(v.benchmark_as_of, '%B %Y'))
                || CASE
                    WHEN NOT v.trusted THEN printf('; its peers wait for figures from their '
                        || 'reports, since its multiple on trailing figures is %.0f%% off its '
                        || 'own report', abs(v.ttm_gap_pct))
                    ELSE '; too few peers with figures'
                END
        END
        || CASE
            WHEN v.agreement = 'no_average' THEN ''
            ELSE printf('; the %s average for %s (%.1f, %d firms, %s) puts it %.0f%% %s',
                v.benchmark_region, v.benchmark_industry, v.benchmark, v.benchmark_firms,
                strftime(v.benchmark_as_of, '%B %Y'), abs(v.average_relative_pct),
                CASE WHEN v.average_relative_pct < 0 THEN 'below' ELSE 'above' END)
                || CASE v.agreement
                    WHEN 'opposite' THEN ', so the two disagree and it counts for nothing'
                    WHEN 'weaker' THEN ', so it counts only that far'
                    ELSE ''
                END
        END
        || '.' AS reason
    FROM peer_agreement AS v
    JOIN labels AS n USING (metric)
    CROSS JOIN limits AS l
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
    WHERE f.burns_cash AND isfinite(f.runway_years) AND f.slug NOT IN (SELECT slug FROM banks)
),

-- ------------------------------------------------- quality, strength, dilution, progress
-- the parts graded from the company's own figures on today's figures (marts.measured_parts):
-- quality, strength, dilution and progress, unless a pre-revenue company's checks are its
-- progress
measured AS (
    SELECT m.slug, m.part, NULL AS metric, m.score, m.reason
    FROM marts.measured_parts AS m
    JOIN ruleset_of AS o USING (slug)
    WHERE m.current AND NOT (m.part = 'progress' AND o.progress_from_checks)
),

-- a pre-revenue company's progress: the record of its checks, its milestones, at full
-- strength
checks_progress AS (
    SELECT
        k.slug, 'progress' AS part, NULL AS metric,
        l.score_cap * k.record AS score,
        printf('Progress: of the checks judged, %d passed, %d partly and %d failed.',
            k.passed, k.partly, k.failed) AS reason
    FROM checked AS k
    JOIN ruleset_of AS o USING (slug)
    CROSS JOIN limits AS l
    WHERE o.progress_from_checks AND k.judged > 0
),

parts AS (
    SELECT * FROM thesis
    UNION ALL SELECT * FROM history
    UNION ALL SELECT * FROM peers
    UNION ALL SELECT * FROM funding
    UNION ALL SELECT * FROM measured
    UNION ALL SELECT * FROM checks_progress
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
