MODEL (
    name marts.estimates,
    kind VIEW
);

-- Analysts' consensus (Yahoo) per company, measure (eps, revenue) and period, from the
-- company's newest snapshot. Yahoo's periods: 0q this quarter, +1q the next, 0y this fiscal
-- year, +1y the next; amounts in the source's currency (ccy), revenue in full units.
-- raw_estimates keeps a snapshot per fetch day, so a revision is our own difference: against
-- the newest snapshot at least `revision_days` older (revision_since). Yahoo's labels roll
-- at each period end, so two snapshots are compared only when they describe the same
-- period, told by their year_ago figure. +1y's year_ago is that day's 0y estimate and moves
-- with it, so for +1y the 0y row's year_ago tells the fiscal year instead.
-- Never read by the decision score.
WITH limits AS (
    SELECT 30 AS revision_days
),
keyed AS (
    SELECT
        e.*,
        CASE WHEN e.period = '+1y' THEN y.year_ago ELSE e.year_ago END AS period_key
    FROM main.raw_estimates AS e
    LEFT JOIN main.raw_estimates AS y
        ON y.slug = e.slug AND y.measure = e.measure AND y.as_of = e.as_of AND y.period = '0y'
),
newest AS (
    SELECT slug, max(as_of) AS as_of FROM main.raw_estimates GROUP BY slug
),
latest AS (
    SELECT k.* FROM keyed AS k JOIN newest AS n USING (slug, as_of)
),
-- per latest row, the newest snapshot of the same measure and period a month or more older
base AS (
    SELECT l.slug, l.measure, l.period, max(k.as_of) AS as_of
    FROM latest AS l
    CROSS JOIN limits
    JOIN keyed AS k
        ON k.slug = l.slug AND k.measure = l.measure AND k.period = l.period
        AND date_diff('day', k.as_of, l.as_of) >= revision_days
    GROUP BY l.slug, l.measure, l.period
),
compared AS (
    SELECT
        l.*,
        p.as_of AS prior_as_of,
        p.avg AS prior_avg,
        coalesce(p.period_key = l.period_key, FALSE) AS same_period
    FROM latest AS l
    LEFT JOIN base AS b USING (slug, measure, period)
    LEFT JOIN keyed AS p
        ON p.slug = b.slug AND p.measure = b.measure AND p.period = b.period AND p.as_of = b.as_of
)
SELECT
    slug,
    as_of,
    measure,
    period,
    avg,
    low,
    high,
    analysts,
    year_ago,
    (avg - year_ago) / nullif(abs(year_ago), 0) * 100 AS growth_pct,
    ccy,
    CASE WHEN same_period THEN prior_as_of END AS revision_since,
    CASE WHEN same_period THEN prior_avg END AS revision_from,
    CASE WHEN same_period THEN (avg - prior_avg) / nullif(abs(prior_avg), 0) * 100 END
        AS revision_pct,
    source
FROM compared
