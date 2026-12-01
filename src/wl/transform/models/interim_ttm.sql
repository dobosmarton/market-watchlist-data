MODEL (
    name marts.interim_ttm,
    kind VIEW
);

-- A data source's trailing twelve months (main.raw_statement_figures), one row per company
-- and source line: the sum of the line's four newest quarters, and whether it can be trusted.
-- A source defines its lines its own way, so a line is trusted only where its figure for the
-- latest filed fiscal year agrees with the filed one; `problem` says why one is not.
-- marts.fin_ttm uses the trusted lines for companies that file no interim reports we read.
WITH limits AS (
    SELECT
        1.0 AS agree_limit,           -- % the source's fiscal year may differ from the filed one
        7 AS same_day_limit,          -- days two period ends may differ and be the same period
        80 AS quarter_min_days,       -- days between two quarters' ends, at least
        100 AS quarter_max_days,      -- and at most
        380 AS reach_limit_days,      -- days after the fiscal year the newest quarter may end
        60.0 AS quarter_share_limit   -- % of its year a quarter's revenue stays below (more:
                                      -- the source gives years to date, not quarters)
),
latest_fy AS (
    SELECT slug, period_end, revenue, op_income, net_income, dna FROM marts.fin_annual
    QUALIFY row_number() OVER (PARTITION BY slug ORDER BY period_end DESC) = 1
),
filed AS (
    SELECT slug, period_end, 'revenue' AS concept, revenue AS value FROM latest_fy
    UNION ALL
    SELECT slug, period_end, 'op_income', op_income FROM latest_fy
    UNION ALL
    SELECT slug, period_end, 'net_income', net_income FROM latest_fy
    UNION ALL
    SELECT slug, period_end, 'dna', dna FROM latest_fy
),
quarters AS (
    -- each line's quarters, newest first, with the days since the quarter before
    SELECT
        s.slug, s.concept, s.tag, s.period_end, s.value, s.ccy, s.source,
        row_number() OVER newest AS n,
        date_diff('day', lead(s.period_end) OVER newest, s.period_end) AS days_after_previous
    FROM main.raw_statement_figures AS s
    WHERE s.months = 3
    WINDOW newest AS (PARTITION BY s.slug, s.tag ORDER BY s.period_end DESC)
),
summed AS (
    SELECT
        q.slug, q.concept, q.tag, any_value(q.source) AS source,
        max(q.period_end) AS period_end,
        min(q.period_end) AS first_end,
        sum(q.value) AS value,
        count(*) = 4
            AND bool_and(
                q.n = 4 OR q.days_after_previous BETWEEN l.quarter_min_days AND l.quarter_max_days
            ) AS in_a_row,
        bool_and(q.ccy = c.reporting_ccy) AS in_reporting_ccy
    FROM quarters AS q
    JOIN main.companies AS c USING (slug)
    CROSS JOIN limits AS l
    WHERE q.n <= 4
    GROUP BY q.slug, q.concept, q.tag
),
source_fy AS (
    -- the source's own figure for the latest filed fiscal year, and its quarter ending with it
    SELECT
        y.slug, s.tag,
        max(s.value) FILTER (WHERE s.months = 12) AS year_value,
        max(s.value) FILTER (WHERE s.months = 3) AS last_quarter_value
    FROM latest_fy AS y
    CROSS JOIN limits AS l
    JOIN main.raw_statement_figures AS s
        ON s.slug = y.slug AND abs(date_diff('day', s.period_end, y.period_end)) <= l.same_day_limit
    GROUP BY y.slug, s.tag
),
checked AS (
    SELECT
        s.slug, s.concept, s.tag, s.source, s.period_end, s.first_end, s.value,
        y.period_end AS fiscal_year_end,
        f.year_value AS source_fy,
        d.value AS filed_fy,
        (f.year_value / nullif(d.value, 0) - 1) * 100 AS gap_pct,
        CASE
            WHEN NOT s.in_a_row THEN 'not four quarters in a row'
            WHEN NOT s.in_reporting_ccy THEN 'not in the reporting currency'
            WHEN y.period_end IS NULL THEN 'no filed fiscal year'
            WHEN s.period_end <= y.period_end + to_days(l.same_day_limit)
                THEN 'no quarter after the filed fiscal year'
            WHEN s.period_end > y.period_end + to_days(l.reach_limit_days)
                THEN 'the filed fiscal year is over a year older than the quarters'
            WHEN f.year_value IS NULL OR nullif(d.value, 0) IS NULL
                THEN 'no fiscal year of both to compare'
            WHEN abs(f.year_value / d.value - 1) * 100 > l.agree_limit
                THEN 'its fiscal year differs from the filed one'
            WHEN s.concept = 'revenue'
                AND f.last_quarter_value / nullif(f.year_value, 0) * 100 >= l.quarter_share_limit
                THEN 'the quarters look like years to date'
        END AS problem
    FROM summed AS s
    CROSS JOIN limits AS l
    LEFT JOIN latest_fy AS y USING (slug)
    LEFT JOIN source_fy AS f ON f.slug = s.slug AND f.tag = s.tag
    LEFT JOIN filed AS d ON d.slug = s.slug AND d.concept = s.concept
),
judged AS (
    -- a line counts only over the same quarters as a trusted revenue
    SELECT
        c.slug, c.concept, c.tag, c.source, c.period_end, c.value, c.fiscal_year_end,
        c.source_fy, c.filed_fy, c.gap_pct,
        coalesce(c.problem, CASE WHEN r.slug IS NULL THEN 'revenue is not trusted' END)
            AS problem
    FROM checked AS c
    LEFT JOIN checked AS r
        ON r.slug = c.slug AND r.concept = 'revenue' AND r.problem IS NULL
       AND r.period_end = c.period_end AND r.first_end = c.first_end
)
SELECT *, problem IS NULL AS trusted FROM judged
