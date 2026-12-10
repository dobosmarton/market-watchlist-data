MODEL (
    name marts.balance_sheet,
    kind VIEW
);

-- Each company's cash, short-term investments and debt at each balance-sheet date, worked
-- out in one place:
-- basis 'annual' at the fiscal year ends of the annual reports (and typed years, as
-- marts.fin_annual_long chooses them), basis 'interim' at the period ends of 10-Qs and typed
-- interim periods. marts.fin_annual and marts.fin_ttm read it. It reads only the concepts it
-- works out (worked_out): other year-end figures (equity, total assets) go to fin_annual
-- directly, and a date that gives only those has no row here.
-- Debt counts every borrowing once, from whichever level the filing tags (concepts.py):
-- all borrowings (debt_total); long-term debt with its current portion (debt_long_term) plus
-- short-term borrowings; or the non-current part plus the current part, where the current
-- part is all current borrowings (debt_current_total) or the current portion of long-term
-- debt plus short-term borrowings. A short-term borrowing tagged with the same value as the
-- current portion is one item tagged twice and counts once.
-- Short-term investments are a filer's own line for them (the largest, concepts.LARGEST_WINS),
-- else its cash-and-short-term-investments line less its cash.
WITH worked_out AS (
    SELECT unnest([
        'cash', 'short_term_investments', 'cash_and_short_term_investments', 'debt_total',
        'debt_long_term', 'debt_noncurrent', 'debt_current_total', 'debt_current',
        'short_term_borrowings'
    ]) AS concept
),
annual AS (
    SELECT slug, period_end, 'annual' AS basis, concept, value
    FROM marts.fin_annual_long
    WHERE concept IN (SELECT concept FROM worked_out)
),
interim AS (
    -- one value per concept and date: best tag first, then the latest filing
    SELECT f.slug, f.period_end, 'interim' AS basis, m.concept, f.value
    FROM main.raw_facts AS f
    JOIN main.concept_map AS m ON m.tag = f.tag AND m.taxonomy IN (f.taxonomy, '*')
    JOIN main.companies AS c ON c.slug = f.slug
    WHERE (f.form LIKE '10-Q%' OR f.form = 'interim')
      AND f.period_start IS NULL
      AND m.concept IN (SELECT concept FROM worked_out)
      AND f.unit = c.reporting_ccy
    QUALIFY row_number() OVER (
        PARTITION BY f.slug, m.concept, f.period_end
        ORDER BY m.priority, f.filed DESC NULLS LAST, f.value DESC
    ) = 1
),
wide AS (
    SELECT
        slug,
        period_end,
        basis,
        max(value) FILTER (WHERE concept = 'cash') AS cash,
        max(value) FILTER (WHERE concept = 'short_term_investments') AS short_term_investments,
        max(value) FILTER (WHERE concept = 'cash_and_short_term_investments')
            AS cash_and_short_term_investments,
        max(value) FILTER (WHERE concept = 'debt_total') AS debt_total,
        max(value) FILTER (WHERE concept = 'debt_long_term') AS debt_long_term,
        max(value) FILTER (WHERE concept = 'debt_noncurrent') AS debt_noncurrent,
        max(value) FILTER (WHERE concept = 'debt_current_total') AS debt_current_total,
        max(value) FILTER (WHERE concept = 'debt_current') AS debt_current,
        max(value) FILTER (WHERE concept = 'short_term_borrowings') AS short_term_borrowings
    FROM (SELECT * FROM annual UNION ALL SELECT * FROM interim)
    GROUP BY slug, period_end, basis
),
levels AS (
    SELECT
        *,
        -- short-term borrowings that are not the current portion tagged a second time
        CASE WHEN short_term_borrowings = debt_current THEN NULL ELSE short_term_borrowings END
            AS other_short_term
    FROM wide
),
current_debt AS (
    SELECT
        *,
        coalesce(
            debt_current_total,
            debt_current + coalesce(other_short_term, 0),
            other_short_term
        ) AS all_current
    FROM levels
)
SELECT
    slug,
    period_end,
    basis,
    cash,
    coalesce(
        short_term_investments,
        CASE
            WHEN cash_and_short_term_investments > cash
                THEN cash_and_short_term_investments - cash
        END
    ) AS short_term_investments,
    debt_total,
    debt_noncurrent,
    debt_current,
    coalesce(
        debt_total,
        debt_long_term + coalesce(other_short_term, 0),
        debt_noncurrent + coalesce(all_current, 0),
        all_current
    ) AS debt
FROM current_debt
