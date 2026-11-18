MODEL (
    name marts.calendar,
    kind VIEW
);

-- Dated events per company: results days, ex-dividend and dividend dates, and other dates
-- to watch.
-- source research: our notes (research/<slug>.yaml), often confirmed by the company.
-- source yahoo: Yahoo Finance's dates, estimates until the company confirms them; its past
-- results dates are the days each company reported. A Yahoo date gives way to one of the
-- same kind in our notes within `replaced_within_days` of it, so a confirmed date wins.
WITH limits AS (
    SELECT 45 AS replaced_within_days
),
events AS (
    SELECT e.*
    FROM main.raw_calendar AS e
    CROSS JOIN limits
    WHERE NOT (
        e.source = 'yahoo'
        AND EXISTS (
            SELECT 1
            FROM main.raw_calendar AS n
            WHERE n.slug = e.slug
                AND n.source = 'research'
                AND n.kind = e.kind
                AND abs(date_diff('day', n.date, e.date)) <= replaced_within_days
        )
    )
)
SELECT
    e.slug,
    c.name,
    e.date,
    e.kind,
    e.title,
    e.confirmed,
    e.source,
    e.url
FROM events AS e
JOIN main.companies AS c USING (slug)
