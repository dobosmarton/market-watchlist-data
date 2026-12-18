MODEL (
    name marts.verdict_changes,
    kind VIEW
);

-- One row per company and logged day whose verdict differs from that of the day logged before
-- it (score_log), where both days have a verdict: a verdict that crossed a line, such as hold
-- to buy or sell to hold. It is read from the log, never stored. The company's latest crossing
-- stands as a challenge_due signal until a bear-case review in its research file
-- (raw_challenges) is dated on or after it.
-- moved_part and moved_points: the part that moved the score most between the two days, and
-- by how many score points (signed), from each part's points on each day
-- (marts.score_fragility); a part absent on one of the two days counts 0 that day.
WITH logged AS (
    SELECT
        slug, as_of, score, verdict,
        lag(as_of) OVER w AS before_as_of,
        lag(score) OVER w AS before_score,
        lag(verdict) OVER w AS before_verdict
    FROM main.score_log
    WINDOW w AS (PARTITION BY slug ORDER BY as_of)
),

crossings AS (
    SELECT *
    FROM logged
    WHERE verdict IS NOT NULL AND before_verdict IS NOT NULL AND verdict <> before_verdict
),

-- each part's points on the day of the crossing less its points on the day before
moves AS (
    SELECT
        c.slug, c.as_of, f.part,
        sum(CASE WHEN f.as_of = c.as_of THEN f.points ELSE -f.points END) AS points
    FROM crossings AS c
    JOIN marts.score_fragility AS f ON f.slug = c.slug AND f.as_of IN (c.as_of, c.before_as_of)
    GROUP BY c.slug, c.as_of, f.part
),

largest AS (
    SELECT slug, as_of, part AS moved_part, points AS moved_points
    FROM moves
    QUALIFY row_number() OVER (PARTITION BY slug, as_of ORDER BY abs(points) DESC, part) = 1
)

SELECT
    c.slug, c.as_of, c.before_as_of, c.before_verdict, c.verdict, c.before_score, c.score,
    m.moved_part, m.moved_points
FROM crossings AS c
LEFT JOIN largest AS m USING (slug, as_of)
