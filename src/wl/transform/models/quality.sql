MODEL (
    name marts.quality,
    kind VIEW
);

-- How good each company's business is, from its own annual figures: one row per company with
-- a fiscal year, its latest in marts.quality_history (where the columns are explained). The
-- score's quality part grades these on fixed thresholds (marts.measured_parts).
SELECT * EXCLUDE (latest)
FROM marts.quality_history
WHERE latest
