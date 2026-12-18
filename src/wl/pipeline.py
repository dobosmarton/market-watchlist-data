"""Refresh jobs. Each one fetches, validates and writes one kind of data.

Per-company jobs report a company's failure and carry on; one company never stops the rest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Protocol

import httpx

from wl.config import Watchlist
from wl.http import make_client
from wl.log import get_logger
from wl.marts import build_marts
from wl.models import (
    CalendarEvent,
    Consensus,
    DateRange,
    Fact,
    Filing,
    IndustryBenchmark,
    IndustryFile,
    InsiderTrade,
    ListingFigures,
    PriceBar,
    PriceHistory,
    ResearchNote,
    SeriesClose,
    ShortInterest,
    StatementFigure,
    Trial,
)
from wl.signal_sources import (
    UNCOVERED,
    WITH_FILINGS,
    Skipped,
    Uncovered,
    filings_source,
    insiders_source,
)
from wl.sources import (
    bafin,
    clinicaltrials,
    damodaran,
    edgar,
    fx,
    industries,
    nasdaq_nordic,
    newsweb,
    price_history,
    research,
    yahoo_calendar,
    yahoo_estimates,
    yahoo_figures,
    yahoo_short_interest,
    yahoo_statements,
)
from wl.sources import trades as trades_source
from wl.sources.bafin import BafinProvider
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.clinicaltrials import ClinicalTrialsProvider
from wl.sources.edgar import EdgarFilingsProvider, EdgarInsidersProvider
from wl.sources.esef import EsefProvider
from wl.sources.manual import ManualProvider, WithManualYears
from wl.sources.nasdaq_nordic import NasdaqNordicProvider
from wl.sources.newsweb import NewswebProvider
from wl.sources.price_history import YahooHistoryProvider
from wl.sources.prices import EuronextProvider, TwelveDataProvider, YahooProvider
from wl.sources.research import ResearchProvider
from wl.sources.sec import SecProvider
from wl.sources.yahoo_calendar import YahooCalendarProvider
from wl.sources.yahoo_estimates import YahooEstimatesProvider
from wl.sources.yahoo_short_interest import YahooShortInterestProvider
from wl.sources.yahoo_statements import YahooStatementsProvider
from wl.store import Store

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence
    from datetime import date

    from wl.config import Company
    from wl.models import FxRate, Ledger
    from wl.settings import Settings
    from wl.sources.base import Provider

log = get_logger(__name__)


class Job(StrEnum):
    FX = "fx"
    PRICES = "prices"
    FINANCIALS = "financials"
    STATEMENTS = "statements"
    ESTIMATES = "estimates"
    SHORTS = "shorts"
    FILINGS = "filings"
    INSIDERS = "insiders"
    CALENDAR = "calendar"
    RESEARCH = "research"
    TRADES = "trades"
    HISTORY = "history"
    INDUSTRIES = "industries"
    PEERS = "peers"
    BENCHMARKS = "benchmarks"
    TRIALS = "trials"
    SERIES = "series"


# What a watchlist change fetches for its company; the other jobs wait for a refresh.
CORE_JOBS = (Job.FX, Job.PRICES, Job.FINANCIALS)
# Jobs that read one source for the whole list, whichever companies a refresh was asked for.
WHOLE_LIST_JOBS = (Job.FX, Job.TRADES, Job.INDUSTRIES, Job.PEERS, Job.BENCHMARKS, Job.SERIES)
DAYS_PER_YEAR = 365
RECENT_RATE_DAYS = 10  # enough days back to hold an ECB rate for a currency seen today
OWN_INTERIM = "own"  # a company whose own interim figures (10-Qs or typed) give its TTM
SATURDAY = 5  # date.weekday(): Saturday and Sunday post no closes


@dataclass
class RunReport:
    job: Job
    rows: int = 0
    ok: list[str] = field(default_factory=list[str])
    failed: dict[str, str] = field(default_factory=dict[str, str])
    skipped: dict[str, str] = field(default_factory=dict[str, str])

    def summary(self) -> str:
        parts = [f"{self.job}: {self.rows} rows", f"{len(self.ok)} ok"]
        if self.skipped:
            parts.append(f"{len(self.skipped)} skipped")
        if self.failed:
            parts.append(f"{len(self.failed)} failed ({', '.join(sorted(self.failed))})")
        return ", ".join(parts)

    def lines(self) -> list[str]:
        """Render the summary, a line per failed company and one per reason for skipping."""
        skipped: dict[str, list[str]] = {}
        for slug, reason in sorted(self.skipped.items()):
            skipped.setdefault(reason, []).append(slug)
        return [
            self.summary(),
            *(f"  failed  {slug}: {reason}" for slug, reason in sorted(self.failed.items())),
            *(f"  skipped {', '.join(slugs)}: {reason}" for reason, slugs in skipped.items()),
        ]


class RefreshJob(Protocol):
    def run(self, watchlist: Watchlist) -> RunReport: ...


@dataclass(frozen=True)
class FxJob:
    """ECB rates for every currency on the watchlist, in one request."""

    fetch: Callable[[set[str]], list[FxRate]]
    write: Callable[[Sequence[FxRate]], int]

    def run(self, watchlist: Watchlist) -> RunReport:
        currencies = watchlist.currencies()
        rows = self.write(self.fetch(currencies))
        return RunReport(Job.FX, rows=rows, ok=sorted(currencies))


@dataclass(frozen=True, slots=True)
class HistoryJob:
    """Long history: rates and monthly closes, for multiples over time and the track record.

    The rates and each company's closes feed the multiples' history; the closes of the peers
    and the benchmark index measure how the scores did.
    """

    rates: RefreshJob
    closes: RefreshJob
    peer_closes: RefreshJob
    index_closes: RefreshJob

    def run(self, watchlist: Watchlist) -> RunReport:
        rates = self.rates.run(watchlist)
        steps = [job.run(watchlist) for job in (self.closes, self.peer_closes, self.index_closes)]

        return RunReport(
            Job.HISTORY,
            rows=rates.rows + sum(step.rows for step in steps),
            ok=[name for step in steps for name in step.ok],
            failed={name: why for step in steps for name, why in step.failed.items()},
            skipped={name: why for step in steps for name, why in step.skipped.items()},
        )


@dataclass(frozen=True, slots=True)
class MarketClosesJob[T]:
    """Closes symbol by symbol: the peers' or the index's monthly ones, or the sector series'."""

    symbols: Callable[[], list[str]]
    fetch: Callable[[str], list[T]]
    write: Callable[[str, Sequence[T]], int]
    job: Job = Job.HISTORY

    def run(self, watchlist: Watchlist) -> RunReport:  # noqa: ARG002  (it has no companies)
        report = RunReport(self.job)
        for symbol in self.symbols():
            try:
                closes = self.fetch(symbol)
            except MissingIdentifierError as exc:
                report.skipped[symbol] = str(exc)
            except ProviderError as exc:
                report.failed[symbol] = str(exc)
            else:
                report.rows += self.write(symbol, closes)
                report.ok.append(symbol)
        return report


