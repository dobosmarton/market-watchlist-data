MODEL (
    name marts.short_interest,
    kind VIEW
);

-- Shares sold short (Yahoo, US listings; the exchanges report them twice a month for a
-- settlement date), one row per company: the newest settlement, with the change in the
-- shares sold short against the settlement before it. pct_float is a % of the float and
-- days_to_cover the shares short over the average daily volume; a settlement Yahoo gave as
-- the month before's has its shares only. Never read by the decision score.
WITH paired AS (
    SELECT
        slug,
        settlement,
        shares_short,
        pct_float,
        days_to_cover,
        source,
        lag(settlement) OVER (PARTITION BY slug ORDER BY settlement) AS prior_settlement,
        lag(shares_short) OVER (PARTITION BY slug ORDER BY settlement) AS prior_shares_short
    FROM main.raw_short_interest
)
SELECT
    slug,
    settlement,
    shares_short,
    pct_float,
    days_to_cover,
    prior_settlement,
    prior_shares_short,
    (shares_short / nullif(prior_shares_short, 0) - 1) * 100 AS change_pct,
    source
FROM paired
QUALIFY row_number() OVER (PARTITION BY slug ORDER BY settlement DESC) = 1
