MODEL (
    name marts.surprises,
    kind VIEW
);

-- Each reported quarter's earnings per share against the analysts' consensus before it
-- (Yahoo), one row per company and quarter end. surprise_pct: how far the actual came in
-- above (+) or below the estimate, in %. results_date is the day the quarter's results came
-- out: the results day in marts.calendar nearest after the quarter's end, within
-- `results_within_days` of it (a later one is the next quarter's) and no later than the
-- surprise was fetched; null when the calendar has none.
-- Never read by the decision score.
WITH limits AS (
    SELECT 100 AS results_within_days
)
SELECT
    s.slug,
    s.period_end,
    (
        SELECT min(c.date)
        FROM marts.calendar AS c
        WHERE c.slug = s.slug
            AND c.kind = 'results'
            AND c.date > s.period_end
            AND date_diff('day', s.period_end, c.date) <= l.results_within_days
            AND c.date <= s.fetched_at::DATE
    ) AS results_date,
    s.eps_actual,
    s.eps_estimate,
    s.surprise_pct,
    s.source
FROM main.raw_surprises AS s
CROSS JOIN limits AS l