@dataclass(frozen=True, slots=True)
class IndustriesJob:
    """The industry files, read together: a company belongs to one industry at most."""

    load: Callable[[Watchlist], list[IndustryFile]]
    write: Callable[[Sequence[IndustryFile]], int]

    def run(self, watchlist: Watchlist) -> RunReport:
        try:
            files = self.load(watchlist)
        except MissingIdentifierError as exc:
            return RunReport(Job.INDUSTRIES, skipped={Job.INDUSTRIES: str(exc)})
        except ProviderError as exc:
            log.warning("refresh.failed", job=Job.INDUSTRIES, error=str(exc))
            return RunReport(Job.INDUSTRIES, failed={Job.INDUSTRIES: str(exc)})

        rows = self.write(files)
        return RunReport(Job.INDUSTRIES, rows=rows, ok=sorted(f.industry.key for f in files))


@dataclass(frozen=True, slots=True)
class PeersJob:
    """Raw amounts for every peer and every watchlist company, symbol by symbol.

    Afterwards it fetches the ECB rates of the currencies it met, which the watchlist's own
    FX job does not cover, so the multiples can be worked out in one currency.
    """

    peer_symbols: Callable[[], list[str]]
    fetch: Callable[[str, str | None], ListingFigures]
    write: Callable[[Sequence[ListingFigures]], int]
    fetch_rates: Callable[[set[str]], list[FxRate]]
    write_rates: Callable[[Sequence[FxRate]], int]

    def run(self, watchlist: Watchlist) -> RunReport:
        report = RunReport(Job.PEERS)
        ours = {company.listing.yahoo: company.slug for company in watchlist.companies}

        found = self._fetch_all(ours, report)
        report.rows = self.write(found)
        self._refresh_rates(found, report)
        return report

    def _fetch_all(self, ours: Mapping[str, str], report: RunReport) -> list[ListingFigures]:
        """Fetch every watchlist and peer symbol once; ``ours`` maps a symbol to its slug."""
        found: list[ListingFigures] = []
        for symbol in sorted({*ours, *self.peer_symbols()}):
            try:
                found.append(self.fetch(symbol, ours.get(symbol)))
            except MissingIdentifierError as exc:
                report.skipped[symbol] = str(exc)
            except ProviderError as exc:
                report.failed[symbol] = str(exc)
            else:
                report.ok.append(symbol)
        return found

    def _refresh_rates(self, found: Sequence[ListingFigures], report: RunReport) -> None:
        currencies = {ccy for figures in found for ccy in (figures.ccy, figures.fin_ccy)}
        if not currencies:
            return
        try:
            self.write_rates(self.fetch_rates(currencies))
        except httpx.HTTPError as exc:
            report.failed["rates"] = describe_error(exc)


