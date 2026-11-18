MODEL (
    name marts.research,
    kind VIEW
);

-- One row per company with a research file (research/<slug>.yaml): the thesis, our current
-- view and how many checks are still open.
-- view: the latest review that strengthened, weakened or mixed the thesis, carried through
-- the rounds that left it unchanged; 'open' until a review moves it.
WITH moved AS (
    SELECT slug, arg_max(change, date) AS view, max(date) AS view_since
    FROM main.raw_reviews
    WHERE change IN ('strengthened', 'weakened', 'mixed')
    GROUP BY slug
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
    coalesce(r.reviews, 0) AS reviews,
    r.last_review,
    r.last_change,
    r.last_note,
    coalesce(k.open_checks, 0) AS open_checks,
    k.next_check_due
FROM main.raw_theses AS t
JOIN main.companies AS c USING (slug)
LEFT JOIN moved AS m USING (slug)
LEFT JOIN reviewed AS r USING (slug)
LEFT JOIN checks AS k USING (slug)
