MODEL (
    name marts.score_fragility,
    kind VIEW
);

-- How far each part held a company's score up, one row per logged day, company and part
-- (score_log, score_part_log): the score as each refresh logged it, so today's after the
-- latest refresh, and the score on the day a verdict moved (marts.verdict_changes).
-- points: what the part adds to the score, points_per_step x its weight x its score over the
-- sum of that day's weights, as marts.scores adds them up. score_without: the score had the
-- part scored zero (the score less its points; its weight still counts). crosses: score and
-- score_without lie on different sides of the company's buy_from or sell_to, as marts.scores
-- gave them and the log keeps them, so the verdict's side of that line rests on this part.
-- It reads the score, not the verdict: a gate that holds a buy back is not part of it.
-- Read from the log, this is arithmetic over two small tables; over marts.score_parts and
-- marts.scores it would plan both of those views once more for every query.
WITH limits AS (
    SELECT 25.0 AS points_per_step  -- as in scores.sql
),

weighed AS (
    SELECT
        p.as_of, p.slug, p.part, p.weight, p.score AS part_score,
        l.points_per_step * p.weight * p.score
            / sum(p.weight) OVER (PARTITION BY p.as_of, p.slug) AS points
    FROM main.score_part_log AS p
    CROSS JOIN limits AS l
)

SELECT
    w.as_of, w.slug, w.part, w.weight, w.part_score, w.points,
    s.score, s.score - w.points AS score_without, s.verdict, s.buy_from, s.sell_to,
    (s.score >= s.buy_from) <> (s.score - w.points >= s.buy_from)
        OR (s.score <= s.sell_to) <> (s.score - w.points <= s.sell_to) AS crosses
FROM weighed AS w
JOIN main.score_log AS s USING (as_of, slug)
