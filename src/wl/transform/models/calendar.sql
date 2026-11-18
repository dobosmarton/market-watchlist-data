MODEL (
    name marts.calendar,
    kind VIEW
);

-- Dated events per company: results days, ex-dividend and dividend dates.
-- source yahoo: Yahoo Finance's dates, estimates until the company confirms them; its past
-- results dates are the days each company reported.
SELECT
    e.slug,
    c.name,
    e.date,
    e.kind,
    e.title,
    e.confirmed,
    e.source,
    e.url
FROM main.raw_calendar AS e
JOIN main.companies AS c USING (slug)
