"""DuckDB / DuckLake storage. Raw tables are written by sources; marts are views on top.

The ``marts`` schema is built by SQLMesh (``wl.marts.build_marts``) from ``wl/transform``.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Self, cast

import duckdb

from wl.concepts import concept_rows
from wl.models import RESEARCH

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Sequence
    from datetime import date
    from types import TracebackType

    from pydantic import BaseModel

    from wl.config import Company
    from wl.models import (
        CalendarEvent,
        Consensus,
        Fact,
        Filing,
        FxRate,
        IndustryBenchmark,
        IndustryFile,
        InsiderTrade,
        Ledger,
        ListingFigures,
        MarketClose,
        PriceBar,
        PriceHistory,
        ResearchNote,
        SeriesClose,
        ShortInterest,
        StatementFigure,
        Trial,
    )
    from wl.settings import Settings

type Row = dict[str, object]

_SCHEMA = """
CREATE SCHEMA IF NOT EXISTS marts;  -- filled by SQLMesh; created here for the search path
CREATE TABLE IF NOT EXISTS raw_fx (
    date DATE NOT NULL, base VARCHAR NOT NULL, quote VARCHAR NOT NULL,
    rate DOUBLE NOT NULL, source VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (date, base, quote)
);
CREATE TABLE IF NOT EXISTS raw_prices (
    slug VARCHAR NOT NULL, date DATE NOT NULL,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE NOT NULL, volume DOUBLE,
    ccy VARCHAR NOT NULL, source VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, date)
);
CREATE TABLE IF NOT EXISTS raw_prices_monthly (
    slug VARCHAR NOT NULL, date DATE NOT NULL, close DOUBLE NOT NULL, adj_close DOUBLE,
    ccy VARCHAR NOT NULL, source VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, date)
);
CREATE TABLE IF NOT EXISTS raw_market_closes (
    symbol VARCHAR NOT NULL, kind VARCHAR NOT NULL, date DATE NOT NULL,
    adj_close DOUBLE NOT NULL, ccy VARCHAR NOT NULL, source VARCHAR NOT NULL,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (symbol, date)
);
CREATE TABLE IF NOT EXISTS raw_splits (
    slug VARCHAR NOT NULL, date DATE NOT NULL, ratio DOUBLE NOT NULL, source VARCHAR NOT NULL,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, date)
);
CREATE TABLE IF NOT EXISTS raw_facts (
    slug VARCHAR NOT NULL, taxonomy VARCHAR NOT NULL, tag VARCHAR NOT NULL, unit VARCHAR NOT NULL,
    period_start DATE, period_end DATE NOT NULL, value DOUBLE NOT NULL,
    fiscal_year INTEGER, fiscal_period VARCHAR, form VARCHAR, filed DATE, accession VARCHAR,
    source VARCHAR NOT NULL, source_url VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS raw_filings (
    slug VARCHAR NOT NULL, source VARCHAR NOT NULL, id VARCHAR NOT NULL, date DATE NOT NULL,
    form VARCHAR NOT NULL, items VARCHAR, period DATE, title VARCHAR NOT NULL,
    url VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, source, id)
);
CREATE TABLE IF NOT EXISTS raw_insider_trades (
    slug VARCHAR NOT NULL, source VARCHAR NOT NULL, id VARCHAR NOT NULL, line INTEGER NOT NULL,
    filed DATE NOT NULL, trade_date DATE NOT NULL, person VARCHAR NOT NULL,
    role VARCHAR NOT NULL, code VARCHAR NOT NULL, acquired BOOLEAN NOT NULL,
    shares DOUBLE NOT NULL, price DOUBLE, ccy VARCHAR NOT NULL, owned_after DOUBLE,
    planned BOOLEAN NOT NULL, derivative BOOLEAN NOT NULL, amendment BOOLEAN NOT NULL,
    security VARCHAR NOT NULL, url VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, source, id, line)
);
CREATE TABLE IF NOT EXISTS raw_calendar (
    slug VARCHAR NOT NULL, source VARCHAR NOT NULL, kind VARCHAR NOT NULL, date DATE NOT NULL,
    title VARCHAR NOT NULL, confirmed BOOLEAN NOT NULL, url VARCHAR,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, source, kind, date)
);
CREATE TABLE IF NOT EXISTS raw_theses (
    slug VARCHAR PRIMARY KEY, thesis VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS raw_reviews (
    slug VARCHAR NOT NULL, date DATE NOT NULL, change VARCHAR NOT NULL, period VARCHAR,
    note VARCHAR NOT NULL, source_url VARCHAR, fetched_at TIMESTAMP NOT NULL,
    grounds_event VARCHAR,
    PRIMARY KEY (slug, date)
);
CREATE TABLE IF NOT EXISTS raw_checks (
    slug VARCHAR NOT NULL, id VARCHAR NOT NULL, question VARCHAR NOT NULL, due DATE,
    status VARCHAR NOT NULL, result VARCHAR, judged DATE, fetched_at TIMESTAMP NOT NULL,
    added DATE,
    PRIMARY KEY (slug, id)
);
-- the grounds came later: a store made before gets their columns here
ALTER TABLE raw_reviews ADD COLUMN IF NOT EXISTS grounds_event VARCHAR;
ALTER TABLE raw_checks ADD COLUMN IF NOT EXISTS added DATE;
CREATE TABLE IF NOT EXISTS raw_review_grounds (
    slug VARCHAR NOT NULL, date DATE NOT NULL, check_id VARCHAR NOT NULL,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, date, check_id)
);
CREATE TABLE IF NOT EXISTS raw_challenges (
    slug VARCHAR NOT NULL, date DATE NOT NULL, verdict VARCHAR NOT NULL,
    outcome VARCHAR NOT NULL, note VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, date)
);
CREATE TABLE IF NOT EXISTS raw_trades (
    id VARCHAR PRIMARY KEY, seq INTEGER NOT NULL, slug VARCHAR NOT NULL, date DATE NOT NULL,
    side VARCHAR NOT NULL, shares DOUBLE NOT NULL, price DOUBLE NOT NULL, ccy VARCHAR NOT NULL,
    fee DOUBLE NOT NULL, eur_rate DOUBLE, note VARCHAR, fetched_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS raw_capital (
    capital_eur DOUBLE NOT NULL, fetched_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS raw_industries (
    key VARCHAR PRIMARY KEY, name VARCHAR NOT NULL, region VARCHAR NOT NULL,
    cyclical BOOLEAN NOT NULL, metric VARCHAR NOT NULL,
    benchmark_industry VARCHAR, benchmark_region VARCHAR,
    long_term_level VARCHAR, long_term_summary VARCHAR, long_term_reviewed DATE,
    hype_level VARCHAR, hype_summary VARCHAR, hype_reviewed DATE,
    fetched_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS raw_industry_members (
    industry VARCHAR NOT NULL, slug VARCHAR PRIMARY KEY, fetched_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS raw_peers (
    industry VARCHAR NOT NULL, symbol VARCHAR NOT NULL, name VARCHAR NOT NULL,
    excluded VARCHAR, value DOUBLE, value_source_url VARCHAR, value_as_of DATE,
    rep_period_end DATE, rep_ccy VARCHAR, rep_revenue DOUBLE, rep_ebitda DOUBLE,
    rep_net_income DOUBLE, rep_cash DOUBLE, rep_debt DOUBLE, rep_associates DOUBLE,
    rep_short_term_investments DOUBLE, rep_one_off_gains DOUBLE,
    rep_source_url VARCHAR,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (industry, symbol)
);
-- columns added since the table was first created; a store made before gets them here
ALTER TABLE raw_peers ADD COLUMN IF NOT EXISTS rep_short_term_investments DOUBLE;
ALTER TABLE raw_peers ADD COLUMN IF NOT EXISTS rep_one_off_gains DOUBLE;
CREATE TABLE IF NOT EXISTS raw_industry_evidence (
    industry VARCHAR NOT NULL, kind VARCHAR NOT NULL, seq INTEGER NOT NULL,
    claim VARCHAR NOT NULL, date DATE NOT NULL, source_url VARCHAR NOT NULL,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (industry, kind, seq)
);
CREATE TABLE IF NOT EXISTS raw_listing_figures (
    symbol VARCHAR PRIMARY KEY, slug VARCHAR, name VARCHAR NOT NULL, as_of DATE NOT NULL,
    ccy VARCHAR NOT NULL, fin_ccy VARCHAR NOT NULL, market_cap DOUBLE NOT NULL,
    ebitda DOUBLE, debt DOUBLE, cash DOUBLE, net_income DOUBLE, revenue DOUBLE,
    change_52w DOUBLE, source VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS raw_industry_benchmarks (
    source VARCHAR NOT NULL, region VARCHAR NOT NULL, industry VARCHAR NOT NULL,
    as_of DATE NOT NULL, firms INTEGER NOT NULL,
    ev_ebitda DOUBLE, pe DOUBLE, ev_sales DOUBLE, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (source, region, industry)
);
CREATE TABLE IF NOT EXISTS raw_trials (
    slug VARCHAR NOT NULL, nct_id VARCHAR NOT NULL, title VARCHAR NOT NULL, phase VARCHAR,
    status VARCHAR NOT NULL, primary_completion DATE, primary_completion_actual BOOLEAN NOT NULL,
    completion DATE, results_posted DATE, last_update DATE NOT NULL, source VARCHAR NOT NULL,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, nct_id, last_update)
);
CREATE TABLE IF NOT EXISTS raw_industry_series (
    industry VARCHAR NOT NULL, symbol VARCHAR NOT NULL, name VARCHAR NOT NULL,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (industry, symbol)
);
CREATE TABLE IF NOT EXISTS raw_series_closes (
    symbol VARCHAR NOT NULL, date DATE NOT NULL, close DOUBLE NOT NULL, ccy VARCHAR NOT NULL,
    source VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (symbol, date)
);
CREATE TABLE IF NOT EXISTS score_log (
    as_of DATE NOT NULL, slug VARCHAR NOT NULL, score DOUBLE NOT NULL, verdict VARCHAR,
    gate VARCHAR, coverage_pct DOUBLE NOT NULL, held BOOLEAN NOT NULL,
    buy_from DOUBLE NOT NULL, sell_to DOUBLE NOT NULL, logged_at TIMESTAMP NOT NULL,
    ruleset VARCHAR,
    PRIMARY KEY (as_of, slug)
);
-- logged since rulesets came in; scores logged before have none and were all established
ALTER TABLE score_log ADD COLUMN IF NOT EXISTS ruleset VARCHAR;
CREATE TABLE IF NOT EXISTS score_part_log (
    as_of DATE NOT NULL, slug VARCHAR NOT NULL, part VARCHAR NOT NULL, score DOUBLE NOT NULL,
    weight DOUBLE NOT NULL, metric VARCHAR, scale_version INTEGER NOT NULL,
    logged_at TIMESTAMP NOT NULL,
    PRIMARY KEY (as_of, slug, part)
);
CREATE TABLE IF NOT EXISTS raw_statement_figures (
    slug VARCHAR NOT NULL, concept VARCHAR NOT NULL, tag VARCHAR NOT NULL,
    months INTEGER NOT NULL, period_end DATE NOT NULL, value DOUBLE NOT NULL,
    ccy VARCHAR NOT NULL, source VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, tag, months, period_end)
);
CREATE TABLE IF NOT EXISTS raw_estimates (
    slug VARCHAR NOT NULL, as_of DATE NOT NULL, measure VARCHAR NOT NULL,
    period VARCHAR NOT NULL, avg DOUBLE NOT NULL, low DOUBLE, high DOUBLE, analysts INTEGER,
    year_ago DOUBLE, ccy VARCHAR, source VARCHAR NOT NULL, fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, measure, period, as_of)
);
CREATE TABLE IF NOT EXISTS raw_surprises (
    slug VARCHAR NOT NULL, period_end DATE NOT NULL, eps_actual DOUBLE NOT NULL,
    eps_estimate DOUBLE, surprise_pct DOUBLE, source VARCHAR NOT NULL,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, period_end)
);
CREATE TABLE IF NOT EXISTS raw_short_interest (
    slug VARCHAR NOT NULL, settlement DATE NOT NULL, shares_short DOUBLE NOT NULL,
    pct_float DOUBLE, days_to_cover DOUBLE, source VARCHAR NOT NULL,
    fetched_at TIMESTAMP NOT NULL,
    PRIMARY KEY (slug, settlement)
);
CREATE TABLE IF NOT EXISTS concept_map (
    concept VARCHAR NOT NULL, taxonomy VARCHAR NOT NULL, tag VARCHAR NOT NULL,
    priority INTEGER NOT NULL, kind VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS companies (
    slug VARCHAR PRIMARY KEY, name VARCHAR NOT NULL, grp VARCHAR NOT NULL,
    quote_ccy VARCHAR NOT NULL, reporting_ccy VARCHAR NOT NULL,
    fiscal_year_end_month INTEGER NOT NULL, strategy VARCHAR
);
-- the watchlist's strategy override came later; a store made before gets the column here
ALTER TABLE companies ADD COLUMN IF NOT EXISTS strategy VARCHAR;
"""


# the raw tables that hold one company's rows, all cleared by `delete_company`
_RESEARCH_TABLES = (
    "raw_theses", "raw_reviews", "raw_review_grounds", "raw_checks", "raw_challenges",
)  # fmt: skip
_HISTORY_TABLES = ("raw_prices_monthly", "raw_splits")
# the scores' history: kept when a company leaves, so a dropped Buy stays in the track record
_LOG_TABLES = ("score_log", "score_part_log")
_INDUSTRY_TABLES = (
    "raw_industries", "raw_industry_members", "raw_peers", "raw_industry_evidence",
    "raw_industry_series",
)  # fmt: skip
_COMPANY_TABLES = (
    "raw_prices", "raw_facts", "raw_filings", "raw_insider_trades", "raw_calendar",
    "raw_estimates", "raw_surprises", "raw_short_interest",
    "raw_trades", "raw_industry_members", "raw_statement_figures", *_RESEARCH_TABLES,
    *_HISTORY_TABLES,
    "raw_trials",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Freshness:
    """How fresh the store is: what `wl status` prints."""

    fetched: dict[str, datetime | None]  # each raw table a job writes: its newest fetch (UTC)
    price_date: date | None  # the newest close of a company on the list
    priced: int  # the companies whose newest close is on that day
    companies: int  # the companies on the list

    def lines(self) -> list[str]:
        width = max(map(len, self.fetched), default=0)
        tables = [
            f"{table:{width}}  {'never' if at is None else f'{at:%Y-%m-%d %H:%M} UTC'}"
            for table, at in self.fetched.items()
        ]
        if self.price_date is None:
            return [*tables, f"no closes yet for the {self.companies} companies on the list"]
        closes = f"newest close {self.price_date}: {self.priced} of {self.companies} companies"
        return [*tables, closes]


class Store:
    """A DuckDB connection with typed writes. Once open, the raw tables exist.

    Unqualified names resolve in ``main`` and then ``marts``, so queries can say ``valuation``.
    A read-only store creates nothing and can reach no files besides the database.
    """

    def __init__(self, con: duckdb.DuckDBPyConnection, *, read_only: bool = False) -> None:
        self._con = con
        if not read_only:
            self._con.execute(_SCHEMA)
        self._con.execute("SET search_path = 'main,marts'")
        if not read_only:
            self._sync_concept_map()

    @classmethod
    def open(cls, settings: Settings, *, read_only: bool = False) -> Self:
        return cls(_connect(settings, read_only=read_only), read_only=read_only)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._con.close()

    # ------------------------------------------------------------------ writes
    def sync_companies(self, companies: Iterable[Company]) -> None:
        rows = [
            (
                c.slug, c.name, c.group, c.listing.ccy, c.reporting_ccy, c.fiscal_year_end_month,
                c.strategy,
            )
            for c in companies
        ]  # fmt: skip
        with self._transaction():
            self._con.execute("DELETE FROM companies")
            if rows:  # DuckDB 1.x rejects executemany with no rows
                self._con.executemany(
                    "INSERT INTO companies (slug, name, grp, quote_ccy, reporting_ccy, "
                    "fiscal_year_end_month, strategy) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )

    def upsert_fx(self, rates: Sequence[FxRate]) -> int:
        return self._write("INSERT OR REPLACE INTO raw_fx", rates)

    def upsert_prices(self, bars: Sequence[PriceBar]) -> int:
        return self._write("INSERT OR REPLACE INTO raw_prices", bars)

    def replace_facts(self, slug: str, facts: Sequence[Fact]) -> int:
        """Replace all facts for one company (sources return full history each time)."""
        with self._transaction():
            self._con.execute("DELETE FROM raw_facts WHERE slug = ?", [slug])
            return self._write("INSERT INTO raw_facts", facts)

    def replace_statement_figures(self, slug: str, figures: Sequence[StatementFigure]) -> int:
        """Replace a company's statement figures (the source returns them whole)."""
        with self._transaction():
            self._con.execute("DELETE FROM raw_statement_figures WHERE slug = ?", [slug])
            return self._write("INSERT INTO raw_statement_figures", figures)

    def write_consensus(self, found: Sequence[Consensus]) -> int:
        """Keep the day's estimates beside the earlier days' and upsert the quarters' surprises.

        A revision is the difference between two days' snapshots, so earlier days stay; fetching
        again the same day replaces that day's.
        """
        with self._transaction():
            written = 0
            for consensus in found:
                written += self._write("INSERT OR REPLACE INTO raw_estimates", consensus.estimates)
                written += self._write("INSERT OR REPLACE INTO raw_surprises", consensus.surprises)
            return written

    def upsert_short_interest(self, rows: Sequence[ShortInterest]) -> int:
        """Upsert settlements; one known by its shares alone never replaces a stored one.

        Yahoo gives the month before's settlement as a share count only, while the row stored
        when that settlement was the newest also has its share of the float.
        """
        whole = [row for row in rows if row.pct_float is not None]
        bare = [row for row in rows if row.pct_float is None]
        with self._transaction():
            written = self._write("INSERT OR REPLACE INTO raw_short_interest", whole)
            return written + self._write("INSERT OR IGNORE INTO raw_short_interest", bare)

    def upsert_filings(self, filings: Sequence[Filing]) -> int:
        return self._write("INSERT OR REPLACE INTO raw_filings", filings)

    def upsert_insider_trades(self, trades: Sequence[InsiderTrade]) -> int:
        return self._write("INSERT OR REPLACE INTO raw_insider_trades", trades)

    def replace_upcoming_calendar(
        self, slug: str, source: str, events: Sequence[CalendarEvent], today: date
    ) -> int:
        """Replace a source's events from today on; earlier ones stay as the record of the past.

        A date the source moved leaves nothing behind, and a day it no longer lists is dropped.
        """
        with self._transaction():
            self._con.execute(
                "DELETE FROM raw_calendar WHERE slug = ? AND source = ? AND date >= ?",
                [slug, source, today],
            )
            return self._write("INSERT OR REPLACE INTO raw_calendar", events)

    def replace_research(self, slug: str, notes: Sequence[ResearchNote]) -> int:
        """Replace a company's research notes, and the dates they give, with the file's."""
        with self._transaction():
            for table in _RESEARCH_TABLES:
                self._con.execute(f"DELETE FROM {table} WHERE slug = ?", [slug])  # noqa: S608
            self._con.execute(
                "DELETE FROM raw_calendar WHERE slug = ? AND source = ?", [slug, RESEARCH]
            )
            written = 0
            for note in notes:
                fetched_at = datetime.now(UTC).replace(tzinfo=None)
                self._con.execute(
                    "INSERT INTO raw_theses VALUES (?, ?, ?)", [slug, note.thesis, fetched_at]
                )
                written += 1 + self._write("INSERT INTO raw_reviews", note.reviews)
                written += self._write("INSERT INTO raw_review_grounds", note.grounds)
                written += self._write("INSERT INTO raw_checks", note.checks)
                written += self._write("INSERT INTO raw_challenges", note.challenges)
                written += self._write("INSERT INTO raw_calendar", note.events)
            return written

    def replace_price_history(self, slug: str, histories: Sequence[PriceHistory]) -> int:
        """Replace a company's monthly closes and splits (the source returns them whole).

        A later split changes every earlier close, so the old rows cannot be kept.
        """
        with self._transaction():
            for table in _HISTORY_TABLES:
                self._con.execute(f"DELETE FROM {table} WHERE slug = ?", [slug])  # noqa: S608

            written = 0
            for history in histories:
                written += self._write("INSERT INTO raw_prices_monthly", history.closes)
                written += self._write("INSERT INTO raw_splits", history.splits)
            return written

    def replace_peer_closes(self, symbol: str, closes: Sequence[MarketClose]) -> int:
        """Replace a peer's monthly closes (the source returns them whole)."""
        with self._transaction():
            self._con.execute("DELETE FROM raw_market_closes WHERE symbol = ?", [symbol])
            return self._write("INSERT INTO raw_market_closes", closes)

    def replace_index_closes(self, closes: Sequence[MarketClose]) -> int:
        """Replace the benchmark index's monthly closes; a changed setting drops the old index."""
        with self._transaction():
            self._con.execute("DELETE FROM raw_market_closes WHERE kind = 'index'")
            return self._write("INSERT INTO raw_market_closes", closes)

    def log_scores(self) -> int:
        """Record the current scores and their parts, dated by the scores' price date.

        Logging again on the same day replaces that day; earlier days are never touched.
        """
        (latest,) = self.query("SELECT max(as_of) AS as_of FROM marts.scores")
        as_of = latest["as_of"]
        if as_of is None:
            return 0

        logged_at = datetime.now(UTC).replace(tzinfo=None)
        with self._transaction():
            for table in _LOG_TABLES:
                self._con.execute(f"DELETE FROM {table} WHERE as_of = ?", [as_of])  # noqa: S608

            self._con.execute(
                """
                INSERT INTO score_log (as_of, slug, score, verdict, gate, coverage_pct, held,
                    buy_from, sell_to, logged_at, ruleset)
                SELECT ?, slug, score, verdict, gate, coverage_pct, held, buy_from, sell_to, ?,
                    ruleset
                FROM marts.scores
                """,
                [as_of, logged_at],
            )
            self._con.execute(
                """
                INSERT INTO score_part_log (as_of, slug, part, score, weight, metric,
                    scale_version, logged_at)
                SELECT ?, slug, part, score, weight, metric, scale_version, ?
                FROM marts.score_parts
                """,
                [as_of, logged_at],
            )

        return len(self.query("SELECT slug FROM score_log WHERE as_of = ?", [as_of]))

    def replace_industries(self, files: Sequence[IndustryFile]) -> int:
        """Replace every industry, with its members, peers and evidence, by the files'."""
        with self._transaction():
            for table in _INDUSTRY_TABLES:
                self._con.execute(f"DELETE FROM {table}")  # noqa: S608

            written = self._write("INSERT INTO raw_industries", [f.industry for f in files])
            for file in files:
                written += self._write("INSERT INTO raw_industry_members", file.members)
                written += self._write("INSERT INTO raw_peers", file.peers)
                written += self._write("INSERT INTO raw_industry_evidence", file.evidence)
                written += self._write("INSERT INTO raw_industry_series", file.series)
            return written

    def upsert_listing_figures(self, figures: Sequence[ListingFigures]) -> int:
        return self._write("INSERT OR REPLACE INTO raw_listing_figures", figures)

    def replace_benchmarks(self, region: str, rows: Sequence[IndustryBenchmark]) -> int:
        """Replace a region's aggregated industry averages (each download is the whole set)."""
        with self._transaction():
            self._con.execute("DELETE FROM raw_industry_benchmarks WHERE region = ?", [region])
            return self._write("INSERT INTO raw_industry_benchmarks", rows)

    def peer_symbols(self) -> list[str]:
        """Yahoo symbols of the peers that take part in a comparison."""
        rows = self.query("SELECT DISTINCT symbol FROM raw_peers WHERE excluded IS NULL ORDER BY 1")
        return [str(row["symbol"]) for row in rows]

    def benchmark_regions(self) -> dict[str, date | None]:
        """Each region an industry is benchmarked against, with the day it was last fetched."""
        rows = self.query(
            "SELECT i.benchmark_region AS region, max(b.fetched_at)::DATE AS fetched "
            "FROM raw_industries AS i "
            "LEFT JOIN raw_industry_benchmarks AS b ON b.region = i.benchmark_region "
            "WHERE i.benchmark_region IS NOT NULL GROUP BY 1 ORDER BY 1"
        )
        return {str(row["region"]): cast("date | None", row["fetched"]) for row in rows}

    def series_symbols(self) -> list[str]:
        """Yahoo symbols of the sector series the industry files name."""
        rows = self.query("SELECT DISTINCT symbol FROM raw_industry_series ORDER BY 1")
        return [str(row["symbol"]) for row in rows]

    def replace_ledger(self, ledger: Ledger) -> int:
        """Replace the whole ledger with the file's trades and its capital (none unstated)."""
        stated = [] if ledger.capital is None else [ledger.capital]
        with self._transaction():
            self._con.execute("DELETE FROM raw_trades")
            self._con.execute("DELETE FROM raw_capital")
            self._write("INSERT INTO raw_capital", stated)
            return self._write("INSERT INTO raw_trades", ledger.trades)

    def add_trials(self, slug: str, trials: Sequence[Trial]) -> int:
        """Keep each version of a company's trials the registry posts; return how many were new.

        A version is a trial's record as of the day the registry posted it, so one stored
        before is left as it is.
        """
        count = "SELECT count(*) AS n FROM raw_trials WHERE slug = ?"
        (before,) = self.query(count, [slug])
        self._write("INSERT OR IGNORE INTO raw_trials", trials)
        (after,) = self.query(count, [slug])
        return cast("int", after["n"]) - cast("int", before["n"])

    def replace_series_closes(self, symbol: str, closes: Sequence[SeriesClose]) -> int:
        """Replace a sector series' daily closes (the source returns the window whole)."""
        with self._transaction():
            self._con.execute("DELETE FROM raw_series_closes WHERE symbol = ?", [symbol])
            return self._write("INSERT INTO raw_series_closes", closes)

    def delete_company(self, slug: str) -> None:
        """Drop a company's data (it left the watchlist, or its add was undone)."""
        with self._transaction():
            for table in _COMPANY_TABLES:
                self._con.execute(f"DELETE FROM {table} WHERE slug = ?", [slug])  # noqa: S608

    def _write(self, insert_into: str, records: Sequence[BaseModel]) -> int:
        """Insert records into a raw table whose columns are the record fields + fetched_at."""
        if not records:
            return 0
        columns = [*type(records[0]).model_fields, "fetched_at"]
        placeholders = ", ".join("?" for _ in columns)
        fetched_at = datetime.now(UTC).replace(tzinfo=None)
        rows = [(*record.model_dump().values(), fetched_at) for record in records]
        sql = f"{insert_into} ({', '.join(columns)}) VALUES ({placeholders})"
        self._con.executemany(sql, rows)
        return len(rows)

    @contextmanager
    def _transaction(self) -> Generator[None]:
        self._con.begin()
        try:
            yield
        except BaseException:
            self._con.rollback()
            raise
        self._con.commit()

    # ------------------------------------------------------------------ reads
    def query(self, sql: str, params: Sequence[object] = ()) -> list[Row]:
        cursor = self._con.execute(sql, list(params))
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, values, strict=True)) for values in cursor.fetchall()]

    def select(self, sql: str, max_rows: int) -> tuple[list[Row], bool]:
        """Run one SELECT from outside the code; returns the first rows and whether more exist.

        Open the store read-only for untrusted SQL: that connection cannot write or reach files.
        """
        statements = self._con.extract_statements(sql)
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            msg = "only a single SELECT (or WITH ... SELECT) statement is allowed"
            raise ValueError(msg)
        cursor = self._con.execute(sql)
        names = [column[0] for column in cursor.description]
        rows = cursor.fetchmany(max_rows + 1)
        records = [dict(zip(names, values, strict=True)) for values in rows[:max_rows]]
        return records, len(rows) > max_rows

    def unmapped_tags(self, slug: str, limit: int) -> list[Row]:
        """List a company's most frequent annual tags that ``concepts.py`` does not map yet."""
        return self.query(
            """
            SELECT f.taxonomy, f.tag, any_value(f.unit) AS unit, count(*) AS n
            FROM raw_facts AS f
            ANTI JOIN concept_map AS m ON m.taxonomy = f.taxonomy AND m.tag = f.tag
            WHERE f.slug = ? AND f.taxonomy IN ('us-gaap', 'ifrs-full')
            GROUP BY ALL ORDER BY n DESC LIMIT ?
            """,
            [slug, limit],
        )

    def has_interim_figures(self, slug: str) -> bool:
        """Say whether a company's stored facts include interim figures (10-Qs or typed ones)."""
        rows = self.query(
            "SELECT 1 AS found FROM raw_facts WHERE slug = ? "
            "AND (form LIKE '10-Q%' OR form = 'interim') LIMIT 1",
            [slug],
        )
        return bool(rows)

    def insider_filing_ids(self, slug: str, source: str) -> set[str]:
        """List the filings a company's stored insider trades came from, not to fetch them again."""
        rows = self.query(
            "SELECT DISTINCT id FROM raw_insider_trades WHERE slug = ? AND source = ?",
            [slug, source],
        )
        return {str(row["id"]) for row in rows}

    def stale_price_slugs(self, expected: date) -> set[str]:
        """Companies on the list whose newest close is older than ``expected``, or missing."""
        rows = self.query(
            "SELECT c.slug FROM companies AS c LEFT JOIN raw_prices AS p USING (slug) "
            "GROUP BY c.slug HAVING coalesce(max(p.date) < ?, true)",
            [expected],
        )
        return {str(row["slug"]) for row in rows}

    def freshness(self) -> Freshness:
        """Each raw table's newest fetch, and the newest close with how many companies have it.

        The raw tables are the ones with a ``fetched_at`` column: every job writes one.
        """
        tables = self.query(
            "SELECT DISTINCT table_name FROM duckdb_columns() "
            "WHERE database_name = current_database() AND schema_name = 'main' "
            "AND column_name = 'fetched_at' ORDER BY 1"
        )
        fetched: dict[str, datetime | None] = {}
        for row in tables:
            table = str(row["table_name"])
            (newest,) = self.query(f"SELECT max(fetched_at) AS at FROM {table}")  # noqa: S608
            fetched[table] = cast("datetime | None", newest["at"])

        (closes,) = self.query(
            """
            WITH newest AS (
                SELECT c.slug, max(p.date) AS date
                FROM companies AS c LEFT JOIN raw_prices AS p USING (slug)
                GROUP BY c.slug
            )
            SELECT max(date) AS price_date, count(*) AS companies,
                   count(*) FILTER (WHERE date = (SELECT max(date) FROM newest)) AS priced
            FROM newest
            """
        )
        return Freshness(
            fetched=fetched,
            price_date=cast("date | None", closes["price_date"]),
            priced=cast("int", closes["priced"]),
            companies=cast("int", closes["companies"]),
        )

    def gaps(self, today: date) -> list[Row]:
        """Companies whose figures miss concepts, are out of date or give a doubtful market cap.

        The missing concepts and doubtful market caps come from ``marts.fin_gaps``. A year is
        out of date once it ended over 16 months before ``today``: the next one has ended and
        its annual report is due within four months. ``period_end`` None: no years.
        """
        return self.query(
            """
            WITH latest AS (
                SELECT slug, max(period_end) AS period_end FROM marts.fin_annual GROUP BY slug
            ),
            dated AS (
                SELECT slug, period_end < ?::DATE - INTERVAL 16 MONTH AS outdated FROM latest
            )
            SELECT c.slug, coalesce(g.period_end, l.period_end) AS period_end,
                   array_to_string(list_concat(
                       coalesce(g.missing, []::VARCHAR[]),
                       CASE WHEN d.outdated THEN ['out of date'] ELSE []::VARCHAR[] END
                   ), ', ') AS missing
            FROM main.companies AS c
            LEFT JOIN marts.fin_gaps AS g USING (slug)
            LEFT JOIN latest AS l USING (slug)
            LEFT JOIN dated AS d USING (slug)
            WHERE g.slug IS NOT NULL OR d.outdated
            ORDER BY c.slug
            """,
            [today],
        )

    # ------------------------------------------------------------------ concept map
    def _sync_concept_map(self) -> None:
        """Rewrite ``concept_map`` from ``concepts.py`` so the marts always use the code's map."""
        with self._transaction():
            self._con.execute("DELETE FROM concept_map")
            self._con.executemany("INSERT INTO concept_map VALUES (?, ?, ?, ?, ?)", concept_rows())


def _connect(settings: Settings, *, read_only: bool) -> duckdb.DuckDBPyConnection:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    if settings.storage == "duckdb":
        if read_only:  # no file, network or extension access beyond the database itself
            config: dict[str, str | bool | int | float | list[str]] = {
                "enable_external_access": False
            }
            return duckdb.connect(str(settings.db_path), read_only=True, config=config)
        return duckdb.connect(str(settings.db_path))
    con = duckdb.connect()
    catalog = settings.data_dir / "catalog.sqlite"
    files = settings.data_dir / "lake"
    mode = ", READ_ONLY" if read_only else ""
    con.execute("INSTALL ducklake; INSTALL sqlite; LOAD ducklake;")
    con.execute(f"ATTACH 'ducklake:sqlite:{catalog}' AS lake (DATA_PATH '{files}/'{mode})")
    con.execute("USE lake")
    if read_only:
        con.execute("SET enable_external_access = false")
    return con
