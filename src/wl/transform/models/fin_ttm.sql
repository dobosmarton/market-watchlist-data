MODEL (
    name marts.fin_ttm,
    kind VIEW
);

-- One row per company: trailing twelve months where interim figures allow it, otherwise the
-- latest fiscal year (basis = 'annual').
-- Filed 10-Qs or typed interim periods: last fiscal year + this year to date - the same
-- period a year earlier. A company with neither takes the trusted lines of a data source's
-- last four quarters (marts.interim_ttm: revenue, operating income, net income, D&A); the
-- two never mix.
-- A flow with no trailing figure keeps its annual value; ttm_figures lists the ones that are
-- trailing, and ttm_source says where they come from (null when none is). The margin, EBITDA
-- and free cash flow are trailing only when all their parts are, else the fiscal year's.
-- EBITDA adds write-downs back and leaves typed one-off gains out (marts.fin_annual); interim
-- write-downs are detected, never summed, so EBITDA is trailing only when the fiscal year
-- needed neither and the year to date has no write-down.
-- The balance sheet and the diluted share count come from the latest interim period,
-- falling back to the annual report; balance_sheet_end is the date the cash is from.
-- market_cap_shares is the count a market cap multiplies the price by: the newest period's
-- weighted basic shares (diluted where no basic count is filed), raised to the count on a
-- filing's cover page when that page is no older than the period and gives more. Basic,
-- since the diluted count can add the shares of convertible notes that the enterprise value
-- already counts as debt; weighted, since it holds pre-funded warrants (shares in all but
-- name), which a count of shares outstanding leaves out; the cover page, since shares issued
-- after the period are in no average yet.
WITH latest_fy AS (
    SELECT * FROM marts.fin_annual
    QUALIFY row_number() OVER (PARTITION BY slug ORDER BY period_end DESC) = 1
),
quarterly AS (
    -- mapped interim values (10-Qs, or typed in financials/<slug>.yaml), one per concept and
    -- period: best tag first, then the latest filing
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
),
ytd AS (
    -- this fiscal year to date: flows that start right after the latest fiscal year end
    SELECT q.*, date_diff('day', q.period_start, q.period_end) AS days
    FROM quarterly AS q
    JOIN latest_fy AS y USING (slug)
    WHERE q.kind = 'flow'
      AND q.period_start BETWEEN y.period_end AND y.period_end + INTERVAL 7 DAY
    QUALIFY q.period_end = max(q.period_end) OVER (PARTITION BY q.slug)
),
prior_ytd AS (
    -- the same span a year earlier (filed as a comparative), matched within ten days
    SELECT t.slug, t.concept, p.value
    FROM ytd AS t
    JOIN quarterly AS p
      ON p.slug = t.slug AND p.concept = t.concept AND p.kind = 'flow'
     AND abs(date_diff('day', p.period_end + INTERVAL 1 YEAR, t.period_end)) <= 10
     AND abs(date_diff('day', p.period_start, p.period_end) - t.days) <= 10
    QUALIFY row_number() OVER (
        PARTITION BY t.slug, t.concept
        ORDER BY abs(date_diff('day', p.period_end + INTERVAL 1 YEAR, t.period_end))
    ) = 1
),
ytd_change AS (
    -- each flow's change on the same period a year earlier
    SELECT
        t.slug,
        max(t.period_end) AS ytd_end,
        max(t.value - p.value) FILTER (WHERE t.concept = 'revenue') AS revenue,
        max(t.value - p.value) FILTER (WHERE t.concept = 'op_income') AS op_income,
        max(t.value - p.value) FILTER (WHERE t.concept = 'net_income') AS net_income,
        max(t.value - p.value) FILTER (WHERE t.concept = 'cfo') AS cfo,
        max(t.value - p.value) FILTER (WHERE t.concept = 'capex') AS capex,
        max(t.value - p.value) FILTER (WHERE t.concept = 'dna') AS dna_reported,
        max(t.value - p.value) FILTER (WHERE t.concept = 'dep_ppe') AS dep_ppe,
        max(t.value - p.value) FILTER (WHERE t.concept = 'dep_rou') AS dep_rou,
        max(t.value - p.value) FILTER (WHERE t.concept = 'amort') AS amort
    FROM ytd AS t
    JOIN prior_ytd AS p USING (slug, concept)
    GROUP BY t.slug
),
ytd_write_downs AS (
    -- companies with a write-down in this fiscal year's interim reports
    SELECT DISTINCT slug
    FROM ytd
    WHERE value <> 0
      AND concept IN (
          'impairment_net', 'impairment', 'impairment_intangible', 'impairment_tangible'
      )
),
ytd_wide AS (
    -- some filers tag depreciation and amortisation only as separate lines (as in fin_annual)
    SELECT
        * EXCLUDE (dna_reported, dep_ppe, dep_rou, amort),
        coalesce(dna_reported, dep_ppe + coalesce(dep_rou, 0) + coalesce(amort, 0)) AS dna
    FROM ytd_change
),
newest_quarter AS (
    SELECT q.slug, max(q.period_end) AS period_end
    FROM quarterly AS q
    JOIN latest_fy AS y USING (slug)
    WHERE q.period_end > y.period_end
    GROUP BY q.slug
),
quarter_shares AS (
    -- the quarter's weighted shares at the newest interim period end (the quarter alone, not
    -- the year to date)
    SELECT
        q.slug,
        max(q.value) FILTER (WHERE q.concept = 'shares_diluted') AS shares_diluted,
        max(q.value) FILTER (WHERE q.concept = 'shares_basic') AS shares_basic
    FROM quarterly AS q
    JOIN newest_quarter AS n ON n.slug = q.slug AND n.period_end = q.period_end
    WHERE date_diff('day', q.period_start, q.period_end) BETWEEN 80 AND 100
    GROUP BY q.slug
),
quarter_end AS (
    -- the balance sheet (marts.balance_sheet) and the shares at the newest interim period end
    SELECT
        n.slug, n.period_end, b.cash, b.short_term_investments, b.debt, s.shares_diluted,
        s.shares_basic
    FROM newest_quarter AS n
    LEFT JOIN marts.balance_sheet AS b
        ON b.slug = n.slug AND b.period_end = n.period_end AND b.basis = 'interim'
    LEFT JOIN quarter_shares AS s USING (slug)
),
period_shares AS (
    -- the weighted shares of the newest period that gives them: its quarter, else its year
    SELECT
        y.slug,
        coalesce(q.period_end, y.period_end) AS period_end,
        CASE
            WHEN q.slug IS NOT NULL THEN coalesce(q.shares_basic, q.shares_diluted)
            ELSE coalesce(y.shares_basic, y.shares_diluted)
        END AS shares
    FROM latest_fy AS y
    LEFT JOIN quarter_end AS q
        ON q.slug = y.slug AND (q.shares_basic IS NOT NULL OR q.shares_diluted IS NOT NULL)
),
cover_shares AS (
    -- the newest count of shares outstanding on a filing's cover page, as of that page's date;
    -- of two filings with the same date, the later one
    SELECT f.slug, f.value AS shares, f.period_end AS as_of
    FROM main.raw_facts AS f
    JOIN main.concept_map AS m ON m.tag = f.tag AND m.taxonomy IN (f.taxonomy, '*')
    WHERE m.kind = 'cover' AND f.unit = 'shares'
    QUALIFY row_number() OVER (
        PARTITION BY f.slug ORDER BY f.period_end DESC, f.filed DESC NULLS LAST
    ) = 1
),
market_cap_shares AS (
    SELECT
        p.slug,
        greatest(p.shares, CASE WHEN c.as_of >= p.period_end THEN c.shares END) AS shares
    FROM period_shares AS p
    LEFT JOIN cover_shares AS c USING (slug)
),
sourced_lines AS (
    -- a data source's trusted trailing lines, only for companies that file no interim reports
    -- we read; where two lines give the same figure, the one closest to the filed year
    SELECT * FROM marts.interim_ttm
    WHERE trusted AND slug NOT IN (SELECT slug FROM quarterly)
    QUALIFY row_number() OVER (PARTITION BY slug, concept ORDER BY abs(gap_pct), tag) = 1
),
sourced AS (
    SELECT
        slug,
        any_value(source) AS source,
        max(period_end) AS period_end,
        max(value) FILTER (WHERE concept = 'revenue') AS revenue,
        max(value) FILTER (WHERE concept = 'op_income') AS op_income,
        max(value) FILTER (WHERE concept = 'net_income') AS net_income,
        max(value) FILTER (WHERE concept = 'dna') AS dna
    FROM sourced_lines
    GROUP BY slug
),
trailing_flows AS (
    -- each flow over the trailing twelve months, null where only the fiscal year is known
    SELECT
        y.slug,
        coalesce(w.ytd_end, i.period_end) AS ttm_end,
        i.source,
        coalesce(y.revenue + w.revenue, i.revenue) AS revenue,
        coalesce(y.op_income + w.op_income, i.op_income) AS op_income,
        coalesce(y.net_income + w.net_income, i.net_income) AS net_income,
        y.cfo + w.cfo AS cfo,
        y.capex + w.capex AS capex,
        coalesce(y.dna + w.dna, i.dna) AS dna,
        coalesce(y.write_downs, 0) = 0 AND coalesce(y.one_off_gains, 0) = 0 AND d.slug IS NULL
            AS without_adjustments
    FROM latest_fy AS y
    LEFT JOIN ytd_wide AS w USING (slug)
    LEFT JOIN sourced AS i USING (slug)
    LEFT JOIN ytd_write_downs AS d USING (slug)
),
trailing AS (
    -- EBITDA from trailing parts only, and only when nothing needs adjusting
    SELECT
        * EXCLUDE (without_adjustments),
        CASE WHEN without_adjustments THEN op_income + dna END AS ebitda
    FROM trailing_flows
),
combined AS (
    SELECT
        y.slug,
        y.ccy,
        y.period_end AS fiscal_year_end,
        t.ttm_end,
        -- trailing when revenue is; a company without revenue, when its net income is
        t.revenue IS NOT NULL OR (y.revenue IS NULL AND t.net_income IS NOT NULL)
            AS is_ttm,
        coalesce(t.revenue, y.revenue) AS revenue,
        coalesce(t.op_income, y.op_income) AS op_income,
        coalesce(t.net_income, y.net_income) AS net_income,
        coalesce(t.cfo, y.cfo) AS cfo,
        coalesce(t.capex, y.capex) AS capex,
        coalesce(t.dna, y.dna) AS dna,
        coalesce(b.cash, y.cash) AS cash,
        -- from the same balance sheet as cash
        CASE
            WHEN b.cash IS NOT NULL THEN b.short_term_investments ELSE y.short_term_investments
        END AS short_term_investments,
        CASE WHEN b.cash IS NOT NULL THEN b.period_end ELSE y.period_end END AS balance_sheet_end,
        coalesce(b.debt, y.debt) AS debt,
        coalesce(b.shares_diluted, y.shares_diluted) AS shares_diluted,
        m.shares AS market_cap_shares,
        -- a figure worked out from two others never mixes periods: all its parts trailing, or
        -- the fiscal year's figure
        CASE
            WHEN t.revenue IS NOT NULL AND t.op_income IS NOT NULL
                THEN t.op_income / nullif(t.revenue, 0) * 100
            ELSE y.op_margin_pct
        END AS op_margin_pct,
        CASE WHEN t.cfo IS NOT NULL AND t.capex IS NOT NULL THEN t.cfo - t.capex ELSE y.fcf END
            AS fcf,
        coalesce(t.ebitda, y.ebitda) AS ebitda,
        coalesce(t.source, 'filed') AS ttm_source,
        list_filter([
            CASE WHEN t.revenue IS NOT NULL THEN 'revenue' END,
            CASE WHEN t.op_income IS NOT NULL THEN 'op_income' END,
            CASE WHEN t.net_income IS NOT NULL THEN 'net_income' END,
            CASE WHEN t.cfo IS NOT NULL THEN 'cfo' END,
            CASE WHEN t.capex IS NOT NULL THEN 'capex' END,
            CASE WHEN t.dna IS NOT NULL THEN 'dna' END,
            CASE WHEN t.revenue IS NOT NULL AND t.op_income IS NOT NULL THEN 'op_margin_pct' END,
            CASE WHEN t.cfo IS NOT NULL AND t.capex IS NOT NULL THEN 'fcf' END,
            CASE WHEN t.ebitda IS NOT NULL THEN 'ebitda' END
        ], lambda figure: figure IS NOT NULL) AS ttm_figures
    FROM latest_fy AS y
    LEFT JOIN trailing AS t USING (slug)
    LEFT JOIN quarter_end AS b USING (slug)
    LEFT JOIN market_cap_shares AS m USING (slug)
)
SELECT
    slug,
    CASE WHEN is_ttm THEN 'ttm' ELSE 'annual' END AS basis,
    CASE WHEN is_ttm THEN ttm_end ELSE fiscal_year_end END AS period_end,
    fiscal_year_end,
    ccy,
    revenue,
    op_income,
    net_income,
    cfo,
    capex,
    dna,
    cash,
    short_term_investments,
    balance_sheet_end,
    debt,
    shares_diluted,
    market_cap_shares,
    op_margin_pct,
    fcf,
    ebitda,
    CASE WHEN len(ttm_figures) > 0 THEN ttm_source END AS ttm_source,
    ttm_figures
FROM combined
