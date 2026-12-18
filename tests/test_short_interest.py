from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, ClassVar

import httpx
import pytest

from wl.config import Watchlist
from wl.models import ShortInterest
from wl.pipeline import Job, build_jobs
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.yahoo_short_interest import YahooShortInterestProvider, parse_short_interest

from .conftest import make_company, with_industry

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from wl.settings import Settings
    from wl.store import Store

SETTLED = date(2026, 11, 30)
MID_MONTH = date(2026, 11, 13)
MONTH_BEFORE = date(2026, 10, 30)


def epoch(day: date) -> int:
    """Return a day as Yahoo gives it: seconds since 1970 at midnight UTC."""
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


# yfinance's info for ACME, as far as short interest goes
INFO: Mapping[str, object] = {
    "sharesShort": 12_000_000, "shortPercentOfFloat": 0.124, "shortRatio": 4.2,
    "dateShortInterest": epoch(SETTLED), "sharesShortPriorMonth": 9_000_000,
    "sharesShortPreviousMonthDate": epoch(MONTH_BEFORE), "currency": "USD",
}  # fmt: skip


def as_tuples(rows: list[ShortInterest]) -> list[tuple[object, ...]]:
    return [(r.settlement, r.shares_short, r.pct_float, r.days_to_cover) for r in rows]


# ---------------------------------------------------------------- parsing
def test_yahoos_info_gives_the_settlement_and_the_month_before() -> None:
    assert as_tuples(parse_short_interest("acme", INFO)) == [
        (SETTLED, 12e6, pytest.approx(12.4), 4.2),
        (MONTH_BEFORE, 9e6, None, None),  # Yahoo gives only its shares
    ]


def test_without_the_month_before_only_the_settlement_is_read() -> None:
    info = {key: value for key, value in INFO.items() if key != "sharesShortPriorMonth"}
    assert [r.settlement for r in parse_short_interest("acme", info)] == [SETTLED]


@pytest.mark.parametrize(
    "info",
    [
        {"currency": "EUR"},
        {**INFO, "dateShortInterest": None},
        {**INFO, "sharesShort": None},
    ],
    ids=["no fields", "no settlement date", "no shares"],
)
def test_a_listing_without_short_interest_is_skipped(info: Mapping[str, object]) -> None:
    with pytest.raises(MissingIdentifierError, match=r"^no short interest published"):
        parse_short_interest("acme", info)


# ---------------------------------------------------------------- provider
class _Ticker:
    info: ClassVar[object] = INFO

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol


class _Odd(_Ticker):
    info: ClassVar[object] = ["not", "a", "dict"]


class _Limited:
    def __init__(self, symbol: str) -> None:
        self.symbol = symbol

    @property
    def info(self) -> object:
        from yfinance.exceptions import YFRateLimitError  # noqa: PLC0415

        raise YFRateLimitError


def _fetch_with(monkeypatch: pytest.MonkeyPatch, ticker: type[object]) -> list[ShortInterest]:
    import yfinance  # noqa: PLC0415

    monkeypatch.setattr(yfinance, "Ticker", ticker)
    return YahooShortInterestProvider().fetch(make_company())


def test_the_provider_reads_yfinances_info(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _fetch_with(monkeypatch, _Ticker) == parse_short_interest("acme", INFO)


@pytest.mark.parametrize(
    ("ticker", "message"),
    [(_Limited, "Yahoo short interest for ACME"), (_Odd, "unexpected reply")],
    ids=["an error", "not a dict"],
)
def test_the_provider_reports_yahoo_failures(
    monkeypatch: pytest.MonkeyPatch, ticker: type[object], message: str
) -> None:
    with pytest.raises(ProviderError, match=message):
        _fetch_with(monkeypatch, ticker)


def test_without_yfinance_every_company_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "yfinance", None)  # makes the import fail
    with pytest.raises(MissingIdentifierError, match="--extra yahoo"):
        YahooShortInterestProvider().fetch(make_company())


