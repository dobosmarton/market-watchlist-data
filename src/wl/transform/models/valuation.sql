MODEL (
    name marts.valuation,
    kind VIEW
);

-- Valuation on trailing-twelve-month figures where interim figures allow it, else the latest
-- fiscal year (marts.fin_ttm, see its basis, ttm_source and ttm_figures columns). Market cap
-- multiplies the price, converted to the reporting currency with ECB rates (EUR cross), by
-- marts.fin_ttm's market_cap_shares; market_cap_eur puts every company in EUR so sizes
-- compare across currencies.
-- Companies without borrowings usually tag no debt at all, so missing debt counts as zero once
-- cash is reported; debt_reported keeps that visible. Without cash there is no net debt or EV.
-- Net debt takes off short-term investments as it does cash (marts.balance_sheet).
WITH priced AS (
    SELECT
        c.slug, c.name, c.grp, c.quote_ccy, c.reporting_ccy,
        s.price, s.price_date, s.wk52_low, s.wk52_high,
        -- price converted from quote to reporting currency: price * EUR->rep / EUR->quote
        s.price * fr.eur_rate / fq.eur_rate AS price_rep,
        s.price / fq.eur_rate AS price_eur,
        y.basis, y.period_end AS fin_period_end, y.ttm_source,
        y.revenue, y.op_income, y.net_income, y.fcf, y.ebitda,
        y.cash, y.short_term_investments, y.debt, y.shares_diluted, y.market_cap_shares,
        y.op_margin_pct,
        y.debt IS NOT NULL AS debt_reported,
        coalesce(y.debt, 0) - y.cash - coalesce(y.short_term_investments, 0) AS net_debt
    FROM main.companies AS c
    LEFT JOIN marts.price_stats AS s USING (slug)
    LEFT JOIN marts.fin_ttm AS y USING (slug)
    LEFT JOIN marts.fx_latest AS fq ON fq.quote = c.quote_ccy
    LEFT JOIN marts.fx_latest AS fr ON fr.quote = c.reporting_ccy
),

capped AS (
    SELECT
        *,
        price_rep * market_cap_shares AS market_cap,
        price * market_cap_shares AS market_cap_quote,
        price_eur * market_cap_shares AS market_cap_eur
    FROM priced
)

SELECT
    *,
    market_cap + net_debt AS enterprise_value,
    market_cap / nullif(net_income, 0) AS pe_ttm,
    (market_cap + net_debt) / nullif(ebitda, 0) AS ev_ebitda,
    fcf / nullif(market_cap, 0) * 100 AS fcf_yield_pct,
    -- only for positive EBITDA: below zero it flips the sign, so net debt would read as net cash
    CASE WHEN ebitda > 0 THEN net_debt / ebitda END AS net_debt_ebitda,
    (price - wk52_low) / nullif(wk52_high - wk52_low, 0) * 100 AS wk52_pos
FROM capped