@dataclass(frozen=True, slots=True)
class BenchmarksJob:
    """Aggregated industry averages for the regions the industry files name.

    They change once a year, so a region fetched within ``refresh_days`` is left alone. A
    region whose newest averages are over ``max_age_days`` old after a fetch is reported as
    failed (the source's address may have moved); its averages are kept, as they were.
    """

    regions: Callable[[], dict[str, date | None]]
    fetch: Callable[[str], list[IndustryBenchmark]]
    write: Callable[[str, Sequence[IndustryBenchmark]], int]
    refresh_days: int
    max_age_days: int
    today: date

    def run(self, watchlist: Watchlist) -> RunReport:  # noqa: ARG002  (it has no companies)
        report = RunReport(Job.BENCHMARKS)
        for region, fetched in self.regions().items():
            if self._is_fresh(fetched):
                report.skipped[region] = f"fetched within {self.refresh_days} days"
                continue

            try:
                rows = self.fetch(region)
            except MissingIdentifierError as exc:
                report.skipped[region] = str(exc)
            except (ProviderError, httpx.HTTPError) as exc:
                report.failed[region] = describe_error(exc)
            else:
                report.rows += self.write(region, rows)
                self._judge_age(region, rows, report)
        return report

    def _is_fresh(self, fetched: date | None) -> bool:
        return fetched is not None and (self.today - fetched).days < self.refresh_days

    def _judge_age(self, region: str, rows: Sequence[IndustryBenchmark], report: RunReport) -> None:
        newest = max((row.as_of for row in rows), default=None)
        if newest is not None and (self.today - newest).days > self.max_age_days:
            dated = f"{newest.day} {newest:%b %Y}"
            report.failed[region] = f"averages dated {dated}: no newer file found"
        else:
            report.ok.append(region)


@dataclass(frozen=True, slots=True)
class TradesJob:
    """The owner's trades and capital, read from one file for the whole watchlist.

    The file is all or nothing: a file that is missing or does not load writes nothing, so
    the store keeps the ledger it had. Its report names the file's job instead of a company.
    """

    load: Callable[[Watchlist], Ledger]
    write: Callable[[Ledger], int]

    def run(self, watchlist: Watchlist) -> RunReport:
        try:
            ledger = self.load(watchlist)
        except MissingIdentifierError as exc:
            return RunReport(Job.TRADES, skipped={Job.TRADES: str(exc)})
        except ProviderError as exc:
            log.warning("refresh.failed", job=Job.TRADES, error=str(exc))
            return RunReport(Job.TRADES, failed={Job.TRADES: str(exc)})
        rows = self.write(ledger)
        slugs = sorted({trade.slug for trade in ledger.trades})
        return RunReport(Job.TRADES, rows=rows, ok=slugs)


