"""Command line for the watchlist pipeline; `wl --help` lists the commands."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated

import typer

from wl.config import load_watchlist
from wl.export import write_exports
from wl.http import make_client
from wl.log import configure_logging
from wl.marts import build_marts
from wl.pipeline import Job, closing_line, run_late_prices, run_refresh
from wl.settings import Settings
from wl.sources.gleif import lei_for_isin
from wl.store import Store

if TYPE_CHECKING:
    import httpx

    from wl.config import Company, Watchlist

app = typer.Typer(no_args_is_help=True, help="Watchlist data pipeline.")


class What(StrEnum):
    ALL = "all"
    FX = Job.FX.value
    PRICES = Job.PRICES.value
    FINANCIALS = Job.FINANCIALS.value
    STATEMENTS = Job.STATEMENTS.value
    ESTIMATES = Job.ESTIMATES.value
    SHORTS = Job.SHORTS.value
    FILINGS = Job.FILINGS.value
    INSIDERS = Job.INSIDERS.value
    CALENDAR = Job.CALENDAR.value
    RESEARCH = Job.RESEARCH.value
    TRADES = Job.TRADES.value
    HISTORY = Job.HISTORY.value
    INDUSTRIES = Job.INDUSTRIES.value
    PEERS = Job.PEERS.value
    BENCHMARKS = Job.BENCHMARKS.value
    TRIALS = Job.TRIALS.value
    SERIES = Job.SERIES.value


@app.callback()
def _setup() -> None:
    configure_logging()


def _load_watchlist(settings: Settings) -> Watchlist:
    path = settings.watchlist_path
    if not path.exists():
        typer.echo(f"{path} not found. Start from the example: cp watchlist.example.yaml {path}")
        raise typer.Exit(1)
    return load_watchlist(path)


@app.command()
def refresh(
    what: Annotated[What, typer.Argument()] = What.ALL,
    *,
    stale: Annotated[
        bool,
        typer.Option(
            "--stale",
            help="With prices: only the companies still without the last weekday's close; "
            "with every close in, nothing is fetched or rebuilt.",
        ),
    ] = False,
) -> None:
    """Fetch fresh data into the local store; the marts read it from there."""
    if stale and what is not What.PRICES:
        msg = "--stale goes with prices only: wl refresh prices --stale"
        raise typer.BadParameter(msg)

    settings = Settings()
    watchlist = _load_watchlist(settings)
    if stale:
        reports = run_late_prices(settings, watchlist, datetime.now(UTC).date())
        if not reports:
            typer.echo("every close is in")
    else:
        reports = run_refresh(settings, watchlist, None if what is What.ALL else [Job(what)])
    for report in reports:
        typer.echo("\n".join(report.lines()))
    typer.echo(closing_line(reports, datetime.now(UTC)))


@app.command()
def status() -> None:
    """Say how fresh the store is: each raw table's newest fetch and the newest close."""
    settings = Settings()
    if settings.storage == "duckdb" and not settings.db_path.exists():
        typer.echo(f"no store at {settings.db_path} yet: run `wl refresh`")
        raise typer.Exit(1)
    with Store.open(settings, read_only=True) as store:
        fresh = store.freshness()
    typer.echo("\n".join(fresh.lines()))


@app.command()
def build() -> None:
    """Create or update the SQL marts from wl/transform (refresh and export do this too)."""
    _build(Settings())


def _build(settings: Settings) -> None:
    with Store.open(settings):  # the marts read the raw tables, so they must exist first
        pass
    build_marts(settings)


@app.command()
def export() -> None:
    """Write dashboard JSON files to the export directory."""
    settings = Settings()
    _build(settings)
    with Store.open(settings) as store:
        written = write_exports(store, settings.export_dir)
    for name, count in written.items():
        typer.echo(f"{settings.export_dir / name}.json: {count} rows")


@app.command()
def gaps() -> None:
    """List missing concepts, years out of date and market caps far from the data source's."""
    settings = Settings()
    _build(settings)
    with Store.open(settings) as store:
        rows = store.gaps(datetime.now(UTC).date())
    for row in rows:
        period_end = row["period_end"]
        detail = row["missing"] if period_end else "no annual financials"
        typer.echo(f"{row['slug']:10} {period_end or '-'!s:10}  {detail}")


@app.command()
def mcp() -> None:
    """Serve the watchlist data to Claude over MCP (stdio); see .mcp.json."""
    from wl.mcp_server import build_server  # noqa: PLC0415  (pulls in the MCP SDK)

    build_server(Settings()).run("stdio")


@app.command()
def companies() -> None:
    """List the watchlist and where each company's data comes from."""
    watchlist = _load_watchlist(Settings())
    for c in watchlist.companies:
        ids = f"isin={c.isin or '-'} lei={c.lei or '-'} cik={c.cik or '-'}"
        typer.echo(
            f"{c.slug:10} {c.listing.ticker:9} prices={c.sources.prices:10} "
            f"financials={c.sources.financials:7} {ids}"
        )


@app.command("resolve-ids")
def resolve_ids() -> None:
    """Look up missing LEIs from GLEIF and print YAML lines to paste into watchlist.yaml."""
    settings = Settings()
    watchlist = _load_watchlist(settings)
    with make_client(settings) as client:
        for company in watchlist.companies:
            if company.needs_lei:
                typer.echo(_lei_line(client, company))


def _lei_line(client: httpx.Client, company: Company) -> str:
    if company.isin is None:
        return f"{company.slug}: no isin in watchlist.yaml to look the LEI up with"
    lei = lei_for_isin(client, company.isin)
    return f"{company.slug}: lei: {lei}" if lei else f"{company.slug}: no LEI for {company.isin}"


@app.command()
def unmapped(slug: str, limit: int = 25) -> None:
    """List the most frequent annual tags for a company that concepts.py does not map yet."""
    with Store.open(Settings()) as store:
        rows = store.unmapped_tags(slug, limit)
    for row in rows:
        typer.echo(f"{row['n']:5}  {row['taxonomy']}:{row['tag']}  [{row['unit']}]")


if __name__ == "__main__":
    app()
