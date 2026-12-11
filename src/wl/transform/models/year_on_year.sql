MODEL (
    name marts.year_on_year,
    kind VIEW
);

-- Each company's latest twelve months against the twelve months a year before, and its
-- latest quarter against the same quarter a year before: one row per company and flow
-- (revenue, op_income, cfo, capex), in the reporting currency, from its own filed figures.
--   basis        ttm: the twelve months to the newest interim period (the latest fiscal year,
--                plus this year to date, less the same span a year before), against the
--                fiscal year before treated the same way, which takes that span two years
--                before as well; annual: the latest fiscal year against the one before, where
--                the interim figures cannot give both twelve months
--   period_end and prior_end  where the two twelve-month periods end
--   quarter_value and prior_quarter_value  the three months to the newest quarter end past the
--                fiscal year and to a year before it, where the company files both (a fourth
--                quarter is in no 10-Q)
-- A data source's quarters never come in: they cannot give the twelve months a year before.
WITH limits AS (
    SELECT
        10 AS match_days,       -- how far apart in days a year-earlier period may end or run
        7 AS start_days,        -- how long after a fiscal year's end the next may start
        80 AS quarter_min_days, -- how long a quarter runs
        100 AS quarter_max_days
),

flows AS (
    SELECT * FROM (VALUES ('revenue'), ('op_income'), ('cfo'), ('capex')) AS t(concept)
),

-- each fiscal year's flows, one row per flow, newest year first (recency 1)
years AS (
    SELECT
        a.slug, f.concept, a.period_end,
        CASE f.concept
            WHEN 'revenue' THEN a.revenue WHEN 'op_income' THEN a.op_income
            WHEN 'cfo' THEN a.cfo ELSE a.capex
        END AS value,
        row_number() OVER (PARTITION BY a.slug, f.concept ORDER BY a.period_end DESC) AS recency
    FROM marts.fin_annual AS a
    CROSS JOIN flows AS f
),

-- the latest fiscal year against the one before
annual AS (
    SELECT
        n.slug, n.concept, n.period_end, p.period_end AS prior_end, n.value,
        p.value AS prior_value
    FROM years AS n
    JOIN years AS p
        ON p.slug = n.slug AND p.concept = n.concept AND p.recency = 2
        AND date_diff('month', p.period_end, n.period_end) BETWEEN 11 AND 13
    WHERE n.recency = 1
),

-- this fiscal year to date: the newest interim flows that start where the latest fiscal year
-- ends
ytd AS (
    SELECT
        q.slug, q.concept, q.period_start, q.period_end, q.value,
        date_diff('day', q.period_start, q.period_end) AS days
    FROM marts.interim_facts AS q
    JOIN years AS y ON y.slug = q.slug AND y.concept = q.concept AND y.recency = 1
    CROSS JOIN limits AS l
    WHERE q.kind = 'flow'
        AND q.period_start BETWEEN y.period_end AND y.period_end + l.start_days * INTERVAL 1 DAY
    QUALIFY q.period_end = max(q.period_end) OVER (PARTITION BY q.slug)
),

-- the same span one and two years before, filed as comparatives
earlier AS (
    SELECT t.slug, t.concept, b.years_back, p.period_end, p.value
    FROM ytd AS t
    CROSS JOIN (VALUES (1), (2)) AS b(years_back)
    CROSS JOIN limits AS l
    JOIN marts.interim_facts AS p
        ON p.slug = t.slug AND p.concept = t.concept AND p.kind = 'flow'
        AND abs(date_diff('day', p.period_end + b.years_back * INTERVAL 1 YEAR, t.period_end))
            <= l.match_days
        AND abs(date_diff('day', p.period_start, p.period_end) - t.days) <= l.match_days
    QUALIFY row_number() OVER (
        PARTITION BY t.slug, t.concept, b.years_back
        ORDER BY abs(date_diff('day', p.period_end + b.years_back * INTERVAL 1 YEAR, t.period_end))
    ) = 1
),

trailing AS (
    SELECT
        t.slug, t.concept, t.period_end, e1.period_end AS prior_end,
        a.value + t.value - e1.value AS value,
        a.prior_value + e1.value - e2.value AS prior_value
    FROM ytd AS t
    JOIN annual AS a USING (slug, concept)
    JOIN earlier AS e1 ON e1.slug = t.slug AND e1.concept = t.concept AND e1.years_back = 1
    JOIN earlier AS e2 ON e2.slug = t.slug AND e2.concept = t.concept AND e2.years_back = 2
),

-- the company's newest quarter past the latest fiscal year, and the same quarter a year
-- before; a 10-Q gives cash flows only year to date, so they have one only in a first quarter
latest_quarter AS (
    SELECT q.slug, q.concept, q.period_end, q.value
    FROM marts.interim_facts AS q
    JOIN years AS y ON y.slug = q.slug AND y.concept = q.concept AND y.recency = 1
    CROSS JOIN limits AS l
    WHERE q.kind = 'flow'
        AND q.period_end > y.period_end
        AND date_diff('day', q.period_start, q.period_end)
            BETWEEN l.quarter_min_days AND l.quarter_max_days
    QUALIFY q.period_end = max(q.period_end) OVER (PARTITION BY q.slug)
),

quarters AS (
    SELECT n.slug, n.concept, n.period_end, n.value, p.value AS prior_value
    FROM latest_quarter AS n
    CROSS JOIN limits AS l
    JOIN marts.interim_facts AS p
        ON p.slug = n.slug AND p.concept = n.concept AND p.kind = 'flow'
        AND abs(date_diff('day', p.period_end + INTERVAL 1 YEAR, n.period_end)) <= l.match_days
        AND date_diff('day', p.period_start, p.period_end)
            BETWEEN l.quarter_min_days AND l.quarter_max_days
    QUALIFY row_number() OVER (
        PARTITION BY n.slug, n.concept
        ORDER BY abs(date_diff('day', p.period_end + INTERVAL 1 YEAR, n.period_end))
    ) = 1
)

SELECT
    a.slug, a.concept,
    CASE WHEN t.slug IS NULL THEN 'annual' ELSE 'ttm' END AS basis,
    coalesce(t.period_end, a.period_end) AS period_end,
    coalesce(t.prior_end, a.prior_end) AS prior_end,
    CASE WHEN t.slug IS NULL THEN a.value ELSE t.value END AS value,
    CASE WHEN t.slug IS NULL THEN a.prior_value ELSE t.prior_value END AS prior_value,
    q.period_end AS quarter_end,
    q.value AS quarter_value,
    q.prior_value AS prior_quarter_value
FROM annual AS a
LEFT JOIN trailing AS t USING (slug, concept)
LEFT JOIN quarters AS q USING (slug, concept)
