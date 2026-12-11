MODEL (
    name marts.measured_parts,
    kind VIEW
);

-- The decision score's parts that grade a company's own filed figures on fixed thresholds, for
-- today and for each fiscal year on file: one row per company, part and set of figures, scored
-- from -2 (against buying) to +2 (for buying) with the reason in words.
--   quality   how good the business is (marts.quality_history): return on capital, cash
--             conversion and free cash flow after share-based pay, averaged (no part without
--             the return); a bank on its return on equity alone
--   strength  how safe its balance sheet is (marts.strength_history): its debt (the worse of
--             net debt over EBITDA and interest cover) and its share count over three years,
--             averaged; a bank on its share count alone
--   progress  how far it moved toward paying its own way over a fiscal year
--             (marts.progress_history): revenue growth, the change in gross margin, how much of
--             the revenue added reached operating profit and the change in its cash burn,
--             averaged
--   dilution  how fast its share count grows (marts.dilution_history: the faster of the year's
--             growth and the yearly rate over three): dilution_neutral_pct a year scores 0, each
--             dilution_step_pct more a point against, up to dilution_cap for a flat count
-- current marks the figures today's score reads (marts.score_parts, which decides the parts a
-- company is scored on): each part's latest fiscal year, but for strength today's debt from the
-- trailing twelve months where interim reports allow (marts.strength), a row without a
-- period_end. Every other row grades the fiscal year ending period_end, for the backtest
-- (marts.measured_backtest). A part without its data has no row, nor one whose figure is not a
-- finite number (a NaN would clamp to a full +2 or -2, since it sorts above every number).
-- When what these points mean changes, raise scale_version in marts.score_parts.
WITH limits AS (
    SELECT
        2.0 AS score_cap,           -- as in score_parts: a part scores from -2 to +2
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
        20.0 AS growth_neutral_pct, -- % revenue growth over the fiscal year scoring 0
        20.0 AS growth_step_pct,    -- % of growth per score point
        5.0 AS margin_change_step_pts, -- points of gross margin gained per score point
        0.25 AS incremental_step,   -- operating profit per unit of revenue added, per point
        25.0 AS burn_step_pct,      -- % the cash burn falls per score point
        -- the most a warning counts for: high cash conversion, low debt, a high cover and
        -- buybacks show a danger is absent, which is no reason to buy
        1.0 AS warning_cap
),

-- a bank (marts.profile) is judged on its return on equity and its share count alone
banks AS (SELECT slug FROM marts.profile WHERE bank),

-- today's strength, and each fiscal year's from its annual report
strength_figures AS (
    SELECT
        slug, CAST(NULL AS DATE) AS period_end, TRUE AS current, net_debt, ebitda,
        net_debt_ebitda, fiscal_year, interest_cover, share_growth_3y_pct
    FROM marts.strength

    UNION ALL
    SELECT
        slug, period_end, FALSE, net_debt, ebitda, net_debt_ebitda, fiscal_year,
        interest_cover, share_growth_3y_pct
    FROM marts.strength_history
),

-- ---------------------------------------------------------------- dilution
dilution AS (
    SELECT
        d.slug, 'dilution' AS part, d.period_end, d.latest AS current,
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
    FROM marts.dilution_history AS d
    CROSS JOIN limits AS l
    WHERE isfinite(d.growth_pct)
),

