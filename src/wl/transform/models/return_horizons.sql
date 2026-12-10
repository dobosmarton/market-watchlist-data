MODEL (
    name marts.return_horizons,
    kind VIEW
);

-- How far ahead the track record measures returns, in months. The positions are meant to be
-- held for years, and a valuation part can take two or three years to show: the long
-- horizons say whether it did.
SELECT * FROM (VALUES (3), (6), (12), (24), (36)) AS t(horizon)
