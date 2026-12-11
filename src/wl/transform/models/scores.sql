MODEL (
    name marts.scores,
    kind VIEW
);

-- One decision score per company, 0 to 100 with 50 neutral: 50 + 25 x the weighted average
-- of its parts (marts.score_parts), on its ruleset's weights (marts.score_weights), the
-- weights of missing parts shared among the rest.
-- verdict: buy from buy_from, sell up to sell_to, hold between. An established company that
-- is not settled (marts.profile: a profit in each of its last three fiscal years) needs
-- unsettled_buy_from: the less certain its figures, the wider the margin a buy asks for, as
-- an analyst asks a deeper discount at higher uncertainty. Gates: buy needs a view our
-- research has formed, so an open or a weakened thesis never gets it (an open one that would
-- score buy says research first), and without the thesis and at least one valuation part
-- (history or peers) there is no verdict. coverage_pct is the share of the full weight the
-- parts present carry. action says the verdict in words for a company we hold and for one we
-- do not. buy_from and sell_to are the company's thresholds, logged with each score
-- (score_log).
WITH limits AS (
    SELECT
        50.0 AS neutral,          -- the score of a company whose parts average zero
        25.0 AS points_per_step,  -- score points per point of a part (parts run -2 to +2)
        65.0 AS buy_from,
        75.0 AS unsettled_buy_from,
        35.0 AS sell_to
),

summed AS (
    SELECT
        slug,
        sum(weight * score) / sum(weight) AS average,
        sum(weight) * 100 AS coverage_pct,
        bool_or(part = 'thesis') AS has_thesis,
        bool_or(part IN ('history', 'peers')) AS has_valuation,
        string_agg(part, ', ' ORDER BY weight DESC, part) AS parts,
        any_value(ruleset) AS ruleset
    FROM marts.score_parts
    GROUP BY slug
),

scored AS (
    SELECT
        s.*,
        l.neutral + l.points_per_step * s.average AS score,
        r.view,
        s.slug IN (SELECT slug FROM marts.positions) AS held,
        CASE WHEN s.ruleset = 'established' AND NOT coalesce(p.settled, FALSE)
            THEN l.unsettled_buy_from ELSE l.buy_from
        END AS buy_from
    FROM summed AS s
    CROSS JOIN limits AS l
    LEFT JOIN marts.research AS r USING (slug)
    LEFT JOIN marts.profile AS p USING (slug)
),

gated AS (
    SELECT
        s.*,
        CASE
            WHEN NOT (s.has_thesis AND s.has_valuation)
                THEN 'needs the thesis and at least one valuation part'
            WHEN s.score >= s.buy_from AND s.view = 'weakened'
                THEN 'a weakened thesis cannot score buy'
            WHEN s.score >= s.buy_from AND s.view = 'open'
                THEN 'an open thesis cannot score buy: no research round has formed our view'
            WHEN s.score >= l.buy_from AND s.score < s.buy_from
                THEN printf('a company without a profit in each of its last three fiscal '
                    || 'years needs %.0f for buy', s.buy_from)
        END AS gate,
        s.has_thesis AND s.has_valuation AND s.score >= s.buy_from AND s.view = 'open'
            AS research_first
    FROM scored AS s
    CROSS JOIN limits AS l
),

judged AS (
    SELECT
        g.*,
        CASE
            WHEN NOT (g.has_thesis AND g.has_valuation) THEN NULL
            WHEN g.gate IS NOT NULL THEN 'hold'
            WHEN g.score >= g.buy_from THEN 'buy'
            WHEN g.score <= l.sell_to THEN 'sell'
            ELSE 'hold'
        END AS verdict
    FROM gated AS g
    CROSS JOIN limits AS l
),

-- the two parts that move the score most, in words
reasons AS (
    SELECT slug, string_agg(reason, ' ' ORDER BY abs(weight * score) DESC, part) AS reasons
    FROM (
        SELECT
            *,
            row_number() OVER (PARTITION BY slug ORDER BY abs(weight * score) DESC, part) AS n
        FROM marts.score_parts
    )
    WHERE n <= 2
    GROUP BY slug
)

SELECT
    j.slug, c.name, j.score, j.verdict, j.gate, j.coverage_pct, j.parts, j.ruleset, j.held,
    j.view,
    CASE
        WHEN j.research_first THEN 'research first'
        ELSE CASE j.verdict
            WHEN 'buy' THEN CASE WHEN j.held THEN 'consider adding' ELSE 'consider buying' END
            WHEN 'sell' THEN CASE WHEN j.held THEN 'consider selling' ELSE 'avoid' END
            WHEN 'hold' THEN CASE WHEN j.held THEN 'hold' ELSE 'not buying now' END
            ELSE 'no verdict yet'
        END
    END AS action,
    r.reasons,
    (SELECT max(date) FROM main.raw_prices) AS as_of,
    j.buy_from,
    l.sell_to
FROM judged AS j
CROSS JOIN limits AS l
JOIN main.companies AS c USING (slug)
LEFT JOIN reasons AS r USING (slug)