@dataclass(frozen=True)
class CompanyJob[T]:
    """Fetches one kind of record company by company, from the source each company names."""

    job: Job
    source_of: Callable[[Company], str]
    providers: Mapping[str, Provider[T]]
    write: Callable[[Company, Sequence[T]], int]

    def run(self, watchlist: Watchlist) -> RunReport:
        report = RunReport(self.job)
        for company in watchlist.companies:
            self._refresh(company, report)
        return report

    def _refresh(self, company: Company, report: RunReport) -> None:
        source = self.source_of(company)
        provider = self.providers.get(source)
        if provider is None:
            report.skipped[company.slug] = f"no {source} provider configured"
            return
        try:
            records = provider.fetch(company)
        except MissingIdentifierError as exc:
            report.skipped[company.slug] = str(exc)
            return
        except (ProviderError, httpx.HTTPError) as exc:
            report.failed[company.slug] = describe_error(exc)
            log.warning(
                "refresh.failed", job=self.job, slug=company.slug, error=describe_error(exc)
            )
            return
        report.rows += self.write(company, records)
        report.ok.append(company.slug)


def describe_error(exc: Exception) -> str:
    """Say what failed without the request's query string, which can hold credentials.

    Only HTTP status errors quote the URL; transport errors describe the connection.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        url = exc.request.url.copy_with(query=None)
        return f"HTTP {exc.response.status_code} from {url}"
    return str(exc)


def run_refresh(
    settings: Settings,
    watchlist: Watchlist,
    jobs: Collection[Job] | None = None,
    *,
    slugs: Collection[str] | None = None,
) -> list[RunReport]:
    """Run some jobs, or all of them, rebuild the marts, then log the scores they give.

    The marts are rebuilt once the store is closed; the scores' log is the track record's
    history.

    With ``slugs``, the per-company jobs cover those companies only; FX still covers every
    currency on the watchlist, and the trades file is always read whole.
    """
    chosen = watchlist
    if slugs is not None:
        chosen = Watchlist(companies=tuple(c for c in watchlist.companies if c.slug in slugs))
    with Store.open(settings) as store, make_client(settings) as client:
        store.sync_companies(watchlist.companies)
        built = build_jobs(store, client, settings)
        selected = built.items() if jobs is None else [(job, built[job]) for job in jobs]
        reports = [
            selected_job.run(watchlist if name in WHOLE_LIST_JOBS else chosen)
            for name, selected_job in selected
        ]

    build_marts(settings)
    log_scores(settings)
    return reports


def last_weekday_before(day: date) -> date:
    """Return the last weekday before ``day``: the newest close a listing can have by then."""
    previous = day - timedelta(days=1)
    while previous.weekday() >= SATURDAY:
        previous -= timedelta(days=1)
    return previous


def run_late_prices(settings: Settings, watchlist: Watchlist, today: date) -> list[RunReport]:
    """Fetch the closes again for the companies still without the last weekday's close.

    Yahoo posts some venues' daily bars hours after the others, so the morning refresh can
    miss them. With every close in, nothing is fetched or rebuilt and no report comes back.
    A public holiday makes a company look stale; the pass then fetches nothing new.
    """
    with Store.open(settings) as store:
        store.sync_companies(watchlist.companies)
        stale = store.stale_price_slugs(last_weekday_before(today))
    if not stale:
        return []
    return run_refresh(settings, watchlist, [Job.PRICES], slugs=stale)


def closing_line(reports: Sequence[RunReport], finished: datetime) -> str:
    """Say when a refresh finished and how many of its jobs failed: its log's last line.

    A job failed when any company or symbol in it did.
    """
    jobs = f"{len(reports)} job{'' if len(reports) == 1 else 's'}"
    failed = sum(1 for report in reports if report.failed)
    return f"refresh finished {finished:%Y-%m-%d %H:%M} UTC: {jobs}, {failed} failed"


def log_scores(settings: Settings) -> int:
    """Log the scores the marts give now; a store of its own, as SQLMesh's build is done."""
    with Store.open(settings) as store:
        return store.log_scores()


