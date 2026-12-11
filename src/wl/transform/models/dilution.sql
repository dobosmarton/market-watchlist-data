MODEL (
    name marts.dilution,
    kind VIEW
);

-- How fast each company's share count grows: one row per company with a share count, its
-- latest in marts.dilution_history (where the columns are explained). The score's dilution
-- part grades growth_pct (marts.measured_parts); the signal reads growth_1y_pct.
SELECT * EXCLUDE (latest)
FROM marts.dilution_history
WHERE latest
