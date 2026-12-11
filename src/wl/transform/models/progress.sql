MODEL (
    name marts.progress,
    kind VIEW
);

-- How far each company moved toward paying its own way in its latest fiscal year, against
-- the fiscal year before it: one row per company with two consecutive fiscal years on file,
-- its latest pair in marts.progress_history (where the columns are explained). The score's
-- progress part grades these for an emerging company (marts.measured_parts).
SELECT * EXCLUDE (period_end, latest)
FROM marts.progress_history
WHERE latest
