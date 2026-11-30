MODEL (
    name marts.return_horizons,
    kind VIEW
);

-- How far ahead the track record measures returns, in months.
SELECT * FROM (VALUES (3), (6), (12)) AS t(horizon)
