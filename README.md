# watchlist-data

The data pipeline behind the market-analysis watchlist dashboard. For the companies on your
watchlist it collects daily prices, ECB exchange rates and annual reported financials from free public
sources, stores them in DuckDB, computes valuation ratios in SQL, and writes the two JSON files
the dashboard reads. An MCP server lets Claude answer questions from the same data.

**Status: milestones 2 and 4.** It runs end to end from a CLI against the live sources. See
[Data caveats](#data-caveats) for what the figures can and cannot tell you.

## How it works

```
watchlist.yaml                 companies, identifiers, and the data source for each one
      │
      ▼
src/wl/sources/                Frankfurter (ECB FX), Twelve Data, Yahoo, Euronext, SEC EDGAR,
                               filings.xbrl.org, hand-entered financials/<slug>.yaml,
                               BaFin, Oslo NewsWeb, Nasdaq Nordic news, Yahoo's calendar,
                               your research notes in research/<slug>.yaml,
                               your own trades in trades.yaml
      │  typed records: FxRate, PriceBar, Fact, Filing, InsiderTrade, CalendarEvent,
      │  ResearchNote, Trade
      ▼
raw_fx, raw_prices,            DuckDB file, or DuckLake (SQLite catalog + Parquet)
raw_facts, raw_filings,
raw_insider_trades,
raw_calendar, raw_theses,
raw_reviews, raw_checks,
raw_trades, companies
      │  concept_map: US-GAAP, IFRS and manual tags → one concept set
      ▼
marts.fin_annual,              SQLMesh view models in src/wl/transform/, built after
marts.price_stats,             every refresh
marts.valuation
      │
      ▼
exports/valuation.json         read by the dashboard;  wl mcp: the same marts for Claude
exports/financials.json
```

1. **Refresh** (`wl refresh`) fetches FX, prices, financials, filings and announcements,
   insider trades and results dates company by company. If one company fails, it is reported
   and the others still load. Financials are replaced in full for each company, since the
   sources return full history; a company's upcoming dates are replaced too, while past ones
   stay as the record of when it reported. Everything else is upserted, and only Form 4s not
   stored yet are fetched.
2. **Marts** (`wl build`, also run by `refresh` and `export`). SQLMesh builds the views in the
   `marts` schema. `fin_annual` picks one value per concept and fiscal year (year-long periods only,
   in the reporting currency) and derives debt, operating margin, free cash flow and EBITDA. A
   fiscal year is any year with revenue or net income, so a company without revenue keeps its
   years (revenue left empty). EBITDA adds back the write-downs inside operating profit
   (goodwill, intangible and long-lived assets; `write_downs`), as the peers' figures typed
   from their reports do, so a one-time write-down does not make a company look expensive.
   `fin_ttm` turns 10-Q filers' figures into trailing twelve months; companies that file none
   take Yahoo's last four quarters where Yahoo's fiscal year agrees with the annual report
   (`interim_ttm`), and keep the latest fiscal year otherwise. `price_stats` holds the latest close and the 52-week range.
   `valuation` joins `fin_ttm` to the latest price, converting between quote and reporting
   currency with ECB rates.
3. **Export** (`wl export`) writes the marts out under the column names the dashboard expects.
4. **Ask** (`wl mcp`) serves the marts to Claude over MCP; see
   [Ask Claude about your watchlist](#ask-claude-about-your-watchlist).

## Your watchlist

The companies live in `watchlist.yaml`, which is gitignored so everyone keeps their own list.
Start from the example, which has a few well-known companies and uses every source once:

```sh
cp watchlist.example.yaml watchlist.yaml
```

Each entry gives the company's identifiers (ISIN, plus a CIK for SEC filers or an LEI for ESEF
filers), its listing and currencies, and which source to use for prices and for financials.
Adding a company is one entry. The comments at the top of the example explain each field.
You can also ask Claude to add, change or remove companies; see
[Ask Claude about your watchlist](#ask-claude-about-your-watchlist).

Companies whose filings no XBRL source covers (German issuers, for example) use
`financials: manual`. Type their annual figures into `financials/<slug>.yaml`, also gitignored,
starting from the example; `wl refresh` validates the file against the watchlist entry:

```sh
mkdir -p financials && cp financials.example/sap.yaml financials/<slug>.yaml
```

A spin-off often has nothing to value until its first annual report: an SEC filer has 10-Qs
but no full year to build trailing twelve months from, and an ESEF filer has nothing at all.
Keep its `sec` or `esef` source and type the missing years into `financials/<slug>.yaml` from
the Form 10, prospectus or interim report. Refresh adds them to the filed figures, the 10-Qs
then build TTM on top, and the first annual report takes over for the years it covers.

A company whose interim reports no source reads (a half-year reporter Yahoo has no quarters
for, say) can get trailing figures the same way: type its latest interim period and the same
period a year earlier under `interim:` in `financials/<slug>.yaml` (see the example's
comments). They count as its own interim figures, like 10-Qs, and never enter the annual ones.

One-off gains inside operating profit (a business sold, a bargain purchase) inflate EBITDA,
and no filing tags them. Type them under `adjustments:` in `financials/<slug>.yaml` (a file
may give only these), with a note on what each is; that year's EBITDA leaves them out, as
the peers' typed figures do.

### Research notes

Your own view of each company lives in `research/<slug>.yaml`, gitignored like
`financials/`: the thesis, one review per research round with what it did to the thesis
(`first review`, `strengthened`, `weakened`, `mixed` or `unchanged`), the checks the thesis
waits for, and dated events to watch. Start from the example, which explains each field:

```sh
mkdir -p research && cp research.example/acme.yaml research/<slug>.yaml
```

`wl refresh research` loads the files (no network). The current view is never typed in: it is
the latest review that strengthened, weakened or mixed the thesis, carried through rounds that
left it unchanged, and `open` until a review moves it. A results date in the file replaces
Yahoo's estimate of it. Claude reads the notes through `research` and `thesis`, and `signals`
flags a company that has reported since its last review.

A review moves the view only on the grounds it names: checks judged since the review before,
each written (`added`) before it was judged, a named event with the review's source, or both.
A file whose review moves the view without them does not load, and the `thesis` tool and the
score's thesis reason say what the view rests on.

A bear-case review of a verdict that moved goes under `challenges:`, oldest first and at most
one a day: its `date`, the `verdict` challenged, the `outcome` (`stands`; `fragile` when the
verdict rests on one part or one peer; `artefact` when the company's own inputs would not
have crossed the line, and what it is compared with or a rule of the score did) and a `note`. See [A verdict that moves](#a-verdict-that-moves).

### Positions

What you own is worked out from your trades. List every buy and sell in `trades.yaml`
(gitignored), oldest first; the example explains each field:

```sh
cp trades.example.yaml trades.yaml
```

`wl refresh trades` loads the file (no network), and you can tell Claude "I bought 2 ACME at
41.40": its `add_trade` tool files the trade at its place by date (`add_trades` files several
at once, all or none), and `remove_trade` takes one back. A trade has to be for a company on
the watchlist, in the currency its listing trades in, and a sell cannot exceed what the
earlier trades left.

- The **cost** of a position is its average cost with fees included. A sell takes out its
  share of that cost and realises its proceeds, after the fee, minus that share. When a
  position is sold out, the next buy starts a new one with its own cost.
- Gains are shown in the trading currency and in **EUR**. The EUR cost uses the ECB rate of
  each buy day (or the `eur_rate` you type in, if your broker gave you another one) and the
  EUR value uses the latest rate, so the EUR gain includes the currency's move.
- Gains are price gains: dividends you received are not counted.
- **Size.** Most small companies fail and a few pay for the rest, so a small bet (an emerging
  or pre-revenue company, `bet` in `positions`) has a fixed small size: each may cost 2% of
  your capital and all of them together 20%, at cost, so a winner growing past its size is
  not over it. State the capital meant for the watchlist, cash included, as `capital_eur` in
  `trades.yaml`; without it the sizes are not checked. `capital_pct` is a position's cost as
  a share of it, and `positions` gives the limits and where the small bets stand (`size`).

Claude reads them through `positions` and `trades`. In `signals`, every row of a company you
hold is marked `held` and comes first, and the `position` category adds what a holding has to
decide on (see [signals](#ask-claude-about-your-watchlist)).

#### Check against your broker

If your broker has its own Claude connector (or you have an export of its records), ask Claude
to check your trades and list against it. Claude reads the broker's records with the broker's
tools and passes them to `reconcile`, which knows no broker and changes nothing:

- **trades**: each with the broker's id, an instrument (ISIN, ticker, exchange MIC), date,
  side, shares, price, fee and currency. It lists the trades `trades.yaml` lacks (ready to
  file with `add_trades`, under the broker's id), those that differ, yours that the broker
  does not show from its first trade day on, and trades in companies not on the watchlist or
  in another currency than their listing (another exchange's line; never converted).
- **holdings**: instrument and shares now. It lists every company whose shares differ from
  what your trades add up to, which catches splits and transfers that trades do not show.
- **watchlist**: the instruments in the broker's list, compared with yours both ways.

An instrument is one of your companies by ISIN, or else by ticker (and exchange, if given). A
broker's trade is one of yours by id, or else by company, side and a trade day at most one day
apart, so trades you typed in earlier are recognised and never filed twice. Claude files the
missing trades only once you say so.

### The decision score

Each company gets a score from 0 to 100 (50 is neutral) that says whether to consider buying,
holding or selling it. It is built only from comparisons that mean something for that
company, never from the watchlist's own average:

| Part | Compares |
|---|---|
| Thesis | your view in the research notes, and the checks passed and failed |
| Quality | return on capital, cash conversion and free cash flow after share-based pay |
| Own history | today's multiple against the company's own month-ends over up to ten years |
| Peers | the same multiple against the median of its narrow industry's peers |
| Strength | its debt against its earnings and interest, and its share count over three years |
| Progress | a young company's last fiscal year against the one before; a pre-revenue one's checks |
| Funding | how many years its cash lasts at its own burn |
| Dilution | how fast its share count grows |
| Long-term trend | the industry's structural outlook over five to ten years |
| Hype cycle | the market's mood around the industry; peak hype counts against |

Which parts count, and how much, depends on the company's ruleset, which is its strategy
(`profile`, screened from its figures or set in its watchlist entry):

| Part | Established | Emerging | Pre-revenue |
|---|---|---|---|
| Thesis | 30% | 30% | 30% |
| Quality | 20% | | |
| Own history | 15% | | |
| Peers | 15% | 15% | 10% |
| Strength | 10% | | |
| Progress | | 20% | 20% |
| Funding | | 15% | 20% |
| Dilution | | 10% | 10% |
| Long-term trend | 5% | 5% | 5% |
| Hype cycle | 5% | 5% | 5% |

- **Established**: a profit or positive free cash flow in most of its last three fiscal
  years. Cheap needs quality: while its quality part is negative, its own history and peers
  parts count only against it, since cheapness alone picks companies that are cheap for a
  reason.
- **Emerging**: revenue of at least EUR 50m and no lasting profit. Progress replaces own
  history, since a company changing this fast has no past multiple worth comparing with.
- **Pre-revenue**: everything else. Its milestones are its progress, so the record of its
  checks leaves the thesis part for the progress part, at full strength.

Emerging and pre-revenue companies are small bets, and their verdict says so in `action`:
start small (buy, not held), add on proof (buy, held, and a check passed since the last buy;
without one it holds, never adding because the price fell) and stop (sell, held).

Each part scores from -2 to +2 with its reason in words; the score is 50 + 25 times their
weighted average. A part without data is left out and its weight shared by the rest
(`coverage_pct` says how much was present). From 65 the verdict is buy, up to 35 sell, hold
between. An established company without a profit in each of its last three fiscal years
(not `settled` in `profile`: a turnaround, a company established on its cash flow alone, a
shorter record) needs 75 for buy, as the less certain its figures, the wider the margin a
buy should ask for. Buy needs a view your research has formed: an open or a weakened thesis never scores
it, and an open one whose score reaches buy says "research first" instead (also a `research`
row in the signals). Without the thesis and one valuation part (own history or peers) there
is no verdict, in every ruleset. The weights sit in `transform/models/score_weights.sql`,
the thresholds at the top of `score_parts.sql` and `scores.sql`.

What feeds it:

- **Quality** (the `quality` table), on fixed thresholds: return on capital (operating
  profit over equity plus net debt, the median of up to five fiscal years) scores 0 at 10%
  and a point for each 5% more; operating cash flow over net income across three years
  scores 0 at 1 and a point against for each 0.25 less (left out after a loss year, and
  worth +1 at most, as high conversion only rules out a danger); free cash flow less
  share-based pay over revenue across three years scores 0 at 5% and a point for each 5%
  more (left out unless share-based pay is filed for each year). The part is their average,
  and there is none without the return. A bank (an industry valued on P/E) is judged on its
  return on equity alone.
- **Strength** (the `strength` table): net debt over EBITDA scores 0 at 2 and a point for
  each turn less (+1 at most, net cash included, down to -2 from 4); operating profit over
  interest scores 0 at 4, a point against for each 1.5 less and +1 at most. Only the worse
  of the two counts, and with net cash interest cover is left out. The share count's yearly growth over
  three years counts a point against for each 3% (buybacks up to a point for). The part is
  the average of the two; a bank's is its share count alone.
- **Own history**: `wl refresh history` fetches ten years of monthly closes and ECB rates;
  `valuation_history` values each month-end on the annual report that was out by then.
  A company needs three years of month-ends (and so several fiscal years of figures; type
  missing years into `financials/<slug>.yaml`). A cyclical industry is compared on
  enterprise value over the average EBITDA of up to five years, so a peak year does not
  look cheap.
- **Industries** live in `industries/<key>.yaml` (gitignored); `industries.example/`
  explains each field. A file names the watchlist companies in a narrow industry, the
  multiple it is valued on (EV/EBITDA, P/E for banks, EV/Sales for loss-makers, price to
  net cash for early-stage companies that live on the cash they raised), five to eight
  listed peers by Yahoo symbol, and two readings kept apart: the long-term trend and the
  hype cycle, each with dated, sourced evidence.
- **Price to net cash** is the market cap over cash and short-term investments less debt;
  below 1 a share trades below the cash its company holds. The company's own comes from its
  latest filed balance sheet, its peers' from Yahoo or their typed reports. It has no
  aggregated industry average and, for now, no own-history comparison.
- **Progress** (the `progress` table): an emerging company's latest fiscal year against
  the one before, on fixed thresholds. Revenue growth scores 0 at 20% and a point for each
  20% more; gross margin a point for each 5 percentage points gained; the change in
  operating profit for each unit of revenue added a point for each 0.25 (below 0, costs
  grew faster than revenue); and the cash burn a point for each 25% it fell (free cash flow
  turning positive scores +2). The part is their average. A pre-revenue company's is the
  record of its checks instead: all passed +2, all failed -2, partly counting half.
- **Funding** (the `funding` table): a company burns cash when it makes an operating loss
  and cash goes out of its operations over the same period. The burn is capex less
  operating cash flow, over the trailing twelve months where filed interim reports give
  all three figures, else the latest fiscal year; the runway is the cash and short-term
  investments of the newest filed balance sheet over a year's burn. Two years scores 0,
  each year less counts a point against (down to -2), each year more a point for, up to
  +1: a long runway is no reason to buy. A bank (an industry valued on P/E) has no funding
  part, since its operating cash flow is its trade.
- **Dilution** (the `dilution` table): the weighted average basic shares of each fiscal
  year, on today's share basis so a split is not growth, against the year before and
  three years before. A year that began before the listing is no base, since its average
  holds the pre-listing shares for part of the year. The part reads the faster of the two
  rates: 10% a year scores 0, each 10% more a point against (down to -2), a flat count +1.
  A long runway bought by issuing shares scores well on funding and badly here.
- **Peers**: `wl refresh peers` fetches Yahoo's raw amounts (market cap, EBITDA, debt,
  cash, profit, revenue) for every peer and watchlist company into `raw_listing_figures`
  (with a `source` column, so another provider can fill it too). Every multiple is worked
  out in one view, `listing_multiples`, with ECB rates: Yahoo's own ratios are wrong for a
  stock quoted in one currency that reports in another. Yahoo's EBITDA also follows other
  definitions for some companies, so a peer can carry a `reported:` block of figures from
  its annual report. Once three peers in an industry have one, the industry is compared on
  reported figures (today's market cap over the reported year; equity-accounted stakes
  and short-term investments, when typed, come off the enterprise value as ours do, and
  typed one-off gains off the EBITDA), the company on its own latest annual report,
  or on its trailing filings when no annual report gives today's share count, as after a
  spin-off. Until then the comparison on trailing figures counts only where the company's
  trailing multiple is within 25% of its own report (`peer_valuation.trusted`). With too few
  usable peers the aggregated industry average stands in at half strength. The part counts
  on a log scale, a point for each 1.25 times: 0.8 times the median is +1 and 1.25 times
  -1, so half the median counts as far for as double the median against. Where the
  industry has an aggregated average, a peer reading counts only as far as the average
  agrees: nothing when the two point opposite ways, else the weaker of the two, so one peer
  more or less cannot flip a verdict on a thin median.
- **Aggregated industry averages**: `wl refresh benchmarks` downloads the regional
  industry tables of Aswath Damodaran (NYU Stern), shown beside the peer median. They are
  updated each January, and the peers part's reason names the month of the averages it
  cites. Credit: Aswath Damodaran, Stern School of Business, New York University
  (pages.stern.nyu.edu/~adamodar).

It is a screen on your research and filed figures, not a finished valuation.

#### A verdict that moves

When a company's verdict crosses a line (hold to buy, sell to hold and so on),
`marts.verdict_changes` says so, read from the score log: one row per company and logged day
whose verdict differs from the day logged before, with the part that moved the score most and
by how many points. Two marts show how much the new verdict rests on.
`marts.score_fragility` gives, for each logged day, each part's points and the score had that
part scored zero, and marks (`crosses`) a part without which the score would fall on the other
side of the buy or sell line. `marts.peer_sensitivity` gives, for a company compared on its
peers, the lowest and highest peer median with any one peer left out (`marts.peers_compared`
holds the peers the median is taken over), and the company's multiple against each. The
`score` tool shows both, the first for the score as last logged.

The latest crossing stands as a `challenge_due` signal until a bear-case review, a review
whose only job is to argue against the move, is on file under `challenges:` in the company's
research file, dated on or after it. While the latest such review found the verdict fragile
or an artefact, `verdict_fragile` keeps it in view. A challenge never changes a score: an
artefact is fixed at its cause, the data or the rule.

### Trials and sector series

Two more sources feed `signals` and the research round, never the decision score.

- **Clinical trials** (`wl refresh trials`): give a company `trials_sponsor` in its watchlist
  entry, its name exactly as ClinicalTrials.gov gives the lead sponsor (search the registry
  by sponsor and copy it from a study). The job reads the registry's free API and keeps the
  studies led by that name, ignoring case: the registry's search matches words anywhere in
  a name, so it also finds a subsidiary's studies, which are left out. A company without
  the field is skipped, and a name no study carries is skipped with the names the search
  found. Every version of a trial the registry posts is kept (`raw_trials`), and `trials`
  sets each beside the one before (`latest` marks where a trial stands now). `signals`
  gets a `trial` row when a trial's status changed (`trial_status`), its primary completion
  moved by more than 30 days (`trial_date_moved`, both dates in the title) or its first
  results were posted (`trial_results_posted`), dated by the registry's update; a trial's
  first stored version gives none. A running trial's estimated primary completion is a
  calendar event (source `clinicaltrials`), replaced from today on at each refresh, so it
  moves when the estimate does.
- **Sector series** (`wl refresh series`): an industry file may name the market series its
  industry moves with under `series:`, a Yahoo symbol and a name each (see
  `industries.example/`): a commodity future such as copper, or a fund standing in for a
  price nobody publishes free, marked "(proxy)" in its name. The job fetches their daily
  closes for `WL_PRICE_HISTORY_DAYS` days into `raw_series_closes`, kept apart from the
  peers' and the index's month-ends; one symbol failing is reported and the rest go on.
  `series_moves` gives each series' last close and its change over 1, 3 and 12 months (21,
  63 and 252 closes), and `signals` adds a standing `industry` row, `series_move`, to every
  company of an industry whose series moved 15% or more in a month.

### Track record

Every refresh logs each company's score, verdict and part scores (`score_log`,
`score_part_log`, one entry per day). The log is history: it is never rewritten, and a
company that leaves the watchlist keeps its rows, so a Buy that went wrong and was dropped
still counts. `wl refresh history` also fetches ten years of monthly closes for every peer
and for a world index fund in EUR (`WL_BENCHMARK_INDEX`, iShares Core MSCI World), with
dividends reinvested.

- Each company's last score of a month is measured from that month-end over 3, 6, 12, 24 and
  36 months (`marts.return_horizons`): its return against the median of its industry's peers
  (each in its own currency) and, in EUR, against the index (`marts.score_outcomes`).
- `marts.track_record` sums the verdicts up by bet, a position or a small bet (what the
  score's ruleset was then): the average excess return and, for positions, how often a buy
  beat the benchmark or a sell lagged it. Most small bets lose and a few pay for the rest, so
  for them the share that won says little: the record shows the average return, with equal
  stakes the gain of all of them together, and the largest single loss.
  `marts.part_record` shows for each part whether a higher
  part score went with a better return (the rank correlation within each month, averaged),
  apart for each `scale_version`, so points logged before a part's scale changed are never
  mixed with points after.
  Logged part scores let the past be re-scored with other weights.
- `marts.history_backtest` tries the own-history part on the past ten years, each month
  against only the months before it, and `marts.measured_backtest` the parts graded from
  filed figures (quality, strength, progress, dilution), each month on the latest annual
  report out by then (90 days after the fiscal year end), with today's thresholds. They are
  early reads with a bias: these are companies chosen today, and a weak company that is on
  the list today is often one that recovered. Read them for a part that points the wrong way
  for years, never to tune a threshold.
- `marts.composite_backtest` puts those parts together each month on the weights of the
  company's ruleset today, the weights of the parts missing shared among the rest, so
  `marts.part_record` tests the weighting as well as each part (part `composite`; its scores
  sit near zero, so read its rank correlation). Our view, the peers and the industry readings
  have no past on file and stay out of it, and it is no ground for changing a weight.
- `marts.view_record` measures our view from the first research round on, before the score
  log began: what followed each review that strengthened, weakened or mixed it, from the
  review's month-end. It covers few reviews, and a month-end can fall weeks after the news
  the review reacted to.

Below twelve months of outcomes the numbers are mostly noise (`meaningful` is false); the
weights should not change on them.

## Outputs

**`exports/valuation.json`**, one row per company: latest price and date, 52-week low, high and
position in the range, market cap (bn, quote currency), P/E, EV/EBITDA, FCF yield, net
debt/EBITDA, operating margin, whether any debt was tagged (`debt_reported`), and the basis of
the ratios: `ttm` or `annual`, with the end of the period they cover (`fin_period_end`) and
where trailing figures come from (`ttm_source`: `filed` 10-Qs or `yahoo` quarters).

**`exports/financials.json`**, one row per company and fiscal year: revenue, operating income,
operating margin, net income and free cash flow, in the reporting currency, scaled to bn or m
per company.

## Ask Claude about your watchlist

`wl mcp` is an MCP server (stdio) over the local database. Claude Code picks it up from the
committed `.mcp.json` when you open this repo: approve the `watchlist` server, then ask things
like "which companies have net cash and trade below 10× EV/EBITDA?".

| Tool | What it returns |
|---|---|
| `companies` | the watchlist entries from `watchlist.yaml`, optionally one group |
| `valuation` | price, 52-week range, market cap and ratios, as in `valuation.json` |
| `signals` | what deserves attention: price, fundamental, insider and filing events and conditions per company, results dates ahead, and research notes due a review |
| `research` | your view of each company from `research/<slug>.yaml`: since when, the last review, open checks, last and next results days |
| `thesis` | one company's thesis in full: the checks, the reviews newest first and the dates ahead |
| `scores` | every company ranked by its decision score, with the verdict (buy, hold, sell) and the main reasons |
| `score` | one company's score in full: each part and its reason, its own valuation history, its peers, and how far the verdict rests on one part or one peer |
| `industries` | the narrow industries, with the long-term trend and the hype reading and their evidence |
| `track_record` | how accurate the scores have been: verdicts by bet and parts against peers and a world index, and the parts tried on the past |
| `positions` | what you hold, from `trades.yaml`: shares, average cost, value and gain per position in its currency and in EUR, your view of it, the total, and the size limits of small bets |
| `trades` | your trades, oldest first, with the position and cost each leaves and what each sell realised |
| `add_trade`, `add_trades`, `remove_trade` | record a buy or sell you report in `trades.yaml` (or several at once), or take one back |
| `reconcile` | compare a broker's trades, holdings and watchlist (read through its own connector) with yours; changes nothing |
| `financials` | one company's annual figures in millions of its reporting currency, plus the TTM figures `valuation` uses |
| `prices` | daily closes and volumes for the last N days (a year by default) |
| `gaps` | figures missing from each company's latest fiscal year, or a year out of date |
| `describe` | the tables and views, their grain, units and columns |
| `query` | one read-only DuckDB `SELECT`, at most 500 rows |
| `chart` | a `SELECT` plus a Vega-Lite spec: draws any chart from the query's rows |
| `refresh` | runs `wl refresh` (all or one job) and returns its report |
| `lookup_company` | searches the SEC ticker list and GLEIF for a company's CIK, LEI, ISINs and fiscal year end |
| `add_company` | adds an entry, fetches its data and publishes it (see below) |
| `update_company` | replaces an entry, for example to add an LEI or switch the price source |
| `remove_company` | removes an entry and its stored prices and financials |

**The list is live.** Ask "add NVIDIA to my watchlist" and Claude looks up the identifiers,
then calls `add_company`. That writes the entry into `watchlist.yaml` after the last company in
its group, fetches its prices and financials (plus FX for a new currency), rebuilds the marts
and rewrites `exports/`, so the company shows up in `valuation` and in the dashboard JSON within
a minute or two. If its prices cannot be fetched, usually a wrong ticker or ISIN, the add is
undone and Claude gets the reason. Edits keep your comments and layout, and the previous version
is saved as `watchlist.yaml.bak`. A `financials: manual` company still needs its
`financials/<slug>.yaml`; the result says so. The result also gives the company's profile
(`marts.profile`): established, emerging or pre-revenue, screened from its last three fiscal
years. Where the figures misread a company, `strategy:` in its entry overrides the screen.

**Estimates and short interest.** Two more Yahoo sources (yfinance, the `yahoo` extra) feed
`signals` and the research round's data brief. Neither reaches the decision score.
`wl refresh estimates` stores the day's analyst consensus for earnings per share and revenue
(this and next quarter, this and next fiscal year; Yahoo's `0q`, `+1q`, `0y`, `+1y`) in
`raw_estimates`, one snapshot per day, and each reported quarter's earnings per share against
the consensus before it in `raw_surprises`. The `estimates` view shows the newest snapshot
and its revision against the newest snapshot a month or more older. Yahoo's labels move on at
each period end, so two snapshots count as the same period only when their year-ago figures
agree. A revision therefore needs a month of daily snapshots, and there is none across a
roll. The `surprises` view dates each quarter by its results day from the calendar. A listing
without estimates, such as a fund, is skipped. `wl refresh shorts` stores the short interest
of US listings per settlement date in `raw_short_interest`: the shares sold short, their share
of the float and the days to cover, plus the share count of the month before. Other listings
publish none and are skipped. The `short_interest` view gives each company's newest settlement
and its change since the one before. In `signals`, category `estimates` has `results_beat` and
`results_miss` for a quarter 5% or more above or below the consensus, and `estimates_cut` and
`estimates_raised` (standing) when this fiscal year's revenue or EPS consensus moved 5% in a
month with three or more analysts. Category `price` gains `short_interest_high` (standing) at
10% of the float and `short_interest_jump` when 25% more shares are sold short than at the
settlement before, once 5% of the float is.

**Signals.** Ask "what's new in my watchlist?" and Claude starts from `signals`: one row per
thing worth a look, computed from the stored data whenever the marts build.
- price: the close crossing its 200-day average, a golden or death cross, or a new 52-week
  high or low (dated events); a drawdown of 20% or more, a monthly move of 15% or more, or
  volume twice its usual level (conditions as of the latest close);
- fundamental: revenue falling or growing, or the operating margin moving, in the latest
  fiscal year and over the latest twelve months. The limits follow the kind of company
  (see [The decision score](#the-decision-score)): for an established one revenue down 5% or
  up 15% and a margin moving 2 points; for an emerging one any fall, a rise of 50% and
  10 points; none for a pre-revenue company. The twelve months are compared with the twelve
  months a year before where the company's own interim reports give both (with a 10-Q
  history of two years), otherwise with the latest fiscal year (dated by the last quarter,
  so they can change after every results day). `revenue_accelerating` or `revenue_slowing`
  when the latest quarter's growth on the same quarter a year before runs 10% (emerging:
  20%) ahead of or behind the twelve months'. `turned_profitable` and `cash_flow_positive`
  for twelve months (or a fiscal year) in operating profit or with operating cash coming in
  after twelve months without; `burn_falling` or `burn_rising` for a company burning cash
  whose burn moved 25% or more on the year before; `leverage_high` for net debt above 4
  times EBITDA, and `cash_conversion_low` for operating cash flow below net income in each
  of the last three fiscal years (neither for a bank); `dilution` for a share count up 10%
  or more in the latest fiscal year;
- insider: every open-market buy, and one person's open-market sales in a month once they
  reach €250k (US Form 4s, saying whether a 10b5-1 plan made them, and German directors'
  dealings from BaFin); `insider_cluster` when two or more insiders buy in the open market,
  each buy within 90 days of the one before; Oslo and Nasdaq Nordic insider notices,
  without amounts;
- filing: each 8-K with its items named (results, officer change, deal ...), a new 10-K, 10-Q,
  20-F or 40-F, 13D/13G filings by holders of 5% or more, and `offering` for a registration
  of new securities (S-1, F-1), a shelf to sell from later (S-3, F-3) or the prospectus of an
  offering under way (424B1, 424B4, 424B5); for Oslo and Nasdaq Nordic
  listings, inside information, financial reports, major-shareholding notices and other
  announcements (not invitations, buy-back reports or share counts). Each links its source;
- calendar: results days and ex-dividend and dividend dates from Yahoo Finance. `signals`
  shows them up to `ahead` days on (30 by default), so "who reports in the next two weeks?"
  is one call. Yahoo's dates are estimates, and once a company has reported Yahoo keeps that
  day until it knows the next one, so a past results row is the day it reported;
- research: from your notes, a review that strengthened, weakened or mixed a thesis, an open
  check falling due, and `review_due`, a standing row for a company that reported after its
  last review;
- position: from your trades and notes together. For a company you hold: a review that moved
  its thesis while you held it (`holding_weakened`, `holding_mixed`, `holding_strengthened`),
  a check that failed or only partly passed (`holding_check_failed`, `holding_check_partly`),
  and `holding_down` or `holding_up`, standing rows for a holding 15% below or 30% above its
  cost. `small_bet_over_limit` stands for a small bet that cost more than 2% of your capital,
  and `small_bets_over_cap` when all of them together cost more than 20%;
- score: the decision score's verdict (see [The decision score](#the-decision-score)), `buy`
  or `sell` as a standing row; `held` tells "consider adding" from "consider buying" (for a
  small bet, "add on proof" from "start small"). `challenge_due` stands from the day a
  company's verdict last moved until a bear-case review answers it, and `verdict_fragile`
  while that review found the verdict fragile or an artefact (see
  [A verdict that moves](#a-verdict-that-moves)).

Every row also says whether you hold the company (`held`); those rows come first, and
`signals(held=true)` lists only them.

The thresholds sit at the top of `transform/models/signals.sql`, and the detail behind them is
in the `price_signals`, `fundamental_signals`, `year_on_year`, `insider_trades`, `calendar`,
`research`, `positions` and `trades` views and `raw_filings`, `raw_reviews` and `raw_checks`.

**Charts.** In Claude Desktop, `prices`, `financials` and `valuation` render as charts in the
conversation, through [MCP Apps](https://modelcontextprotocol.io/specification/draft/extensions/apps):
- a price line with 1M/3M/1Y ranges;
- revenue bars with the operating margin, and net income against FCF, with a TTM bar showing
  the figures that are trailing;
- a sortable valuation table with one ratio drawn across all companies.

For anything else ("P/E against FCF yield as a scatter"), Claude calls `chart`. The server runs
the query, and the chart shows only those rows, so Claude never types the numbers. Desktop asks
once before it shows a server's views. The views are one self-contained page built from `ui/`
by `just ui`; it loads nothing from the network and cannot fetch
anything. Until it is built, Desktop shows a note saying so. Claude Code does not draw the
views and gets the same results as text.

Every read opens its own read-only connection and closes it again, so `just refresh` in a
terminal still works while Claude is connected. `query` runs on a connection that cannot write
or open files. Only `refresh` and the four list tools change anything; Claude Code asks before running them.

For Claude Desktop, add this to `claude_desktop_config.json` (Settings → Developer → Edit
Config), then quit and reopen the app. `--directory` makes the repo the working directory, so
`.env`, `data/` and `watchlist.yaml` resolve. Desktop does not read your shell's `PATH`, so give
the full path to `uv` (`which uv` prints it):

```json
{
  "mcpServers": {
    "watchlist": {
      "command": "/Users/you/.local/bin/uv",
      "args": ["run", "--quiet", "--directory", "/path/to/watchlist-data", "wl", "mcp"]
    }
  }
}
```

Use the absolute path to `uv` (`which uv`) if Desktop cannot find it.

## Quick start

```sh
# needs uv (https://docs.astral.sh/uv/), just (brew install just), and Node 24 with pnpm
# for the chart views
cp .env.example .env        # set WL_SEC_USER_AGENT to "<your name> <your email>"
cp watchlist.example.yaml watchlist.yaml   # then edit it to list your companies
just sync                   # Python 3.13 + dependencies from uv.lock, and ui/ from pnpm-lock.yaml
just ui                     # build the chart views Claude Desktop shows
uv run wl companies         # what is tracked and where each company's data comes from
just resolve-ids            # print missing LEIs (needed for ESEF filings), paste into watchlist.yaml
just refresh                # fx, prices, financials, filings, insiders → data/watchlist.duckdb
just export                 # exports/valuation.json, exports/financials.json
```

`just refresh prices` (or `fx`, `financials`, `filings`, `insiders`) runs one job. Explore the data with
`duckdb data/watchlist.duckdb` and `SELECT * FROM valuation`.

To refresh every day on a Mac, `just schedule` installs two launchd jobs that run from this
checkout: `wl refresh` at 07:00 local time, after New York's close and before Europe opens,
and the late pass, `wl refresh prices --stale`, at 13:00 (`just schedule 6 12` picks other
hours). Yahoo posts some European venues' daily bars hours after the others, so the morning
run can miss the last close of a few companies. The late pass fetches prices again only for
the companies whose newest close is older than the last weekday, then rebuilds the marts; with
every close in it prints `every close is in` and rebuilds nothing. A public holiday makes a
company look stale, and the pass then fetches nothing new. The jobs log to
`~/Library/Logs/watchlist-data/refresh.log` and `refresh-late.log`; each run ends with a line
`refresh finished <UTC time>: <n> jobs, <n> failed`, so a run that stalled has none.
`just unschedule` removes both jobs. The track record measures each company's last logged
score of a month, and a month without a refresh cannot be logged afterwards.

Both jobs run under `caffeinate -i`, which keeps the Mac from idle-sleeping while one runs.
A Mac asleep at the hour runs the job when it wakes. To wake it for the morning refresh,
`just schedule` prints a line for you to run once, as it needs your password:
`sudo pmset repeat wakeorpoweron MTWRFSU 06:55:00` (five minutes before the hour);
`pmset -g sched` shows it.

`wl status` says how fresh the store is: each raw table's newest fetch (UTC) and the newest
close, with how many companies on the list have it.

With Docker: `docker compose run --rm refresh`, then `docker compose run --rm export`. The
watchlist is not baked into the image; compose mounts your `watchlist.yaml`. The same image runs
on a Mac and on a VPS.

## Commands

| Command | What it does |
|---|---|
| `wl refresh [all\|fx\|prices\|financials\|statements\|filings\|insiders\|calendar\|research\|trades\|history\|industries\|peers\|benchmarks]` | fetch data (`statements` Yahoo's quarterly income statements for companies without 10-Qs, `research`, `trades` and `industries` reload your files, `history` ten years of monthly closes (also of the peers and the benchmark index), `peers` Yahoo's figures for the peers, `benchmarks` the aggregated industry averages), then rebuild the marts |
| `wl export` | write the dashboard JSON files |
| `wl mcp` | serve the data to Claude over MCP (stdio) |
| `wl gaps` | concepts missing from each company's latest fiscal year, and years out of date |
| `wl companies` | list companies with their identifiers and sources |
| `wl resolve-ids` | look up missing LEIs on GLEIF for ESEF companies |
| `wl unmapped <slug>` | the company's most frequent tags that `concepts.py` does not map yet |
| `wl refresh prices --stale` | the late pass: prices again for the companies without the last weekday's close; nothing rebuilt when every close is in |
| `wl status` | each raw table's newest fetch, and the newest close with how many companies have it |

## Configuration

Settings come from environment variables or `.env`, all prefixed `WL_`:

| Variable | Default | Notes |
|---|---|---|
| `WL_SEC_USER_AGENT` | placeholder | SEC asks for `"<name> <email>"` |
| `WL_TWELVEDATA_API_KEY` | unset | needed for US prices; without it those companies are skipped |
| `WL_STORAGE` | `duckdb` | `ducklake` (SQLite catalog with Parquet files) does not work yet, see below |
| `WL_DATA_DIR`, `WL_EXPORT_DIR` | `data`, `exports` | |
| `WL_WATCHLIST_PATH` | `watchlist.yaml` | |
| `WL_MANUAL_DIR` | `financials` | hand-entered figures (`financials: manual`, or years a filer's filings lack) |
| `WL_RESEARCH_DIR` | `research` | your research notes, one `<slug>.yaml` per company |
| `WL_TRADES_PATH` | `trades.yaml` | your own buys and sells |
| `WL_PRICE_HISTORY_DAYS` | `400` | days of price and FX history fetched on each refresh |
| `WL_VALUATION_HISTORY_YEARS` | `10` | years of monthly closes and FX rates behind the multiples' own history |
| `WL_INDUSTRIES_DIR` | `industries` | industry files, one `<key>.yaml` per narrow industry |
| `WL_BENCHMARK_REFRESH_DAYS` | `30` | a region's aggregated industry averages are fetched again after this many days |
| `WL_BENCHMARK_MAX_AGE_DAYS` | `400` | a region whose newest averages are older than this after a fetch is reported as failed (the new year's file did not come); its averages are kept |
| `WL_BENCHMARK_INDEX` | `IWDA.AS` | the Yahoo symbol of the index fund (in EUR, dividends reinvested) the track record compares verdicts with |
| `WL_FILINGS_HISTORY_DAYS` | `365` | days of SEC filings and Form 4s fetched |
| `WL_HTTP_TIMEOUT_S` | `30` | |

## Sources

| Data | Source | Coverage | Key |
|---|---|---|---|
| FX | ECB reference rates via Frankfurter | all currencies on the watchlist | none |
| SEC financials | SEC EDGAR company facts (10-K, 20-F, 40-F) | SEC filers, including foreign issuers filing 20-F or 40-F | none, User-Agent required |
| SEC filings | EDGAR submissions: 8-K, 6-K, 10-K/Q, 20-F, 40-F, 13D/13G, S-1, S-3, F-1, F-3, 424B1/4/5 | companies with a CIK | none, User-Agent required |
| Insider trades | EDGAR Form 4 XML, one request per new filing | US domestic filers (foreign issuers file no Form 4) | none, User-Agent required |
| Directors' dealings | BaFin database, CSV export by ISIN | German issuers (ISIN starting DE) | none |
| Oslo announcements | Oslo Børs NewsWeb API, by ticker | Oslo listings (XOSL) | none; unofficial |
| Nordic announcements | Nasdaq Nordic news API, by issuer name from GLEIF | Copenhagen, Stockholm, Helsinki, Iceland listings | none; unofficial |
| ESEF financials | ESEF filings via filings.xbrl.org | EU/EEA issuers that file in ESEF | none |
| US prices | Twelve Data `time_series` | US listings | free API key (8 req/min, 800/day) |
| European prices | Yahoo via yfinance (`yahoo` extra) | any exchange Yahoo covers | none; unofficial, personal use |
| Results and dividend dates | Yahoo's calendar via yfinance (`yahoo` extra) | any company with a Yahoo symbol; estimates | none; unofficial, personal use |
| Monthly closes and splits | Yahoo via yfinance (`yahoo` extra): each month's last daily close | any company with a Yahoo symbol, ten years back | none; unofficial, personal use |
| Quarterly income statements | Yahoo via yfinance (`yahoo` extra): revenue, operating income, net income and D&A, per quarter and fiscal year | companies that file no 10-Qs; used only where Yahoo's fiscal year agrees with the annual report | none; unofficial, personal use |
| Peer figures | Yahoo via yfinance (`yahoo` extra): raw amounts only | any listed company with a Yahoo symbol | none; unofficial, personal use |
| Industry averages | Aswath Damodaran, NYU Stern: regional industry tables (`benchmarks` extra) | about 95 industries in 8 regions, yearly | none; credit requested |
| Industries | `industries/<key>.yaml`, written by you | the industries you define | none |
| Research notes | `research/<slug>.yaml`, written by you | any company you keep notes on | none |
| Trades | `trades.yaml`, written by you or by Claude's `add_trade` and `add_trades` | companies on the watchlist | none |
| Euronext prices | live.euronext.com price history download | Amsterdam, Brussels, Dublin, Lisbon, Milan, Oslo, Paris (needs the ISIN) | none |
| Manual financials | `financials/<slug>.yaml`, typed in from the annual report (and, optionally, interim periods) | any company, alone or for years and interim periods its filings lack | none |
| LEI lookup | GLEIF | all | none |

Some countries' filings are not on filings.xbrl.org (Germany, for example). Mark those companies
`financials: manual` and enter their figures by hand (see [Your watchlist](#your-watchlist)).
An XBRL figure always wins over a manual one for the same year.

## Layout

```
watchlist.example.yaml  example companies; copy to watchlist.yaml (gitignored) and edit
financials.example/     a hand-entered financials file; copies go in financials/ (gitignored)
research.example/       a research notes file; copies go in research/ (gitignored)
trades.example.yaml     example trades; copy to trades.yaml (gitignored) and list your own
industries.example/     an industry file; copies go in industries/ (gitignored)
launchd/refresh.plist   the launchd job `just schedule` fills in twice on macOS: refresh, late pass
src/wl/
  config.py             typed watchlist model (Pydantic)
  settings.py           WL_* environment settings
  models.py             records passed from sources to storage: FxRate, PriceBar, Fact, ...
  sources/              one module per source; each returns typed records
    base.py             the Provider protocol every per-company source implements
  http.py               shared httpx client with retries
  store.py              DuckDB / DuckLake storage and raw tables
  concepts.py           US-GAAP and IFRS tags mapped onto one concept set
  transform/            SQLMesh project: models/ (the marts) and external_models.yaml
  marts.py              builds the marts with SQLMesh
  pipeline.py           refresh jobs and their wiring; one company failing never stops the rest
  export.py             dashboard JSON
  mcp_server.py         MCP tools: read the marts, look up and change the list, refresh
  live.py               list changes that fetch, publish, and roll back on failure
  watchlist_file.py     edits watchlist.yaml in place, keeping its comments and layout
  cli.py                `wl` command
  ui/                   the built chart views (gitignored; `just ui` writes them)
tests/                  offline tests with recorded fixtures
ui/                     chart views for Claude Desktop: React, TypeScript, Vega-Lite, Vite
  src/host.tsx          connects to the MCP host: tool result and theme
  src/components/       header, segmented control, Vega chart
  src/views/<view>/     per tool: schema.ts (zod), spec.ts (Vega-Lite specs, tested), the view
```

## Development

`just check` runs what CI runs: Ruff format and lint (all rules), basedpyright in strict mode,
Astral ty (informational while in beta), and pytest with coverage ≥ 85%; then, in `ui/`,
Biome (format and lint), `tsc` in strict mode, Vitest, and the Vite build. CI also builds the
Docker image. Install the git hooks once with `uvx prek install`. Renovate keeps dependencies
and the lockfile current.

pytest runs on one worker per core (pytest-xdist), as most of a test's time goes into DuckDB
planning the marts' stacked views. `just test -n 0 tests/test_x.py` runs in one process, which
is quicker for a few tests (each worker builds the marts first).

A few rules hold the design together:

- Sources return typed records from `wl.models`; storage and SQL never see raw API payloads.
- Money stays in the company's reporting currency in `raw_facts` and `fin_annual`, and in the
  trade's currency in `raw_insider_trades`. Currency conversion happens only in the marts
  (`valuation.sql`, `insider_trades.sql`), using ECB rates.
- A company's data source is chosen in `watchlist.yaml`, never by branching on slugs in code.
- Tests never touch the network: HTTP is mocked with respx and payloads live in `tests/fixtures/`.

Adding a source means writing a class in `src/wl/sources/` with a `fetch(company)` method that
returns records from `wl.models`, and registering it in `build_jobs` (`pipeline.py`): under
its `watchlist.yaml` name for prices and financials, or in `signal_sources.py`, which picks
the filings and insider source from the company's CIK, ISIN and listing. If the company lacks
the identifier the source needs, `fetch` raises `MissingIdentifierError` and the company is
skipped.

When a company reports a tag the mart misses, `uv run wl unmapped <slug>` lists the candidates;
add the tag to `concepts.py`.

## Roadmap

The target stack is dlt → DuckLake → SQLMesh → Dagster, adopted piece by piece without
changing the data:

- **Milestone 1:** typed loaders (plain httpx with Pydantic validation instead of dlt), SQL
  views, and a CLI to run from cron or launchd.
- **Milestone 2 (done):** hand-entered figures for `manual` companies, a Euronext price
  provider, trailing twelve months from 10-Qs, and SQLMesh models in place of the SQL views.
- **Milestone 4 (done):** an MCP server (`wl mcp`) so Claude can read the marts, keep the
  watchlist up to date, and run a refresh.
- **Next:** milestone 3, Dagster webserver and daemon for scheduling, and making DuckLake
  storage work (the raw tables' primary keys and upserts need replacing).

## Data caveats

The first live run confirmed the SEC and ESEF loaders, the LEI-based filings.xbrl.org filter
and the price providers. What remains worth knowing:

- **Positions**: the EUR cost of a trade needs an ECB rate on or before its day. Rates are
  kept from the first refresh on (400 days back at that point), so a trade typed in from
  further back has no EUR cost unless you give it an `eur_rate`. Removing a company from the
  watchlist while `trades.yaml` still lists its trades makes `refresh trades` fail until you
  take them out of the file.
- **Multiples over time**: `valuation_history` prices each month-end with the annual report
  that was out by then (taken as 90 days after the fiscal year end), so it needs several
  fiscal years of figures; a company with one year has a history of months, not years.
  Share counts filed before a split are brought onto today's basis by finding the year the
  filings were restated (`share_basis`); a split shortly after a large share issue could be
  misread, so check `share_basis` when a history looks broken.
- **LEIs**: ESEF companies without an LEI are skipped until you paste in the output of
  `just resolve-ids`. When GLEIF has no ISIN mapping, search GLEIF by the legal name.
- **Gaps**: after a refresh, `just gaps` lists the concepts missing from each company's
  latest year, and marks that year out of date once the next annual report is overdue
  (16 months after the year ended). `wl unmapped <slug>` shows candidate tags to add to
  `concepts.py`; tags under a company's own prefix that many filers share can be mapped with
  `ANY_TAXONOMY`.
- **Share counts**: most ESEF filers tag diluted EPS but not the share count, so
  `fin_annual` derives it as net income / diluted EPS. Market caps use the diluted weighted
  average of the latest quarter for 10-Q filers and of the last annual report for everyone
  else, so they are approximate after buybacks or issuance.
- **Debt**: companies without borrowings usually tag no debt at all. The valuation counts
  missing debt as zero once cash is reported and exports `debt_reported` so the dashboard
  can mark it; `just gaps` still lists it. Lease liabilities are not counted as debt.
  Filers tag borrowings at different levels (all borrowings, long-term debt with its current
  portion, or non-current and current parts, with short-term borrowings and commercial paper
  sometimes inside a total and sometimes beside it); `marts.balance_sheet` counts each
  borrowing once, and only there.
- **Short-term investments** (deposits and securities held as cash outside cash and
  equivalents) come off net debt as cash does, so a company holding most of its money in
  them does not look dearer than one holding cash. A filer's own line counts (the largest,
  where it tags several), else its cash-and-short-term-investments line less its cash;
  long-term investments and equity stakes never do. Peers carry them when typed.
- **Below net cash**: when cash and short-term investments less debt exceed the market cap,
  the enterprise value is negative. The market then values the business below nothing, the
  cheapest a price can be, so the peer comparison scores it at the cheap end (its reason
  says so), and a peer like that counts in its industry's median. An industry whose median
  is below zero is no yardstick: the broad average stands in.
- **filings.xbrl.org lags**: it can take months after publication for an annual report to
  appear there, and some never do (it has added no Luxembourg filing since May 2025). When
  `just gaps` marks a year out of date, switch a company that also files a 20-F to `sec`, or
  type the missing year into `financials/<slug>.yaml`; filed figures replace it once they
  appear.
- **Ratio basis**: `pe_ttm` and the other ratios are trailing twelve months (`basis = ttm`)
  for companies that file 10-Qs, and for the others where Yahoo's last four quarters can be
  trusted: Yahoo defines some lines its own way, so a line is used only when Yahoo's figure
  for the latest fiscal year is within 1% of the annual report's (`interim_ttm` says why one
  is not). Yahoo gives revenue, operating income, net income and D&A; cash flow and the
  balance sheet stay the annual report's. Everyone else is valued on the last annual report
  (`basis = annual`). Within a TTM row, a figure without a trailing value keeps its annual
  value and `ttm_figures` lists the trailing ones. The operating margin, EBITDA and free
  cash flow never mix periods: each is trailing only when all its parts are, and the fiscal
  year's otherwise. EBITDA is also the fiscal year's when that year has write-downs or typed
  one-off gains, or the year to date has write-downs: a 10-Q's write-downs are detected,
  never summed. Yahoo's quarters never reach the decision score: the multiples' history and
  the peer comparison use the reported figures.
- **Companies without revenue** (a clinical-stage biotech, an early-stage developer) have
  no P/E, EV/EBITDA or EV/Sales. An industry file can value them on price to net cash
  instead; once three peers hold net cash, that gives the
  valuation part a verdict needs. Until then their score gives no verdict; the thesis, the
  funding part and the industry readings still count.
- **Insider trades**: the first `refresh insiders` fetches a year of Form 4s, one request
  each at most ten a second (about two minutes for 300); later runs fetch only new ones. An
  amended Form 4 (4/A) replaces the original's lines for the same person and day. Most US
  insider sales run under 10b5-1 plans set up months ahead, so they say less than a buy.
  Values in EUR use the latest ECB rate, not the one on the trade date.
- **European insiders and announcements**: BaFin reports a money volume, not a share count, so
  shares are volume ÷ price and zero-priced rows (share awards) are left out. Oslo and Nasdaq
  Nordic insider notices carry no amounts in the list, only a link. Issuers file the same kind
  of news under different exchange categories, so filings are classified loosely. Not covered
  yet, as no free bulk export was found: Dutch (AFM) insiders and announcements, German
  announcements, and short interest. The HTTP client trusts the OS certificate store, which
  BaFin's certificate chain needs.
- **User-Agent**: the SEC asks for a name and email (`WL_SEC_USER_AGENT`); only SEC hosts get
  it. Every other source sees just "watchlist-data (personal research)".
- **DuckLake** storage does not work yet: DuckLake has no primary keys, which the raw tables
  and their upserts rely on. Keep the default `WL_STORAGE=duckdb` for now.
- **DuckDB 1.x**: SQLMesh supports DuckDB 1.x only, so it is pinned below 2. A database file
  written by DuckDB 2 cannot be opened; move it aside and run `just refresh`.