def build_jobs(store: Store, client: httpx.Client, settings: Settings) -> dict[Job, RefreshJob]:
    """Wire the real sources to the store, in the order the jobs should run."""
    window = DateRange.last_days(settings.price_history_days)
    prices = CompanyJob[PriceBar](
        Job.PRICES,
        source_of=lambda company: company.sources.prices,
        providers=_price_providers(client, settings, window),
        write=lambda _company, bars: store.upsert_prices(bars),
    )
    manual = ManualProvider(settings.manual_dir)
    financials = CompanyJob[Fact](
        Job.FINANCIALS,
        source_of=lambda company: company.sources.financials,
        providers={
            "sec": WithManualYears(SecProvider(client), manual),
            "esef": WithManualYears(EsefProvider(client), manual),
            "manual": manual,
        },
        write=lambda company, facts: store.replace_facts(company.slug, facts),
    )
    statements = CompanyJob[StatementFigure](
        Job.STATEMENTS,
        source_of=lambda company: (
            OWN_INTERIM if store.has_interim_figures(company.slug) else yahoo_statements.SOURCE
        ),
        providers={
            yahoo_statements.SOURCE: YahooStatementsProvider(),
            OWN_INTERIM: Skipped[StatementFigure](
                "its own interim figures (10-Qs or typed) give the trailing figures"
            ),
        },
        write=lambda company, figures: store.replace_statement_figures(company.slug, figures),
    )
    since = DateRange.last_days(settings.filings_history_days).start
    filings = CompanyJob[Filing](
        Job.FILINGS,
        source_of=filings_source,
        providers={
            edgar.SOURCE: EdgarFilingsProvider(client, since),
            newsweb.SOURCE: NewswebProvider(client, since),
            nasdaq_nordic.SOURCE: NasdaqNordicProvider(client, since),
            UNCOVERED: Uncovered[Filing]("filings"),
        },
        write=lambda _company, rows: store.upsert_filings(rows),
    )
    insiders = CompanyJob[InsiderTrade](
        Job.INSIDERS,
        source_of=insiders_source,
        providers={
            edgar.SOURCE: EdgarInsidersProvider(
                client, since, known=lambda slug: store.insider_filing_ids(slug, edgar.SOURCE)
            ),
            bafin.SOURCE: BafinProvider(client, since),
            UNCOVERED: Uncovered[InsiderTrade]("insider-trade"),
            WITH_FILINGS: Skipped[InsiderTrade](
                "insider notices come with the filings job, without amounts"
            ),
        },
        write=lambda _company, trades: store.upsert_insider_trades(trades),
    )
    today = datetime.now(UTC).date()
    calendar = CompanyJob[CalendarEvent](
        Job.CALENDAR,
        source_of=lambda _company: yahoo_calendar.SOURCE,
        providers={yahoo_calendar.SOURCE: YahooCalendarProvider()},
        write=lambda company, events: store.replace_upcoming_calendar(
            company.slug, yahoo_calendar.SOURCE, events, today
        ),
    )
    estimates = CompanyJob[Consensus](
        Job.ESTIMATES,
        source_of=lambda _company: yahoo_estimates.SOURCE,
        providers={yahoo_estimates.SOURCE: YahooEstimatesProvider(today)},
        write=lambda _company, found: store.write_consensus(found),
    )
    shorts = CompanyJob[ShortInterest](
        Job.SHORTS,
        source_of=lambda _company: yahoo_short_interest.SOURCE,
        providers={yahoo_short_interest.SOURCE: YahooShortInterestProvider()},
        write=lambda _company, rows: store.upsert_short_interest(rows),
    )
    notes = CompanyJob[ResearchNote](
        Job.RESEARCH,
        source_of=lambda _company: research.SOURCE,
        providers={research.SOURCE: ResearchProvider(settings.research_dir)},
        write=lambda company, found: store.replace_research(company.slug, found),
    )
    long_window = DateRange.last_days(settings.valuation_history_years * DAYS_PER_YEAR)
    history = HistoryJob(
        rates=FxJob(fetch=partial(fx.fetch_rates, client, long_window), write=store.upsert_fx),
        closes=CompanyJob[PriceHistory](
            Job.HISTORY,
            source_of=lambda _company: price_history.SOURCE,
            providers={price_history.SOURCE: YahooHistoryProvider(long_window)},
            write=lambda company, found: store.replace_price_history(company.slug, found),
        ),
        peer_closes=MarketClosesJob(
            symbols=store.peer_symbols,
            fetch=lambda symbol: price_history.fetch_market_closes(symbol, "peer", long_window),
            write=store.replace_peer_closes,
        ),
        index_closes=MarketClosesJob(
            symbols=lambda: [settings.benchmark_index],
            fetch=lambda symbol: price_history.fetch_market_closes(symbol, "index", long_window),
            write=lambda _symbol, closes: store.replace_index_closes(closes),
        ),
    )
    return {
        Job.FX: FxJob(fetch=partial(fx.fetch_rates, client, window), write=store.upsert_fx),
        Job.PRICES: prices,
        Job.FINANCIALS: financials,
        Job.STATEMENTS: statements,
        Job.ESTIMATES: estimates,
        Job.SHORTS: shorts,
        Job.FILINGS: filings,
        Job.INSIDERS: insiders,
        Job.CALENDAR: calendar,
        Job.RESEARCH: notes,
        Job.TRADES: TradesJob(
            load=partial(trades_source.load_ledger, settings.trades_path),
            write=store.replace_ledger,
        ),
        Job.HISTORY: history,
        Job.INDUSTRIES: IndustriesJob(
            load=partial(industries.load_industries, settings.industries_dir),
            write=store.replace_industries,
        ),
        Job.PEERS: PeersJob(
            peer_symbols=store.peer_symbols,
            fetch=lambda symbol, slug: yahoo_figures.fetch_figures(symbol, slug, today),
            write=store.upsert_listing_figures,
            fetch_rates=partial(fx.fetch_rates, client, DateRange.last_days(RECENT_RATE_DAYS)),
            write_rates=store.upsert_fx,
        ),
        Job.BENCHMARKS: BenchmarksJob(
            regions=store.benchmark_regions,
            fetch=partial(damodaran.fetch_benchmarks, client),
            write=store.replace_benchmarks,
            refresh_days=settings.benchmark_refresh_days,
            max_age_days=settings.benchmark_max_age_days,
            today=today,
        ),
        Job.TRIALS: CompanyJob[Trial](
            Job.TRIALS,
            source_of=lambda _company: clinicaltrials.SOURCE,
            providers={clinicaltrials.SOURCE: ClinicalTrialsProvider(client)},
            write=partial(write_trials, store, today),
        ),
        Job.SERIES: MarketClosesJob[SeriesClose](
            symbols=store.series_symbols,
            fetch=lambda symbol: price_history.fetch_series_closes(symbol, window),
            write=store.replace_series_closes,
            job=Job.SERIES,
        ),
    }


def _price_providers(
    client: httpx.Client, settings: Settings, window: DateRange
) -> dict[str, Provider[PriceBar]]:
    providers: dict[str, Provider[PriceBar]] = {
        "yahoo": YahooProvider(window),
        "euronext": EuronextProvider(client, window),
    }
    if settings.twelvedata_api_key is not None:
        api_key = settings.twelvedata_api_key.get_secret_value()
        providers["twelvedata"] = TwelveDataProvider(client, api_key, window)
    return providers


def write_trials(store: Store, today: date, company: Company, trials: Sequence[Trial]) -> int:
    """Store the trial versions not stored yet, and the estimates ahead as calendar events."""
    events = clinicaltrials.upcoming(trials, today)
    added = store.add_trials(company.slug, trials)
    return added + store.replace_upcoming_calendar(
        company.slug, clinicaltrials.SOURCE, events, today
    )