-- ---------------------------------------------------------------- quality, strength, progress
-- each input of the measured parts with its scale: direction 1 when more is better, -1 when
-- less is; cap the most it counts for; applies_to all companies, banks or the others. Rows of
-- one input are alternatives (return) or measures of one danger (debt), shown in position
-- order.
inputs AS (
    SELECT
        q.slug, q.period_end, q.latest AS current,
        'quality' AS part, 'return' AS input, 1 AS position, 'others' AS applies_to,
        q.roc_pct AS figure, 1 AS direction, l.return_neutral_pct AS neutral,
        l.return_step_pct AS step, l.score_cap AS cap,
        printf('return on capital of %.0f%% (median of %d fiscal year%s)', q.roc_pct,
            q.roc_years, CASE WHEN q.roc_years = 1 THEN '' ELSE 's' END) AS text
    FROM marts.quality_history AS q CROSS JOIN limits AS l

    UNION ALL
    SELECT
        q.slug, q.period_end, q.latest, 'quality', 'return', 1, 'banks', q.roe_pct, 1,
        l.return_neutral_pct, l.return_step_pct, l.score_cap,
        printf('return on equity of %.0f%% (median of %d fiscal year%s)', q.roe_pct,
            q.roe_years, CASE WHEN q.roe_years = 1 THEN '' ELSE 's' END)
    FROM marts.quality_history AS q CROSS JOIN limits AS l

    UNION ALL
    SELECT
        q.slug, q.period_end, q.latest, 'quality', 'conversion', 2, 'others',
        q.cash_conversion, 1, l.conversion_neutral, l.conversion_step, l.warning_cap,
        printf('operating cash flow %.1f times net income over %d fiscal year%s',
            q.cash_conversion, q.cash_years, CASE WHEN q.cash_years = 1 THEN '' ELSE 's' END)
    FROM marts.quality_history AS q CROSS JOIN limits AS l

    UNION ALL
    SELECT
        q.slug, q.period_end, q.latest, 'quality', 'free_cash_flow', 3, 'others',
        q.fcf_after_sbc_margin_pct, 1, l.fcf_margin_neutral_pct, l.fcf_margin_step_pct,
        l.score_cap,
        printf('free cash flow after share-based pay %.0f%% of revenue over %d fiscal year%s',
            q.fcf_after_sbc_margin_pct, q.cash_years,
            CASE WHEN q.cash_years = 1 THEN '' ELSE 's' END)
    FROM marts.quality_history AS q CROSS JOIN limits AS l

    UNION ALL
    SELECT
        s.slug, s.period_end, s.current, 'strength', 'debt', 1, 'others',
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
    FROM strength_figures AS s CROSS JOIN limits AS l

    UNION ALL
    SELECT
        s.slug, s.period_end, s.current, 'strength', 'debt', 2, 'others', s.interest_cover, 1,
        l.cover_neutral, l.cover_step, l.warning_cap,
        printf('operating profit %.1f times its interest in fiscal %d', s.interest_cover,
            s.fiscal_year)
    FROM strength_figures AS s CROSS JOIN limits AS l
    WHERE coalesce(s.net_debt > 0, TRUE)  -- with net cash, its cash could repay the debt

    UNION ALL
    SELECT
        s.slug, s.period_end, s.current, 'strength', 'shares', 3, 'all',
        s.share_growth_3y_pct, -1, 0.0, l.share_step_pct, l.warning_cap,
        printf('share count %+.1f%% a year over three years', s.share_growth_3y_pct)
    FROM strength_figures AS s CROSS JOIN limits AS l

    UNION ALL
    SELECT
        p.slug, p.period_end, p.latest, 'progress', 'growth', 1, 'all', p.revenue_growth_pct,
        1, l.growth_neutral_pct, l.growth_step_pct, l.score_cap,
        printf('revenue %+.0f%% in fiscal %d', p.revenue_growth_pct, p.fiscal_year)
    FROM marts.progress_history AS p CROSS JOIN limits AS l

    UNION ALL
    SELECT
        p.slug, p.period_end, p.latest, 'progress', 'gross_margin', 2, 'all',
        p.gross_margin_change_pts, 1, 0.0, l.margin_change_step_pts, l.score_cap,
        printf('gross margin %+.1f points to %.0f%%', p.gross_margin_change_pts,
            p.gross_margin_pct)
    FROM marts.progress_history AS p CROSS JOIN limits AS l

    UNION ALL
    SELECT
        p.slug, p.period_end, p.latest, 'progress', 'leverage', 3, 'all', p.incremental_margin,
        1, 0.0, l.incremental_step, l.score_cap,
        printf('operating profit %+.2f for each unit of revenue added', p.incremental_margin)
    FROM marts.progress_history AS p CROSS JOIN limits AS l

    UNION ALL
    SELECT
        p.slug, p.period_end, p.latest, 'progress', 'burn', 4, 'all', p.burn_change_pct, -1,
        0.0, l.burn_step_pct, l.score_cap,
        CASE
            WHEN p.fcf > 0 THEN 'free cash flow turned positive'
            ELSE printf('cash burn %s %.0f%%',
                CASE WHEN p.burn_change_pct < 0 THEN 'down' ELSE 'up' END,
                abs(p.burn_change_pct))
        END
    FROM marts.progress_history AS p CROSS JOIN limits AS l
),

-- each input graded; a NULL figure drops out, as does a NaN, while an infinite one (debt and
-- no EBITDA) takes the full score. The two debt measures warn of one danger, so the worse
-- of them counts.
graded AS (
    SELECT
        i.slug, i.period_end, i.current, i.part, i.input,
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
    GROUP BY i.slug, i.period_end, i.current, i.part, i.input
),

-- each part is the average of its graded inputs. Cash conversion and free cash flow refine a
-- return: on their own they make no quality part, as high conversion only rules out a danger.
measured AS (
    SELECT
        slug, part, period_end, current,
        avg(score) AS score,
        CASE part WHEN 'quality' THEN 'Quality: ' WHEN 'strength' THEN 'Strength: '
            ELSE 'Progress: ' END
        || string_agg(text, '; ' ORDER BY position) || '.' AS reason
    FROM graded
    GROUP BY slug, part, period_end, current
    HAVING part <> 'quality' OR bool_or(input = 'return')
)

SELECT * FROM measured
UNION ALL
SELECT * FROM dilution