def test_the_job_says_why_a_listing_is_skipped(
    listed: Store, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import yfinance  # noqa: PLC0415

    class Europe(_Ticker):
        info: ClassVar[object] = {"sharesShort": None, "currency": "EUR"}

    monkeypatch.setattr(yfinance, "Ticker", Europe)
    with httpx.Client() as client:
        job = build_jobs(listed, client, settings)[Job.SHORTS]
        report = job.run(Watchlist(companies=(make_company("euro-co"),)))
    assert report.skipped == {"euro-co": "no short interest published for this listing"}


# ---------------------------------------------------------------- storage
def settlement(
    day: date, shares: float, pct_float: float | None = 6.0, days_to_cover: float | None = 3.0
) -> ShortInterest:
    return ShortInterest(
        slug="acme", settlement=day, shares_short=shares, pct_float=pct_float,
        days_to_cover=days_to_cover, source="yahoo",
    )  # fmt: skip


def stored(store: Store) -> list[tuple[object, ...]]:
    rows = store.query(
        "SELECT settlement, shares_short, pct_float FROM raw_short_interest ORDER BY settlement"
    )
    return [tuple(row.values()) for row in rows]


def test_two_settlements_are_kept(listed: Store) -> None:
    listed.upsert_short_interest([settlement(MID_MONTH, 10e6)])
    listed.upsert_short_interest([settlement(SETTLED, 12e6)])
    assert stored(listed) == [(MID_MONTH, 10e6, 6.0), (SETTLED, 12e6, 6.0)]


def test_a_settlement_fetched_again_is_replaced(listed: Store) -> None:
    listed.upsert_short_interest([settlement(SETTLED, 12e6)])
    listed.upsert_short_interest([settlement(SETTLED, 12.5e6)])
    assert stored(listed) == [(SETTLED, 12.5e6, 6.0)]


def test_the_month_before_never_blanks_a_settlement_stored_whole(listed: Store) -> None:
    listed.upsert_short_interest([settlement(MONTH_BEFORE, 9e6)])
    listed.upsert_short_interest(parse_short_interest("acme", INFO))
    assert stored(listed)[0] == (MONTH_BEFORE, 9e6, 6.0)


def test_deleting_a_company_drops_its_short_interest(listed: Store) -> None:
    listed.upsert_short_interest([settlement(SETTLED, 12e6)])
    listed.delete_company("acme")
    assert stored(listed) == []


# ---------------------------------------------------------------- the mart and signals
def test_the_newest_settlement_carries_the_change_since_the_one_before(listed: Store) -> None:
    listed.upsert_short_interest([
        settlement(MONTH_BEFORE, 9e6), settlement(MID_MONTH, 10e6), settlement(SETTLED, 12e6),
    ])  # fmt: skip
    (row,) = listed.query(
        "SELECT settlement, prior_settlement, prior_shares_short, change_pct "
        "FROM short_interest WHERE slug = 'acme'"
    )
    assert tuple(row.values()) == (SETTLED, MID_MONTH, 10e6, pytest.approx(20.0))


def short_signals(store: Store) -> list[tuple[object, ...]]:
    rows = store.query(
        "SELECT kind, category, date, title, standing FROM signals "
        "WHERE slug = 'acme' AND kind LIKE 'short_interest%' ORDER BY kind"
    )
    return [tuple(row.values()) for row in rows]


@pytest.mark.parametrize(
    ("pct_float", "kinds"),
    [(10.0, ["short_interest_high"]), (9.9, [])],
    ids=["10% of the float", "9.9%"],
)
def test_a_tenth_of_the_float_sold_short_stands_as_a_signal(
    listed: Store, pct_float: float, kinds: list[str]
) -> None:
    listed.upsert_short_interest([settlement(SETTLED, 12e6, pct_float)])
    assert [kind for kind, *_ in short_signals(listed)] == kinds


@pytest.mark.parametrize(
    ("now", "pct_float", "kinds"),
    [
        (1.25e6, 5.0, ["short_interest_jump"]),
        (1.249e6, 5.0, []),
        (1.25e6, 4.9, []),
    ],
    ids=["+25% at 5% of the float", "+24.9%", "+25% at 4.9% of the float"],
)
def test_a_quarter_more_shares_sold_short_is_a_signal_once_five_percent_of_the_float(
    listed: Store, now: float, pct_float: float, kinds: list[str]
) -> None:
    listed.upsert_short_interest([
        settlement(MID_MONTH, 1e6), settlement(SETTLED, now, pct_float),
    ])  # fmt: skip
    assert [kind for kind, *_ in short_signals(listed)] == kinds


def test_the_short_interest_signals_say_how_much_and_since_when(listed: Store) -> None:
    listed.upsert_short_interest([
        settlement(MID_MONTH, 9e6), settlement(SETTLED, 12e6, pct_float=12.4, days_to_cover=4.2),
    ])  # fmt: skip
    assert short_signals(listed) == [
        ("short_interest_high", "price", SETTLED,
         "12.4% of the float sold short on 30 Nov 2026, 4.2 days to cover", True),
        ("short_interest_jump", "price", SETTLED,
         "Shares sold short +33% between 13 Nov 2026 and 30 Nov 2026, to 12.4% of the float",
         False),
    ]  # fmt: skip


def test_a_settlement_without_days_to_cover_still_has_a_title(listed: Store) -> None:
    listed.upsert_short_interest([settlement(SETTLED, 12e6, 11.0, days_to_cover=None)])
    assert [title for *_, title, _ in short_signals(listed)] == [
        "11.0% of the float sold short on 30 Nov 2026"
    ]


# ---------------------------------------------------------------- the decision score
def test_short_interest_never_reaches_the_decision_score(loaded: Store, tmp_path: Path) -> None:
    with_industry(loaded, tmp_path)
    scores = (
        "SELECT s.slug, s.score, s.verdict, p.part, p.score AS points, p.reason "
        "FROM scores AS s JOIN score_parts AS p USING (slug) ORDER BY s.slug, p.part"
    )
    before = loaded.query(scores)
    loaded.upsert_short_interest([settlement(MID_MONTH, 5e6), settlement(SETTLED, 12e6, 30.0)])
    assert (len(short_signals(loaded)), loaded.query(scores)) == (2, before)
