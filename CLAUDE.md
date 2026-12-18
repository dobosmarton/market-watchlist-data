# watchlist-data: notes for Claude

- Python 3.13, uv, src layout (`src/wl`). Run everything through `uv run` or `just`.
- Before finishing any change, run `just check` (ruff format, ruff check, basedpyright strict,
  ty, pytest with coverage ≥ 85%). All must pass; ty is informational. pytest runs on one
  worker per core; pass `-n 0` to run a few tests in one process.
- Don't edit models while the scheduled jobs run: the 07:00 refresh until about 08:30, and the
  13:00 late pass (`wl refresh prices --stale`, `launchd/refresh.plist`) for a few minutes.
- Tests never touch the network: mock HTTP with respx and keep payloads in `tests/fixtures/`.
- Sources return typed records from `wl.models`; storage and SQL never see raw API payloads.
- Monetary values stay in the company's reporting currency in `raw_facts` and `fin_annual`
  (the trade's currency in `raw_insider_trades`); currency conversion happens only in the
  marts (`valuation.sql`, `insider_trades.sql`) using ECB rates.
- Marts are SQLMesh view models in `src/wl/transform/models/`; the raw tables they read are
  declared in `external_models.yaml` (a test checks it against `store.py`).
- MCP tools live in `src/wl/mcp_server.py` as plain functions over a `Store`; the server opens a
  read-only store per call. Only `refresh` and the list tools (`wl.live`) write.
- Chart views (MCP Apps) live in `ui/` (React, strict TypeScript, pnpm). `just ui` builds one
  self-contained page into `src/wl/ui/index.html` (gitignored); the server serves it for every
  view with `<html data-view>`. Each view in `ui/src/views/<view>/` parses the tool's existing
  result with a zod schema (keep it in step with the tool) and builds its Vega-Lite spec in a
  tested `spec.ts`; views never fetch data. `chart` data always comes from `run_query`. Tool
  results must stay usable as text. `pnpm check` in `ui/` must pass too (`just check` runs it).
- Signals: `marts.signals` has one row per event or standing condition, built from views such
  as `price_signals` and `fundamental_signals`; the `signals` tool reads it. A new signal
  source adds a `UNION ALL` branch there; thresholds live in its `limits` CTE. Filings and
  insider trades are generic records with a `source` column (sec, bafin, newsweb, nasdaq);
  `signal_sources.py` picks a company's source from its CIK, ISIN and listing, and the
  `filed` CTE in `signals.sql` classifies filings and exchange categories. Revenue and margin
  thresholds go by the kind of company (`bucket_limits`, keyed by `marts.profile`'s strategy).
  Trailing figures are compared with the twelve months a year before (`marts.year_on_year`,
  over the company's own interim figures in `marts.interim_facts`), with the latest fiscal
  year only where that cannot be had; a bank (`marts.profile`'s `bank`) gets no debt or cash
  flow signals.
- Calendar rows (`raw_calendar`) can be dated in the future, so the marts never compare with
  the current date; `signals_of` takes `today` and shows events up to `ahead` days on. A
  source's refresh replaces only its rows from today on (`replace_upcoming_calendar`).
- Research notes (`research/<slug>.yaml`, gitignored; `research.example/acme.yaml` documents
  the format and a test loads it) are the owner's own view. The current view is derived in
  `marts.research`, never stored; keep the example and `sources/research.py` in step.
  A review moves the view only on grounds (`grounds:`): checks added before they were judged
  since the review before, a named event, or both; `view_grounds` says what the view rests on.
- Trades (`trades.yaml`, gitignored; `trades.example.yaml` documents the format and a test
  loads it) are the owner's own buys and sells, read whole by `Job.TRADES`. Positions are
  derived in `marts.trades` and `marts.positions` (average cost, fees in; EUR at each trade
  day's rate), never stored. The file may state `capital_eur` (stored in `raw_capital` with
  the trades); a small bet's size limits are shares of it at cost, in `marts.size_limits`,
  and `marts.profile`'s `bet` says which companies are small bets. The file is written only by `wl.trades_file`, through
  `live.add_trades` (each trade at its place by date, all or none) and `live.remove_trade`.
  `signals` marks rows of held companies (`held`).
- A broker's records reach the project only as the generic records of `wl.reconcile`
  (instrument, trade, holding), passed in by Claude from the broker's own connector or an
  export; `reconcile` compares and changes nothing, and `add_trades` files what the owner
  agrees to. Nothing under `src/wl` names or calls a broker.
- Multiples over time (`marts.valuation_history`, `marts.own_valuation`) use annual figures
  for the past and for today alike, so today's value differs from `valuation` (TTM where
  10-Qs exist). Yahoo's monthly closes are on today's share basis; `marts.share_basis` brings
  older filed share counts onto it. `Job.HISTORY` replaces a company's closes and splits whole.
  A month's close is its last daily close (`month_ends`), never Yahoo's monthly bar, which
  can miss the month's last trading day for a day or two after the month ends.
- Trailing figures for companies without 10-Qs come from Yahoo's quarters
  (`raw_statement_figures`, `Job.STATEMENTS`), used per line only where Yahoo's figure for the
  latest fiscal year agrees with the filed one (`marts.interim_ttm`). A company's own interim
  figures (10-Qs, or `interim:` periods typed in `financials/<slug>.yaml`, form `interim`)
  always win and the two never mix for one company. Yahoo's figures never reach the decision
  score: `peer_valuation`'s fallback takes such a company's fiscal year.
- Analysts' estimates (`raw_estimates`, a snapshot per fetch day, and `raw_surprises`;
  `Job.ESTIMATES`) and US short interest (`raw_short_interest`, per settlement; `Job.SHORTS`)
  come from Yahoo and feed only `marts.signals` (through `marts.estimates`, `marts.surprises`
  and `marts.short_interest`) and the data brief, never the decision score. A revision is our
  own difference between two snapshots of one period: Yahoo's labels (`0q`, `0y` ...) roll at
  each period end, which a changed `year_ago` shows (for `+1y`, the `0y` row's).
- The decision score (`marts.score_parts`, `marts.scores`) only compares a company with its
  own history, its own figures (cash against its burn, `marts.funding`; its share count
  against earlier years, `marts.dilution`; its returns and debt on fixed thresholds,
  `marts.quality` and `marts.strength`; its last fiscal year against the one before,
  `marts.progress`), its own industry's peers or our readings of that industry; never add a
  part that compares it with the watchlist's other companies. Each company is scored on one
  ruleset (established, emerging, pre_revenue): its strategy in `marts.profile`, never chosen
  by slug; its industry file names its multiple and peers, not its ruleset. The weights of
  each live only in `marts.score_weights`. Emerging and pre-revenue companies are small
  bets (`marts.rulesets` says how each ruleset is held), whose `action` words (start small,
  add on proof, stop) live in `scores.sql`. The parts graded from filed figures (quality,
  strength, progress, dilution) are graded once, in `marts.measured_parts`, for today and
  for every fiscal year: `score_parts` reads today's rows, the backtest the rest. Their
  measures are worked out per fiscal year in the `*_history` marts, and `marts.quality`,
  `dilution` and `progress` are each history's latest row.
  Industry files (`industries/<key>.yaml`, gitignored; `industries.example/` is loaded by a
  test) keep the long-term trend and the hype reading apart. Every multiple of a listed share is worked out
  in `marts.listing_multiples` and nowhere else: over a source's raw trailing amounts
  (`raw_listing_figures`, which keeps no ready-made ratios) or over figures typed in from a
  peer's report. An industry never mixes the two bases (`marts.peer_multiples`).
- The score log (`score_log`, `score_part_log`, written by `run_refresh` after the marts
  build) is history: never rewrite past days and never delete it with a company. Outcomes,
  the track record, the backtest and the view record are derived in the marts. When what a part's points mean
  changes, raise `scale_version` in `score_parts.sql`. Each score is logged with its ruleset;
  rows logged before rulesets have none and count as established. The backtests use only
  what was known on each past day (an annual report from `marts.annual_reports`' date on)
  and today's thresholds: never tune a threshold to them.
- A verdict change (`marts.verdict_changes`) stands as `challenge_due` until `challenges:` in
  the company's research file answers it; a challenge never changes a score. The peers a
  median is taken over are `marts.peers_compared`, read by `peer_valuation` and
  `peer_sensitivity` alike.
- A company's cash, short-term investments and debt are worked out once, in
  `marts.balance_sheet` (annual report dates and interim period ends); `fin_annual` and
  `fin_ttm` read it, never their own formula. Net debt takes off cash and short-term
  investments, for our companies and for peers alike.
- A market cap counts `fin_ttm.market_cap_shares`: the newest weighted basic shares (they hold
  pre-funded warrants), raised to a newer cover page's count when that is larger. Never the
  diluted count, whose convertible-note shares the EV already counts as debt. The cover count
  (`dei`, kind `cover`) is dated by its filing, so no year, quarter or balance sheet reads it.
  `marts.fin_gaps` flags a market cap more than 25% from the data source's (its `limits`).
- EBITDA adds back the write-downs inside operating profit (`fin_annual.write_downs`) and leaves
  out one-off gains typed under `adjustments:` (`one_off_gains`), as the peers' typed EBITDA
  does. Never map non-operating impairments (investments, equity-method stakes, credit
  losses, inventory) to the impairment concepts.
- SQLMesh rewrites `concat_ws` so that one NULL part empties the whole string; build such
  text with `CASE ... ELSE '' END` parts instead.
- `make_client` sends `sec_user_agent` (a name and email) to SEC hosts only; every other host
  gets `TOOL_USER_AGENT`, the tool's name without a contact address.
- `watchlist.yaml` is written only by `wl.watchlist_file`, which edits entry blocks as text and
  checks the result against the intended list; tests point `watchlist_path` at a tmp file.
- A company's data source is chosen in `watchlist.yaml`, never by branching on slugs in code.
  `financials/<slug>.yaml` also adds typed years to an `sec`/`esef` company (`WithManualYears`).
- A company's strategy (established, emerging, pre_revenue) is `marts.profile`'s screen of its
  own figures, unless the owner set `strategy:` in its watchlist entry; never chosen by slug.
  The screen's thresholds live in its `limits` CTE.
- Trials: `trials_sponsor` in a watchlist entry is the registry's own lead sponsor name, and
  `Job.TRIALS` keeps only the studies led by exactly that name (ignoring case). Each version
  the registry posts is a row of `raw_trials`, inserted once (`INSERT OR IGNORE`); a change is
  a version against the one before (`marts.trials`), never an overwrite. Running trials'
  estimated primary completions are `raw_calendar` rows of source `clinicaltrials`, written
  with `replace_upcoming_calendar`. Nothing from the registry reaches the decision score.
- Sector series: `series:` in an industry file names Yahoo symbols (`raw_industry_series`);
  `Job.SERIES` keeps their daily closes in `raw_series_closes`, never in `raw_market_closes`
  (month-ends that feed the track record). `marts.series_moves` and the `series_move` signal
  read them; the decision score never does.
- Do not commit `.env`, `data/`, `exports/`, `financials/`, `research/`, `industries/` or
  `trades.yaml`.
