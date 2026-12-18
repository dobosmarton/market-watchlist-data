MODEL (
    name marts.trials,
    kind VIEW
);

-- The clinical trials each company leads, from ClinicalTrials.gov (raw_trials): one row per
-- version of a trial a refresh stored, with the version before it (prior_*, null for the first
-- one stored). latest marks a trial's newest version: where it stands now. A change is the
-- difference between a version and the one before; the signals read each such pair, so a
-- change stays an event on its day after later versions arrive.
SELECT
    t.slug,
    c.name,
    t.nct_id,
    t.title,
    t.phase,
    t.status,
    t.primary_completion,
    t.primary_completion_actual,
    t.completion,
    t.results_posted,
    t.last_update,
    lag(t.last_update) OVER (PARTITION BY t.slug, t.nct_id ORDER BY t.last_update)
        AS prior_update,
    lag(t.status) OVER (PARTITION BY t.slug, t.nct_id ORDER BY t.last_update) AS prior_status,
    lag(t.primary_completion) OVER (PARTITION BY t.slug, t.nct_id ORDER BY t.last_update)
        AS prior_primary_completion,
    lag(t.results_posted) OVER (PARTITION BY t.slug, t.nct_id ORDER BY t.last_update)
        AS prior_results_posted,
    row_number() OVER (PARTITION BY t.slug, t.nct_id ORDER BY t.last_update DESC) = 1 AS latest,
    'https://clinicaltrials.gov/study/' || t.nct_id AS url,
    t.source
FROM main.raw_trials AS t
JOIN main.companies AS c USING (slug)
