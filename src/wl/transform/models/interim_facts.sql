MODEL (
    name marts.interim_facts,
    kind VIEW
);

-- A company's own interim figures, mapped to concepts: one row per company, concept and
-- period, from its 10-Qs or the interim periods typed in financials/<slug>.yaml (form
-- interim), in the reporting currency; the best tag first, then the latest filing. Flows run
-- from the fiscal year's start (year to date), and a 10-Q also gives the quarter alone and
-- both a year earlier. A data source's quarters are never here (marts.interim_ttm).
SELECT f.slug, m.concept, m.kind, f.period_start, f.period_end, f.value
FROM main.raw_facts AS f
JOIN main.concept_map AS m ON m.tag = f.tag AND m.taxonomy IN (f.taxonomy, '*')
JOIN main.companies AS c ON c.slug = f.slug
WHERE (f.form LIKE '10-Q%' OR f.form = 'interim')
    AND m.kind IN ('flow', 'instant')  -- a cover page's count has no period
    AND f.unit IN (c.reporting_ccy, 'shares', c.reporting_ccy || '/shares')
QUALIFY row_number() OVER (
    PARTITION BY f.slug, m.concept, f.period_start, f.period_end
    ORDER BY m.priority, f.filed DESC NULLS LAST, f.value DESC
) = 1
