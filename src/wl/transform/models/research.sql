MODEL (
    name marts.research,
    kind VIEW
);

-- One row per company with a research file (research/<slug>.yaml): the thesis, our current
-- view, what it rests on and how many checks are still open.
-- view: the latest review that strengthened, weakened or mixed the thesis, carried through
-- the rounds that left it unchanged; 'open' until a review moves it.
-- view_grounds: the grounds that review names, in words: the checks it cites with how each
-- turned out, failed first and passed last ('2 checks judged (q3-orders failed,
-- cash-conversion partly)'), the event ('an event: Order guide cut'), or both joined with
-- '; and '.
WITH moved AS (
    SELECT slug, arg_max(change, date) AS view, max(date) AS view_since
    FROM main.raw_reviews
    WHERE change IN ('strengthened', 'weakened', 'mixed')
    GROUP BY slug
),
cited AS (
    SELECT
        m.slug,
        count(*) AS checks,
        string_agg(k.id || ' ' || k.status, ', ' ORDER BY k.status, k.id) AS results
    FROM moved AS m
    JOIN main.raw_review_grounds AS g ON g.slug = m.slug AND g.date = m.view_since
    JOIN main.raw_checks AS k ON k.slug = g.slug AND k.id = g.check_id
    GROUP BY m.slug
),
grounds AS (
    SELECT
        m.slug,
        CASE WHEN c.checks IS NULL THEN ''
            ELSE printf('%d %s judged (%s)', c.checks,
                CASE WHEN c.checks = 1 THEN 'check' ELSE 'checks' END, c.results)
        END
        || CASE WHEN c.checks IS NOT NULL AND r.grounds_event IS NOT NULL THEN '; and '
            ELSE '' END
        || CASE WHEN r.grounds_event IS NULL THEN '' ELSE 'an event: ' || r.grounds_event END
            AS text
    FROM moved AS m
    JOIN main.raw_reviews AS r ON r.slug = m.slug AND r.date = m.view_since
    LEFT JOIN cited AS c ON c.slug = m.slug
),
reviewed AS (
    SELECT
        slug,
        count(*) AS reviews,
        max(date) AS last_review,
        arg_max(change, date) AS last_change,
        arg_max(note, date) AS last_note
    FROM main.raw_reviews
    GROUP BY slug
),
checks AS (
    SELECT
        slug,
        count(*) FILTER (WHERE status = 'open') AS open_checks,
        min(due) FILTER (WHERE status = 'open') AS next_check_due
    FROM main.raw_checks
    GROUP BY slug
)
SELECT
    t.slug,
    c.name,
    t.thesis,
    coalesce(m.view, 'open') AS view,
    m.view_since,
    nullif(g.text, '') AS view_grounds,
    coalesce(r.reviews, 0) AS reviews,
    r.last_review,
    r.last_change,
    r.last_note,
    coalesce(k.open_checks, 0) AS open_checks,
    k.next_check_due
FROM main.raw_theses AS t
JOIN main.companies AS c USING (slug)
LEFT JOIN moved AS m USING (slug)
LEFT JOIN grounds AS g USING (slug)
LEFT JOIN reviewed AS r USING (slug)
LEFT JOIN checks AS k USING (slug)
