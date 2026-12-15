> 📈 **free trading signals — daily picks** — [subscribe here](https://194-242-56-10.sslip.io/m/gh)

# 📈 QuantTradingSystem

> **Note on language.** This is the English version of the project's README; the Italian one is in [README.it.md](README.it.md). The dashboard and the API
> messages are in English. Parameter, field and endpoint names are unchanged.

Quantitative trading system in Python 3.10+ with a web dashboard (FastAPI),
strategies registered by name (**moving averages**, the default, **fuzzy RSI/MACD** and **volatility breakout**), vectorized backtest
(Pandas/NumPy), paper broker and free automatic deployment (€0/month) in two ways:
- **serverless**: dashboard on **GitHub Pages**, bot run every hour by **GitHub Actions**,
  backtest computed in the browser with Pyodide;
- **with a VM**: dashboard on GitHub Pages, bot and API always on, on an **Oracle Cloud Always Free VM**,
  with a free **Render** service as a reserve (the dashboard switches to Render by itself and the bot runs there
  in relay if the VM does not answer, see «2c. Reserve on Render»).

> ⚠️ Educational project. The default broker is **simulated** (paper):
> no real order is sent until a real broker is implemented.

---

## Dashboard and backtest

The backtest chart shows the whole simulated period, compares the strategy with the Buy & Hold benchmark and marks trades and periods in cash. The bot's default configuration uses intraday crypto data and sizes positions as a percentage.

The backtest tab shows what `/api/backtest` returns (the same on the serverless site):

- **Form**: symbol, candles (`interval`), period, short and long SMA; in «Advanced options»
  (collapsible) initial capital, commission and slippage in bps, execution rule («at the signal's
  close» is only for comparison), **invested share** (`position_size_pct`, 100 on opening)
  and **stop loss, take profit and trailing stop** in % (`stop_loss_pct`, `take_profit_pct`,
  `trailing_pct`; empty = off, and then they are not sent), **backtest engine** (vectorized, the
  default, or event-driven) and **fixed quantity** (`trade_quantity`, units bought at each purchase as
  the bot's `TRADE_QUANTITY`; 0 or empty = invested share, > 0 only with the event-driven engine). Engine and
  quantity go only in the `/api/backtest` request and only with the event-driven engine: with the default
  the request is the usual one, and **cost sensitivity and studies always stay vectorized**
  (the page says so too). The share is always sent: the opening
  backtest is at share 100 with stops off, whatever the bot's configuration; for the
  bot's share there is «Use the bot configuration». Before, the page did not send the share and, with the server,
  the API used the bot's `POSITION_SIZE_PCT`: with a bot at 50 the opening backtest
  invested 50%, while warning «the backtest 100%», and with a bot at 0 it gave 422. With a bot at 100,
  and on the serverless site (which always used 100), the opening does not change. Once the candles are chosen, the periods that the API would reject cannot
  be chosen (with `5m` over 60 days, with `1m` over 7, with `1h` over 2 years) and the
  period moves to the longest allowed. The page always sends explicit `interval` and `period` and the
  other form parameters, identical for `/api/backtest` and `/api/backtest/costs`. On opening it
  proposes SPY, daily candles, 2 years. When the page changes the period it writes it
  under the form («Period raised to 60 days: it is the maximum with 5 minutes candles.»).
- **Values checked in the browser** before asking for the computation, with the same sentences
  with the server and on the serverless site («Commission (bps): enter a number between 0 and 500.», «Short SMA
  must be smaller than long SMA (now 60 and 50).»): the wrong field is marked and the request is not sent.
  In numbers both comma and point are decimal (`5,5` is sent as `5.5`); there is no thousands separator,
  and `10,000` or `10.000` is rejected as ambiguous (write `10000`) only where ten thousand fits in the
  field: in the capital, or `1,000` in the take profit; in the share or in a stop `12.125` is twelve point
  something. The limits in the messages are written without a thousands point (`1000`), so they can be
  copied into the field. Share and stops have the
  API's limits: share greater than 0 and at most 100, stop loss and trailing greater than 0 and less
  than 100, take profit greater than 0 and at most 1000 («Stop loss (%): enter a number greater than 0
  and less than 100, or leave the field empty to turn the stop loss off.»); with an error in a field
  of «Advanced options» the block opens. What only the computation can reject (insufficient data,
  too many bars) comes from the server with its own text.
- **«Use the bot configuration»**: brings into the form the symbol and parameters of `/api/status`
  (`params`, invested share included; on the serverless site from `state/status.json`), the bot's strategy
  with its fields (`strategy`, `strategy_params`) and its stops (`strategy_exits`) and runs the
  backtest. The share is the one the bot really invests (`POSITION_SIZE_PCT` limited to 0–100);
  if the bot does not invest (share 0) the form's one stays and the line says so; if it buys a fixed
  quantity (`trade_quantity` > 0) the form switches to the **event-driven engine** with that quantity and the line
  says «The bot buys a fixed quantity (2.5): the backtest uses the events engine, with the PaperBroker's
  real orders»; without a fixed quantity the engine goes back to vectorized and the quantity to 0. The bot's numbers enter the form with the decimal point and all the digits
  (`12.5`, `0.0000001`), never in exponential notation. The stops turned on in the bot (`STOP_LOSS_PCT`, `TAKE_PROFIT_PCT`,
  `TRAILING_PCT`) enter the form and the line says so («Bot stops loaded: stop loss 5% · take profit 10%»); those
  turned off are emptied («Stops cleared: stops off in the bot»); the lens is removed («Lens removed: the bot does not use it»). If the state is not available the button is disabled and the line below says why; if the
  bot uses candles or a period that the backtest does not have (`2m`, `90m`, `3y`) the rest is loaded but the
  backtest does not start by itself. The line says what was loaded (also when the state has only
  some parameters) and the share if it is not 100; it returns neutral as soon as the form is touched. On the serverless site the
  price snapshot is daily only: with the bot's intraday candles this backtest runs on
  **simulated data**, and the page declares it.
- **What the numbers refer to**: «Results for SPY · 1d candles · period 2y · SMA 20/50 ·
  capital 10,000 · commission 5 bps · slippage 0 bps», with symbol, candles and period taken from the
  response and, if it is not 100, « · share invested 50%». With at least one stop active a note lists them
  and says «In the bot they apply only if set (STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT), from the candle after
  the purchase». It is the line that screen readers announce; in its place the error appears, with the
  server's text as it is (for example the reason for a 422). During the computation the button says
  «Computing…» and does not start another; if two responses arrive out of order the one of the last
  backtest requested stays. A request without a response becomes an error after 120 seconds (300 on the serverless site
  while Python is loading) and the button works again. After an error no
  numbers, chart or costs of the previous backtest remain.
- **Loading skeletons**: while they wait, the backtest's metric tiles, charts, trades table and cost table
  and, at the first load, status, account, log and bot panel show grey blocks the size of their content (the sizes of
  the previous result when there is one; the studies keep their «Computing…» text). They stay at least 300 ms, so they
  do not flash; with «reduce motion» they do not shimmer.
- **Simulated data**: if `data_source` is `mock` (requested or fallback because Yahoo does not answer:
  `assumptions.data_warning`) a **red** warning «Simulated data, not market data» appears. On the
  serverless site the «Data» box reports the snapshot date only when the computation used it.
- **Backtest assumptions** (collapsible box, closed on opening): data
  source, evaluated period and bars, data used from … with the warm-up, execution rule,
  commission, slippage, invested share (with the vectorized engine a fixed quantity, `TRADE_QUANTITY`, is not
  modeled; with the event-driven engine «fixed quantity 3 on each purchase»), stops, annualization (from the market
  or measured from the dates), capital, engine («vectorized backtest» or «event-driven backtest: real
  PaperBroker orders, bar by bar like the bot») and
  **SHA-256 fingerprint of the data** with the number of bars: two backtests with the same fingerprint are
  made on the same data. The notes above the metrics remain.
- **Backtest history** (box «Backtest history (in this browser)» below the
  cost sensitivity, closed on opening): every successful backtest **requested by the person** («Run
  backtest» button or «Use the bot configuration»; not the one that starts by itself when the page opens, which after about
  twenty visits would push out the tests made by hand) is saved **only in the browser** (`localStorage`,
  key `qts_backtest_history_v1`; the server is public, has several users and little memory, and on the serverless site there is
  none). An entry has parameters (from `metrics.params`, plus the fixed quantity if modeled), engine, symbol, candles,
  period, source, assumptions (evaluated period, bars, warm-up, simulated data, annualization, SHA-256 fingerprint),
  the main metrics, the Buy & Hold and the curve in % from the capital (2 decimals, at most 120 points with the first and
  the last). At most 20 tests and 256 KB: the oldest are removed by themselves; the same test repeated (parameters,
  engine, symbol, candles, period and fingerprint equal) replaces the old one and goes to the top, and if it was ticked it stays
  ticked. A failed backtest is not saved. Ticking from 2 to 4 tests (from the fourth the other boxes become disabled) the comparison appears: a
  side-by-side table (metrics, Buy & Hold and gap in points, parameters, assumptions; the first column stays fixed when
  scrolling, also with the group names) with the warnings «different data» (different fingerprints: non-homogeneous comparison) and
  «simulated data», and a chart with one line per test (different color and dash) and the Buy & Hold in dashed
  grey for each fingerprint, evaluated period, costs and execution (with different warm-ups the curves start from
  different dates, and the Buy & Hold pays commission and slippage and enters with the same rule as the strategy: they are not
  mixed), on the dates of all the tests. «Remove selected» and «Clear the whole history» ask for confirmation; afterwards the focus goes to the
  summary that announces it. The origin `lorenzomp7.github.io` is shared by all the Pages pages of the account,
  so what is read back is not trusted: every entry is rebuilt field by field (finite numbers, truncated texts,
  no extra key, `saved_at` only in the ISO format that the page writes) and shown as text; the entries
  discarded are counted («2 unreadable entries discarded»). If the browser denies `localStorage` or the space is not enough even after
  removing the oldest tests, the history stays in memory and the page says «History not saved in this
  browser: it stays only while the page is open»; unreadable JSON is discarded («History unreadable: started
  again from scratch»). The notes «unreadable», «entries discarded» and «Browser storage full» disappear at the first successful save, and the
  count of discarded entries replaces that of the previous read. «Clear the whole history» tries to
  remove the key even with the history in memory: if the browser now answers, saving there resumes. A history error never stops backtest, costs and studies. The other open tabs update
  by themselves (`storage` event, ignored when the history is in memory only).
- **Bot commands**: the pressed button is disabled and says what it is doing («Cycle
  running…») until the response and the updated data arrive, and in any case for at least 800 ms: a
  double tap (even at 150–300 ms, when a mock cycle has already answered) sends one request only. The
  other buttons stay active: «Stop» can be pressed even while a cycle is running. «Run a
  cycle» also sends a new `Idempotency-Key` header (a UUID, or 32 hexadecimal digits outside
  https/localhost): the same key within 30 seconds of the end of the cycle does not run a second cycle
  and receives the response of the first (even a 502), also if the first is still running or if the request
  that started it was canceled (the cycle continues on the server). A 409 «A cycle is already running.»
  frees the key. «Stop» asks
  for confirmation and says the open positions of the last state («Open positions in the latest state: SPY 10.
  They stay open…»): stopping the bot does not close them. On the serverless site the commands are not there.
- **Intraday candles**: notes, axis and tooltip of the chart and the trade table show date and time
  in **UTC**, as the API gives them (`2026-11-27 13:35`; for SPY the session runs from 14:30 to 21:00
  UTC, 13:30–20:00 with New York daylight saving time). The page writes it: «(UTC time)» in the period note, «Entry (UTC)» and «Exit (UTC)» in the
  table, «UTC time» under the axis and in the tooltip. It does not convert the time zone; a time with a non-zero
  offset shows it alongside (`09:30 -05:00`). With daily or longer candles only the date remains.
- **Bot status**: if the last BUY due was not sent, «Last order skipped» appears with
  the reason (`last_signal.skipped`). The «Protections» line summarizes `risk` of `/api/status`: «off»
  (null), or «active» or «paused because of drawdown (3 candles left)» with current drawdown, threshold,
  pause after a loss and stop; «Protections note» appears only when the last cycle has a
  `risk_note` (absent means null). In the Account box «Warning» says why the account is not available
  (`account.detail`, for example unreadable archive) and «Archive» summarizes `state_db`: off with the
  reason, or file, loaded or new, writes, failed writes with the last error, suspended.
- **Serverless site**: if Python does not load within 300 seconds the next attempt starts
  another one without throwing away the first: the one that arrives first is used, only once.
- **Evaluated period**: «Evaluated from … to …» with the warm-up bars excluded (`start`, `end`,
  `warmup_bars`, `data_start`); the chart's Buy & Hold is the API's, on the same period and capital.
- **Execution rule** used (`params.execution`): the ▲ BUY and ▼ SELL markers are on the
  execution bar. The exit bar stays blue and in the tooltip it is «exit», not «cash»: there the equity
  still moves. With a stop that triggers on the entry bar (`next_open`) BUY and SELL have the
  same date: a green diamond ◆ with a red border, and the tooltip lists the two orders. A stop,
  target or trailing exit gives its reason («Position: exit due to stop loss», «Trade: SELL (stop
  loss)»), not «exit at the open». If the signal changes on the last bar «Pending order» appears (`pending_order`).
- **Metrics, the essentials first**: Return %, Buy&Hold %, Max DD % and Trades are shown;
  «Show 5 more metrics» opens CAGR %, Sharpe, Annual volatility %, Win rate % (with its
  95% interval) and Data, and the choice stays for the following backtests. «Trades» counts complete trades,
  closed and open («5» with «4 closed, 1 open» below), like the trade table.
- **Net return and cost detail**: the return is net of commissions and
  slippage, and below it says so with the gross alongside («net of costs · gross +3.10%»). «Show cost
  detail» opens a table with gross, commissions, slippage and net, in currency and in % of capital
  (`costs_breakdown` of `/api/backtest`, the same on the serverless site; once open, it stays open for the following
  backtests). The detail costs up to two more backtests (none without costs, one without slippage), so
  `/api/backtest` computes it **only on request**, with `costs_breakdown=true` (also `static_api.backtest`);
  without the parameter the field is `null`. The page asks for it when «Show cost detail» is pressed and, as long as
  the box stays open, together with every backtest. The breakdown is sequential and with the same engine as the
  backtest: gross = same backtest without costs, commissions = gross − backtest with commissions only,
  slippage = the rest up to the net, so gross − commissions − slippage = net (the numbers are not
  rounded). With stops or rejected orders the parts depend on the path and an item may come out
  negative, that is in favor: the line says so in words («in your favour: it changed the path»), besides the color.
- **Comparison with the Buy & Hold** below return, CAGR, Sharpe, volatility and max
  drawdown, from `benchmark_metrics`: «above Buy & Hold (13.96)» in green, «below…» in red, «equal
  to Buy & Hold» in grey, decided on the numbers as they are shown. For the drawdown the comparison is
  inverted («shallower than Buy & Hold» is green), for volatility lower is better. A
  note recalls that the comparison is on the tested period.
- **More statistics** (collapsible), on trades net of commissions: expectancy, that is the average
  net per trade (red and «negative» if < 0) with 95% interval, profit factor (green and «good»
  if ≥ 1.5; «no losses» when the API cannot compute it), accuracy by magnitude and by frequency,
  fragility ratio, best and worst trade, consecutive wins and losses, exposure, Calmar,
  drawdown duration, orders executed (BUY and SELL) and, with stops active, the exits by reason
  (`exit_reasons`: «stop loss 4 · trailing stop 1»).
- **Relative to the Buy & Hold** (`relative_metrics`, in «More statistics»): beta, annual alpha
  (Jensen's), correlation, tracking error and information ratio of the strategy against the Buy & Hold of the same
  capital and period, with the server's notes (few bars, flat Buy & Hold, strategy always in cash,
  identical returns) and the method; an undefined value is «—» with «undefined (see notes)». How they are computed:
  «Trades and metrics».
- **Risk profile** (`risk_profile`): below the main metrics a line «Risk
  profile: moderate · Buy & Hold: aggressive · recovery from the worst drawdown: not recovered» (the class is
  written out, the color only accompanies it) and in «More statistics» the strategy / Buy & Hold table: class,
  time below the peak of the worst drawdown (bars and days, or «not recovered (below the high for
  N bars)»), average time of the recovered drawdowns, recovery, recovery factor, max drawdown, volatility and number of
  drawdowns. Below the table the text of the thresholds **as the server sends it** (`rules`): «Our own thresholds, to
  be tuned: cautious if max drawdown < 10% and annual volatility < 15%; aggressive if max drawdown > 25%; otherwise
  moderate. Recovery of the worst drawdown: fast under 20 bars, slow over 100 (backtest bars: with
  intraday candles that is only a few hours). Under 30 bars no class.»
- **Small sample**: badge when the closed trades are fewer than 30 (`sample_warning`).
- **Trade table** (`round_trips`): entry, exit, bars, net %, P&L, commissions, status,
  exit reason (`exit_reason`: signal, stop loss, take profit, trailing stop; «—» for the open trade);
  most recent first, the still open trade is marked «open» and as exit it has «— (last
  close)»; beyond 10 rows there is «Show all». On narrow screens the tables scroll (trades and
  costs), not the page. The headers are buttons that **sort the table**, also from the
  keyboard (Tab, then Enter or space): the first time from the most recent, the highest or A, the second the
  opposite; missing values (the P&L of a trade without a number, the exit and the reason of the open trade) stay
  at the bottom. The sorted header has `aria-sort` and an arrow drawn by the CSS (the text does not change), the
  focus stays on the button, a line below says the order («Sorted by P&L, highest first.») and the chosen
  order stays for the following backtests; «Show all» cuts at the first 10 rows of the chosen order.
- **Monthly returns** (`monthly_returns` of `/api/backtest`, the same on the serverless
  site): below the trade table, one year per row with the twelve months and the year's compound, and below
  the Buy & Hold row of the same month. Each month is the equity at the last bar of the month against that
  of the month before (the first against the capital), so ∏(1 + m) − 1 is the total return; a month without
  bars is «·». The month is that of the date as it arrives (UTC for intraday). On the phone the year column
  stays fixed while the table scrolls; a Buy & Hold shorter than the curve leaves the first months empty.
  Above the table an SVG **bar chart**, without libraries: for each month the strategy bar (blue) and
  the Buy & Hold one (orange), the first and the last month **dashed** because partial, and
  two dashed lines with the **arithmetic mean of the whole months** («whole-month average +0.31%», «B&H +0.62%»),
  from `monthly_summary` (which also has the mean over all months, the positive months and the compound). With few months
  (fewer than 3) there is no mean and the note says so; with many months the chart scrolls inside its box (22 px a
  month), not the page. The table stays: it is the text alternative of the chart. With an older server, without
  `monthly_summary`, the bars are there without means and the note says «average not available with this API».
- **Event-driven engine**: with «Events» the backtest goes through the bot's `PaperBroker`
  (`backtest/event_driven.py`, `strict=False`), also on the serverless site (Pyodide). A note below
  the others says how it buys («fixed quantity 3 at every purchase» or «40% of cash at every purchase») and how many
  orders the broker rejected or did not go out (`rejected_total`, `skipped_total`). That engine
  also has stop loss, take profit and trailing stop (`EVENTS_MODEL_STOPS` in the
  page): the exits by reason arrive in «More statistics» and in the trade table, including
  «protection stop» (`risk_stop_loss`) when the backtest uses it. With the fixed quantity the «Results for…»
  line does not speak of invested share. The backtest's orders do not end up in the bot's
  log (`/api/logs`): the backtest's broker runs inside `quiet_orders()`. Time measured in the browser
  (Pyodide 314.0.8, BTC-USD 5m over 60 days, 17,231 bars): 1.3 s against 0.4 s for the vectorized one; the
  limit of 20,000 bars of all backtests is enough, no further limit.
- **Price chart**, below the equity one, with
  [TradingView Lightweight Charts™](https://www.tradingview.com/lightweight-charts/) 5.3.0
  (Apache-2.0): candles of the evaluated period, short and long SMA, a mark for each executed order (▲ BUY
  green below the candle, ▼ SELL red above; under 600 px without labels) and, in a box below, the
  strategy's **drawdown %** computed in the page from the equity. The bars come from the API
  (`bars`), times in UTC seconds; the chart follows the width of the tab. A click, a tap or
  Enter on a row of the trade table takes the chart to that trade (with a margin; the open
  trade up to the last candle). The TradingView logo on the chart and the line below with the link and
  «Copyright © TradingView, Inc.» are the attribution note required by the license. Without the
  library (CDN unreachable or file rejected by the integrity check) or with an older API
  without `bars`, a line says why it is missing. The equity
  chart uses Chart.js. With exit levels on, every trade also has its **stop** (pink: the
  active one, the highest of fixed, trailing and channel) and its **take profit** (teal), drawn only from
  entry to exit (`trade_levels`). On an opening gap the line stays at the level, while the SELL mark shows
  the bar of the exit. Levels outside the visible price range are not shown.
- **Sizing** in «Advanced options»: «Share of cash» (as before) or «Fixed risk per
  trade (ATR)», which shows risk per trade (% of the cash, default 1), theoretical stop (× ATR, 2) and ATR window
  (14), checked in the browser with the API's limits, and brings in the event-driven engine; the `/api/backtest` request sends
  `sizer=volatility`, `risk_pct`, `atr_mult` and `atr_window` (costs and studies stay vectorized, without). With the
  event-driven engine the page always sends the `sizer` (`fixed` with the fixed quantity, otherwise `percent`), so the API does not use
  the bot's one in place of the form's. «Use the bot configuration» also brings into the form the bot's fixed risk
  (`status.params.sizer`), the assumptions say it in words («risk 1% of cash per trade, theoretical stop at 2 × ATR(14)
  of the signal candle, at most 100% of cash»), «Redo with the same data» and the history put it back in the
  form. With the bot's consensus filter on, a line says the backtest does not simulate it.
- **Technical consensus**, box next to the bot's status: three badges with text
  («15m · strong buy», not only color) from `GET /api/rating`, and per timeframe a line «12 buy · 5 sell ·
  4 neutral · balance +0.333 · closed candle 2026-12-09 14:30 UTC» (balance with 3 decimals, like the bot filter's note).
  It updates every 5 minutes; an error is said in the announced line (`role=status`) with «Retry» and the previous badges
  stay; the API's 503 «busy» (already 2 requests running) shows the server's text and retries by itself
  once after 5 seconds (also for the pivots). Without a server 15m and 1h are «only with the server» and the daily one is computed
  with Python in the browser when it is already there (after a backtest) or with «Compute the daily consensus (loads Python)»,
  passing to `static_api.rating` the snapshot time (`data/index.json` → `updated_at`) as the download time: without it,
  the last daily candle stays open. The bot's status has the «Consensus filter» line (`status.rating_filter`:
  off, or the rule with the last consensus and the error).
- **Pivots on the price chart**: after every backtest the page asks `/api/rating?symbol=…&timeframes=1d` and
  draws on the candles 7 dashed lines (R3…S3) of the pivots of the last closed daily candle; «Pivots on the
  chart» chooses none, classic (default) or Fibonacci without downloading again, the legend says the candle and
  H, L, C. Under 600 px the lines have no title or axis label (the order from the top is in the legend).
- **Studies**: three boxes closed below the costs, computed only when they are opened and
  on the parameters of the last backtest (vectorized engine), **one at a time** (on the server each study
  occupies the VM). A study that ended in error has «Retry» and is recomputed at the next opening; with the
  503 (server busy) it retries by itself once after 5 seconds. The horizons of the signal study
  are checked in the browser with the API's limits and the error marks the field. **Training and test**: candidates with the
  score on the training and the chosen one, training against test for the chosen parameters, warnings «not
  usable» (`usable`) and «degraded» (`degraded`, with the reason) and the note «Do not choose again after
  seeing the test». Above the box the method is chosen: «Pairs grid» (the
  usual request, without `method` or `seed`) or «Genetic search (fixed seed)», which sends `method=genetic` and the
  seed (integer between 0 and 4294967295, 12345 on opening; with the grid the field is off and changing it does not redo the
  study; a choice equal to the one already computed does not send a second request; if after the seed one moves to the
  method menu, the menu decides, with one request only). On the serverless site the page
  stays still for a few seconds during the genetic search, and the note below the menu says so. The seed is checked in the
  browser and a wrong value marks the field without sending the request; a server 422 on the seed marks the
  same field. With the genetic search the box says «Genetic search on the training set only: 16 individuals × 10
  generations, seed 7, 91 combinations evaluated, short SMAs 5–50, long 50–200» (the real ranges of the search,
  from `genetic.space`) and the table becomes «Best
  combinations evaluated (top 20)», with the choice on top; if the server does not have the genetic search (response
  without `method`) the page says «This server has no genetic search: result with the grid». If the search
  finds no valid combination the 422 becomes «…try another «Seed» (the SMAs tried are the
  default ones)» and marks the seed field.
  **Monte Carlo on the trades**: 5–95 percentiles of final return and drawdown
  against the real one, «shuffled» or «bootstrap» scenarios, and the p5–p95 band on the equity chart at the
  exit times of the closed trades (with `next_open` the exit bar, with `close` the next one), only
  if the backtest above is vectorized: with the event-driven engine the curve is different and the box says so.
  **Signal study**: per horizon events, positives, mean, median, worst against the baseline of
  all bars, **without costs**; with many events «550 signal crossings from 0 to 1, showing
  the last 500» (`events_total`, `events_truncated`). Under the table, for each horizon, a 2×2 table
  (`confusion`, `research.signal_confusion`): the signal of each bar read as a «rises» (1) or
  «does not rise» (0) forecast against the close h bars later, which must exceed the round-trip cost
  (threshold = 2 × `fee_bps`, strictly greater); the last h bars are left out. Hits, false alarms, misses,
  correct flat, precision, recall and share of rises. As for the backtest, an
  outdated response (new backtest, new computation) is discarded. The endpoints and `web/studies.py` belong to the
  studies branch: without that module the serverless site says so in the box.
- **Background computations**: with the server, if `GET /api/jobs/stats` says that jobs
  are on (read once per server), each study starts as a job: `POST /api/jobs?kind=<study>&<parameters of the
  GET>` (never `engine`, `trade_quantity` or `costs_breakdown`, which only apply to `kind=backtest`), then the page asks for the
  status every `poll_after_seconds` (every 2 s after the first 10). The box says the phase («Queued: 1 calculation before yours…»,
  «Waiting for another study to finish…», «Loading data… (2/6 symbols)», «Calculation in progress for 12 s
  (maximum 120 s)…»): screen readers hear only the change of phase, the seconds and symbols change silently. «Cancel»
  (full width on the phone) really stops the computation on the server; if the cancel arrives while the data are loading the
  page keeps asking for the status until it is final, then «Computation cancelled.» with «Retry», which takes the focus.
  A new backtest, or a new computation of the same study, cancels the outdated job by itself. The result is the same
  JSON as the GET and is drawn the same way; errors have the GET's code and text (422 without «Retry»; timeout
  504, abandon 410 and the others with «Retry»). Queue full (503): a new attempt after 5 s, as for the GET.
  A job that the server no longer has (restart, or result already removed: it stays 10 minutes and only among the last 5 jobs
  finished): «The server no longer has this computation: …» with «Retry». With `JOBS_REQUIRE_API_KEY=true` and `CONTROL_API_KEY`
  empty the POST gives 503 (`KEY_MISSING_DETAIL`, without `Retry-After`): the page goes back at once to the GETs on that server. The
  job stays on the server where it was born, even if meanwhile the page moves to the reserve one. The POST has no headers of its own
  (no CORS preflight from GitHub Pages) except `X-API-Key` if the box is filled in. It goes back to the previous GETs with a
  server without jobs (404 or 405: older server or `JOBS_ENABLED=false`), with a POST that asks for the key (401, 403:
  `JOBS_REQUIRE_API_KEY=true`; the refusal is remembered per server and key, and a new key in the box is tried again) or
  that does not reach the server; on the serverless site jobs are never requested. «Computation cancelled.» and the studies' errors
  are also announced from an off-screen region that stays in the page. The main backtest stays a GET
  (it is fast).
- **Repeatable data**: in the «Backtest assumptions», next to the fingerprint, «Redo with the same
  data» puts back in the form the parameters of the test shown and redoes it with `dataset=<fingerprint>`: same data even if
  new ones have arrived meanwhile (on the server from the data archive, without downloading them; on the serverless site as long as the
  snapshot is the same). In the history each test has «Redo», which does the same with the saved fingerprint (an entry without a
  fingerprint is redone with today's data). The fingerprint applies to that backtest, to its costs and to the studies that follow it
  (not to «Several symbols», where the API rejects it); the next backtest no longer carries it. The «Results for…» line adds
  «Same data as the chosen run (fingerprint 1a2b3c4d).» and the redone test replaces its entry in the history (same
  key). If those data are no longer there the server's 404 text appears as it is («Data with fingerprint … not
  available for SPY 1d 2y: …») with «Redo with today's data», which redoes the same backtest without a fingerprint. After
  «Redo» the focus goes to «Run backtest»; after the 404 of a «Redo» it goes to «Redo with today's data». On the serverless
  site Python's `DatasetUnavailableError` becomes the same 404, with the same text and without the class name.
- **SMA grid** (box among the studies, `/api/backtest/grid` or `web/studies.py`
  in the browser): short and long SMAs (commas; checked in the browser with the API's limits: at most 400
  pairs short < long; with a share other than 100 or a stop every cell is a backtest and the limit is 40, with the
  same message as the API) and criterion (Sharpe, return, CAGR or max drawdown). A **heat map**: one
  row per short, one column per long, the value written in every cell and the color from red (worst) to
  green (best); the best has ★, cells without data «—», invalid pairs «·». Below, the Buy & Hold
  of the same period and the warning «in-sample choice: verify it in "Training and test"». With
  `max_drawdown` the best cell is the one with the **shallowest drawdown**, which tends to reward cells
  with few trades (less time invested): it is not the most profitable one.
- **More symbols** (`/api/backtest/multi` or `studies.multi` in the browser): from 1 to 6 symbols,
  one row per symbol with data source, return, Buy & Hold of the same symbol, gap, Sharpe, max
  DD, orders and win rate, and the «mean» row (simple mean, not a portfolio). A symbol that fails has
  its own error row and does not stop the others. A row on simulated data (`data_warning`) has the badge «simulated
  data», the note says how many there are (`mock_count`) and the mean leaves them out when there are real data
  («average (2; 1 simulated excluded)», `mock_excluded`). On the serverless site each symbol goes through
  `static_api.snapshot_name` before looking for `data/<SYMBOL>.csv` (a symbol with disallowed characters does not
  become a path and uses the mock series); `data_as_of` per row is added by the page.
- **Candle quality and warm-up**: in the «Backtest assumptions» the line
  «Candle quality» (`assumptions.candle_quality`, `utils/candle_checks.py`: errors for prices ≤ 0 or
  high < low, warnings for gaps and zero volume, «no problems over 504 candles» otherwise) and the line
  «Indicator warm-up» (`warmup`, from when each indicator is defined; the same in the two engines). On the
  serverless site `utils/candle_checks.py` is in `OPTIONAL_PY_FILES`: without it, the line is not there. In the bot's
  «Status» the «Candle quality» line appears when the bot writes `data.quality`. The two
  lines also say with which calendar the gaps are counted («calendar NYSE/Nasdaq, holidays through 2027», «calendar
  Crypto 24/7», or «generic rule» for exchanges without a table), and in the bot's status, with `DATA_QUALITY_BLOCK=true`,
  why new BUYs are suspended («new BUYs suspended: gaps in the candles of the last hour (2, latest from 2026-12-09 09:20
  to 2026-12-09 09:40 UTC)», or «candles with errors»); the line «New BUYs suspended since» says since when (`blocked_since`,
  ISO with `+00:00`, shown as «2026-12-09 08:15 UTC»; the candle times arrive without time zone and are UTC).
  A response without these keys (older server) gives the previous lines. The «Relay» line also says
  in how long the bot starts (`take_in_seconds`), the manual stop (`manual_stop`) and the orders not sent because
  the VM was answering (`gate_skips`, with the time of the last gate probe, `last_gate_at`).
- **Bot performance** (box closed above the backtest): opened, it reads
  `/api/bot/equity?limit=1000` (on the serverless site `state/equity.csv`) and shows cycles, period, the bot's return
  against the **Buy & Hold from the price of the first row** (without costs), from the initial capital if the API
  gives it, and an SVG chart with the two lines. On the reserve server the note says «Backup account (Render), separate from the VM's»; if there are
  rows on the simulated series (`data_source` mock) the note does not say «on real data» and a red warning counts them. It updates with the page only while it is open; an error leaves the
  previous data with the warning.
  On the bot's line a **marker** shows each order (▲ BUY, ▼ SELL, the date in the tooltip): the `action` of the
  cycle's row, or, for an order executed between two cycles (for example «Close everything and stop»), position and
  cash that moved since the row before, marked on the first following cycle. A sale made just before a buy row gets
  its own ▼ when the rows show it (the position did not rise, or the cash did not fall); before a larger buy it looks
  like an added buy and is not marked. A reset of the paper account (cash back to the initial capital, no position) is not marked; if the page
  does not have that capital, or it has changed since, the reset shows as a SELL. Orders older than the first row
  shown have no point.
  Below the performance, **Bot months** (`GET /api/bot/equity/monthly`): bar
  chart bot / Buy & Hold and table (month, bot %, B&H %, cycles, «partial», «partial: after a pause», «simulated
  data (N cycles)»), whole months on real data, mean of the whole months and compound. A month's return is
  the equity at the last cycle of the month against the last cycle of the previous month with cycles (the first month against the first
  recorded cycle, not the initial capital), the Buy & Hold from the price without costs, months in UTC. Limits, stated
  in the note: the first month, the current one and those after a pause (bot off) are partial; months with cycles
  on simulated data are bordered in red; both stay **out of the means**, and if a whole month has no
  return (equity at 0 the month before) the mean says so («average over 2 months: the other whole months have
  no return»). With the server's memory (without archive) the months are only those of the last 2000 cycles and
  reset at restart; on the reserve server they are those of the Render account, not of the VM; a reset account or
  a change of `INITIAL_CAPITAL` on the same server looks like a return (it is not recognized). On the serverless site
  the same months are computed in the page (`botMonthly`, the same rule as `core/bot_months.py`) from **all**
  the rows of `state/equity.csv`, not only from the last 1000 of the performance. An older server answers 404 and the
  page writes «Months not available: the server does not have /api/bot/equity/monthly yet.».
- **Strategy fitness** (card above «Bot performance»; `fitness` in `/api/status`; course rule, unproven,
  **information only**: the bot never pauses). Over the latest 60 recorded days and the latest 30 of them the strategy
  is «suitable» if both sums of the daily returns are > 0 and the monthly mean over 30 days is higher than over 60
  (equal is «not suitable»); with fewer than 60 days it says «insufficient data». A day is a UTC date. Days come from the
  paper account first: only complete days (today excluded) with no simulated cycle; a day starts from the previous
  recorded day's last equity, gaps are not filled. The missing ones come from a 60-day backtest of the bot's
  configuration (same candles, share, sizer and costs), only for dates before the first paper day; Yahoo's 60 days include
  today, so on the day the bot starts the backtest's day in progress completes the 60 (the paper day replaces it the day
  after); with more than 30
  backtest days the card says «(mostly from backtest)». The server computes it only while the bot is running (checked
  every minute, the backtest downloaded once; after a failure or simulated data it retries after an hour); `/api/status`
  never computes or downloads. On the serverless site the page computes it from `state/equity.csv` once Python is loaded,
  from paper days only.
- **Bot results** (box closed after «Bot performance»; round trips of the paper account, profit and daily returns):
  `GET /api/trades?limit=50&offset=0` (1–500, newest first; a trade goes from quantity 0 back to 0, several orders are
  averaged by quantity, an open one is valued at the last price without exit fee), `GET /api/profit` (equity, P&L, fees,
  total return, Buy & Hold from the first recorded price, win rate, expectancy, profit factor, `mock_cycles`) and
  `GET /api/daily?days=30` (1–365: return, Buy & Hold, P&L, end equity, trades closed per UTC day; `simulated`, `reset`,
  `complete`). With the archive on they read it, otherwise the server memory (reset at restart, said in `notes`). The box
  puts the bot next to the last backtest (the periods can differ) and shows a red warning if there are simulated cycles.
  On the serverless site the same numbers come from `state/status.json` and `state/equity.csv`; `status.json` publishes
  only the latest 50 orders, so fees and trade statistics then cover those only (said in the note).
- **Fitness study** (box «Strategy fitness rule» under the backtest; `GET /api/backtest/fitness-study`, same parameters
  as `/api/backtest`): the rule applied day by day to the backtest, each day with the previous days only. A «not suitable»
  day is paused (return 0), with «insufficient data» the strategy trades normally; a pause or resume while holding costs
  commission plus slippage on the share invested. It compares with the rule, without it and Buy & Hold (final equity,
  return, max drawdown, on daily closes) and needs at least 61 evaluated days.
- **Limits of the two features above**: (1) 60 days are needed and the backtest covers 60 (today included), so there is no
  margin: a longer warm-up, stocks (trading days only) or missing days among the
  paper days can keep «insufficient data» much longer, until paper days fill the window; with the archive off every
  restart clears the paper days; (2) with daily candles (the warm-up leaves about 10 days) and 1m candles (7 days of
  history) it stays «insufficient data» until paper days fill the window; (3) for stocks the 24/7 bot records weekend
  days at about 0%, the backtest has trading days only; (4) an account reset with a different initial capital is not
  recognised; an account reset followed by a BUY in the same cycle is not recognised either and shows a false daily
  result (a loss, if the account was above its initial capital); (5) the first read of a year of archive (about 525,000
  rows) takes some seconds in a worker thread: meanwhile `/api/profit` and `/api/daily` answer from the server memory
  and say so; (6) the `RISK_*` protections and the consensus filter are not simulated in the fitness backtest; (7) the
  fitness study judges only about one day with 60 days of 5m or 15m candles and refuses 30m and 1m (at least 61
  evaluated days): it is useful from 1h over 2y or with daily candles; (8) Buy & Hold in «Bot results» uses the days
  without simulated cycles (all of them if the whole history is simulated), and when the first order is older than the
  first retained day (400 days in memory, 365 in the archive) it covers a shorter period than the total return, said
  in the note.
- **Libraries from the CDN**: Chart.js 4.4.1 and Lightweight Charts 5.3.0 from jsDelivr (`/npm/`, the
  npm package files as they are), with exact version, `integrity` sha384 and
  `crossorigin="anonymous"`: a different file is not executed, and the page says so («Equity
  chart not available: the Chart.js library did not load…», the same for prices). The
  scripts have `defer` and the page waits for them before drawing. How to recompute the hashes:
  `.claude/references/cdn-libraries.md`. The check covers these two scripts, not Pyodide.
- **Collapsible costs and log**: under 600 px of width «Cost sensitivity» and
  «Log» start closed, on wide screens open; the last opening or closing done by hand holds for
  the browser tab (`sessionStorage`). «Retry» on the logs opens them.

Numbers are written the English way, with the thousands comma and the decimal point
(`9,589.57`, `+5.38`, `-14.48`); a missing value is «—». Color, sign and words follow the number
as it is shown: an expectancy of −0.004 reads `0.00` and is neither red nor «negative».

## Phase 1 — Directory structure

```
QuantTradingSystem/
├── main.py                  # Entry point: FastAPI server, API endpoints and dashboard
├── config.py                # Configuration from environment variables
├── core/
│   ├── __init__.py
│   ├── engine.py            # Bot loop: data -> strategy -> broker
│   ├── pipeline.py          # Cycle steps: Target, RiskManager, Sizer, Executor
│   ├── bot_months.py        # Months of the bot's paper account (pure functions, GET /api/bot/equity/monthly)
│   ├── standby.py           # Bot relay between the Oracle VM and the Render reserve
│   └── state_store.py       # Optional SQLite archive of the bot (STATE_DB_PATH)
├── strategy/
│   ├── __init__.py
│   ├── quant_model.py       # strategy registry, Moving Average Crossover, backtest and metrics
│   ├── rsi_macd.py          # RSI + MACD + stochastic with fuzzy rules (long-only)
│   ├── volatility_breakout.py # Breakout after a volatility squeeze (long-only)
│   ├── indicators.py        # RSI, MACD, stochastic, ATR, ADX, Bollinger, Donchian, %R, CCI, OBV, MFI, PSAR, Ichimoku, ATR trailing stop
│   ├── optimization.py      # Parameter search: grid or genetic algorithm
│   ├── metrics.py           # Bars/year by market and interval, per-trade statistics
│   ├── rating.py            # Technical consensus (21 voters) and classic and Fibonacci pivots
│   ├── research.py          # Costs × slippage, walk-forward, holdout, Monte Carlo, signal study
│   └── lookahead.py         # Automatic look-ahead check by data truncation
├── utils/
│   ├── __init__.py
│   ├── data_fetcher.py      # OHLCV data: Yahoo Finance + mock fallback (GBM), provenance
│   ├── data_health.py       # Data source check with canary symbols
│   ├── candle_checks.py     # OHLCV candle quality (prices, volumes, gaps)
│   ├── market_calendar.py   # Exchange calendars for the gap check
│   ├── dataset_store.py     # Archive of the data of the latest tests (dataset=<fingerprint>)
│   └── logger.py            # Logging to stdout + in-memory buffer for /api/logs
├── backtest/
│   ├── __init__.py
│   └── event_driven.py      # Event-driven backtest with the PaperBroker, parity with the vectorized one
├── execution/
│   ├── __init__.py
│   ├── broker.py            # PaperBroker + Alpaca / ccxt placeholders, order states
│   └── reconcile.py         # Independent recomputation of the PaperBroker's ledger
├── templates/
│   └── dashboard.html       # Web dashboard (status, controls, backtest, log); also static
├── web/
│   ├── __init__.py
│   ├── report.py            # Backtest assumptions, data fingerprint, Buy & Hold metrics
│   ├── rating.py            # /api/rating: parameters and response, identical for API and serverless site
│   ├── static_api.py        # /api/backtest and /api/backtest/costs for Pyodide (serverless site)
│   ├── studies.py           # Out-of-sample studies, grid and symbol comparison (API and serverless site)
│   ├── jobs.py              # Background computations with status and cancellation (/api/jobs), server only
│   └── job_worker.py        # Child process of the background computations, server only
├── tools/                   # bot_once (one cycle, state on file), data_snapshot, build_static_site, config_pages,
│                            # compare_external (+ external_runners/), bench_grid, app_report and analyze_apps.sh,
│                            # browser tests (smoke_dashboard.sh, smoke_static.sh)
├── tests/                   # pytest: conftest.py (mock data, no network), job_helpers.py, fixtures/
│                            # and 66 test_*.py files (API, strategies, backtest, bot, broker, dashboard, deploy)
├── docs/
│   └── analyzed-apps/      # Sheets on the reference apps (REA)
├── requirements.txt         # Runtime dependencies
├── requirements-dev.txt     # Test dependencies (pytest, httpx)
├── requirements-compare.txt # Dependencies of the comparison with Backtesting.py and Backtrader (separate environment)
├── constraints-compare.txt  # Pinned versions for that comparison
├── pytest.ini               # `external` marker (comparisons with external libraries)
├── Dockerfile               # API + bot image
├── .dockerignore
├── render.yaml              # Render Blueprint (free reserve)
├── deploy/                  # compose, Caddy and Oracle VM guide (deploy/README.md)
├── .github/workflows/       # test, pages (GitHub Pages and bot), deploy-backend, sentinel, sentinel-guard,
│                            # render-relay, render-keys
├── .claude/                 # Agents, skills, hooks and MCP server (REA) for Claude Code
├── AGENTS.md                # Instructions for coding agents
├── CLAUDE.md                # Instructions specific to Claude Code
├── .mcp.json                # The project's MCP server (REA)
├── .env.example             # Environment variables template
├── .gitignore
├── README.md                # this file (English)
└── README.it.md             # Italian version
```

## Phase 2 — Main components

| File | Role |
|---|---|
| `main.py` | FastAPI app: dashboard `/` and `/config.js`, `/health`, `/api/status`, `/api/bot/{start,stop,run-once,equity}`, `/api/bot/equity/monthly`, `/api/trades`, `/api/profit`, `/api/daily`, `/api/signals`, `/api/strategies`, `/api/backtest` and its variants (`/costs`, `/holdout`, `/monte-carlo`, `/signal-study`, `/grid`, `/multi`, `/fitness-study`), `/api/jobs`, `/api/jobs/stats`, `/api/jobs/{job_id}`, `/api/rating`, `/api/data-health`, `/api/logs`, Swagger at `/docs` |
| `strategy/quant_model.py` | `MovingAverageCrossover` (short SMA vs long SMA), backtest without look-ahead bias, costs in bps, metrics (CAGR, Sharpe, Sortino, Max Drawdown, win rate) |
| `strategy/metrics.py` | Bars per year by market (24/7 crypto, stocks, forex) and interval, or measured from the dates; profit factor and other per-trade statistics |
| `strategy/rsi_macd.py` | `RsiMacdFuzzy`: second strategy, same interface as `MovingAverageCrossover`. Fuzzy rules on RSI, MACD histogram (rolling z-score) and stochastic, from the thesis THESIS-fuzzylogic-stocks (code rewritten) |
| `strategy/volatility_breakout.py` | `VolatilityBreakout`: third strategy. Tight Bollinger bands (`squeeze_mode` `absolute`) or a drop of the closes' deviation (`relative`), then a close above the Donchian channel; exit below the middle band |
| `strategy/optimization.py` | `grid_search` and `genetic_search` (tournament, uniform crossover, mutation, elitism; objective Sharpe, return or 0.7·gain + 0.3·Sharpe as in the thesis). Every row has `round_trips` and `sample_warning`; `min_round_trips` excludes combinations with few closed trades; `select="eb"` chooses by average return per trade corrected with Empirical Bayes. In-sample results: for the real choice use `walk_forward` |
| `strategy/research.py` | `cost_sensitivity` (commissions ×1/×2/×3 and slippage 0/5 bps, `/api/backtest/costs` and dashboard table), `walk_forward` (parameters chosen on the training only, out-of-sample test, final period set aside), `holdout_validation` (a single training/test cut), `monte_carlo` (trades shuffled or resampled) and `signal_study` (return 1, 5 and 20 bars after each entry) |
| `tools/compare_external.py` | Comparison with Vibe-Trading on the same data, commissions and execution prices |
| `utils/data_fetcher.py` | `MarketDataFetcher` with TTL cache; Yahoo Finance via `yfinance`, fallback to a deterministic GBM series, always declared (`DataInfo`) |
| `utils/data_health.py` | `python -m utils.data_health`: tries BTC-USD and SPY on Yahoo without fallback, exits with 1 if a source does not answer or is stale |
| `core/engine.py` | `TradingEngine`: asynchronous periodic cycle that aligns the position to the signal |
| `core/bot_months.py` | Months of the bot's paper account: pure functions (`bot_monthly`, `month_digests`, `monthly_from_digests`) used by `TradingEngine.equity_months` for `GET /api/bot/equity/monthly`; the page has the same rule in JavaScript (`botMonthly`), tested on the shared fixture `tests/fixtures/bot_months.json`. It is not on the serverless site |
| `strategy/fitness.py` | Strategy fitness rule, day summaries and the fitness study (information only, pure functions) |
| `execution/trades.py` | Round trips and their statistics rebuilt from the paper broker's executed orders |
| `core/bot_results.py`, `web/bot_results.py` | Daily summaries, `/api/trades`, `/api/profit`, `/api/daily` and `status.fitness` |
| `core/standby.py` | Bot relay on Render: checks the VM's `/health` every minute (`STANDBY_PRIMARY_URL`), starts the bot when the VM has not answered for 3 minutes and stops it when it answers again for 2 (see «2c. Reserve on Render») |
| `core/state_store.py` | Optional SQLite archive (`STATE_DB_PATH`): account, orders, equity and signals, one transaction per cycle, so a restart does not reset the paper broker |
| `strategy/lookahead.py` | `check_lookahead`: automatic look-ahead check by data truncation (the value of a column at bar t must not change when the following bars are removed) |
| `utils/candle_checks.py` and `utils/market_calendar.py` | OHLCV candle quality (prices, volumes, gaps) with the exchange calendars; pure functions, the same in the bot and on the serverless site |
| `utils/dataset_store.py` | Archive of the data of the latest tests: with `dataset=<fingerprint>` a backtest or a study is redone on the same data without downloading them again (server only) |
| `web/studies.py` | Out-of-sample studies, SMA grid and the same backtest on several symbols, for the API and for the serverless site |
| `web/jobs.py` and `web/job_worker.py` | Background computations with status and cancellation (`/api/jobs`): the computation runs in a child process, one at a time, with a short queue (server only) |
| `execution/broker.py` | In-memory `PaperBroker`; `AlpacaBroker` and `CcxtBroker` ready to be completed. Order states (`new`, `open`, `partially_filled`, `filled`, `canceled`, `rejected`, `pending_cancel`); an order without liquidity is `rejected`, outside the ledger: it stays among the latest rejected ones (`rejected_orders`) |
| `execution/reconcile.py` | `reconcile_broker(broker)`: redoes cash, positions, average cost and NAV in `Decimal` from the orders and reports every account field that does not add up |

**Structure of the bot cycle.** `TradingEngine.run_cycle` (`core/engine.py`) remains the only entry
point and lines up separate steps, like the Algorithm Framework of QuantConnect LEAN, defined
in `core/pipeline.py`, a pure module without configuration, network or clock: data → strategy
signal → `Target` (weight 0 = out, 1 = in) → `RiskManager` (today `DataGuard`: no orders
with fallback or stale data; the same check gives `data.orders_blocked` in `/api/status`) →
`Sizer` (`PercentOfCashSizer` with `POSITION_SIZE_PCT`, or `FixedQuantitySizer` if
`TRADE_QUANTITY` > 0, or `VolatilitySizer` with `SIZER=volatility`, see «Volatility
sizing»; a non-finite `TRADE_QUANTITY` or `POSITION_SIZE_PCT` (NaN, ±inf) stops
startup with a `Settings` error, while zero or a negative `TRADE_QUANTITY` count
as «not used» and `POSITION_SIZE_PCT` stays) → `Executor`, which sends the order with `broker.place_order` and does not repeat
at every cycle a purchase already rejected: it retries only if price or costs drop, or side, quantity or cash change. A last close that is not finite or
≤ 0 is a cycle error: no order and account untouched. Every order has a state (`new`,
`open`, `partially_filled`, `pending_cancel`, `filled`, `canceled`, `rejected`) with allowed and
checked transitions (`Order.transition`). A rejection is a `rejected` order with the reason, not
an exception: the PaperBroker does not touch cash or positions, counts it in `rejected_count` and keeps it
among the latest rejected ones, except orders with invalid quantity or price (zero, negative, NaN,
infinite), which are counted and written in the logs but not saved, because the state on disk accepts only
finite numbers greater than zero. Only `filled` orders (in the ledger) and `rejected` ones
(among the rejected) reach the disk, in the usual format (`version: 1`), and the bot on GitHub Actions overwrites
`broker.json` only if the new state reloads. `submit_order` stays for those who prefer
the `OrderRejected` exception. Sizer and risk check can be replaced by passing
`sizer=` and `risk=` to `TradingEngine`. The same classes serve the event-driven backtest
(`backtest/event_driven.py`, see «Event-driven backtest»; `place_order` accepts a `timestamp` for
the simulated clock); the dashboard's backtest remains the vectorized one of `strategy/quant_model.py`.

The saved state stays compatible in both directions with the code of 8ce7446 (before the order
states): `broker.json` and `status.json` written by this code, even with a rejected
order, load with that code and vice versa (tested with `tools/bot_once.py` on mock data,
alternating cycles between the two codes on the same state folder).

### The strategy in brief

```
SMA_short > SMA_long  ->  signal = 1 (long)
SMA_short <= SMA_long ->  signal = 0 (flat)
h(t) = signal(t-1)                         # position held: no look-ahead
P(t) = open(t) · (1 ± slippage_bps/10000)  # executed price (execution = "next_open"): + buy, − sell
r(t) = (1 + h(t-1)·(P(t)/close(t-1) − 1)) · (1 + h(t)·(close(t)/P(t) − 1)) · (1 − c·|h(t) − h(t-1)|) − 1
       with c = fee_bps / 10000
```

The order born from the signal of bar t-1 is executed at the **open of bar t**: on the entry
bar the strategy earns open→close, on the exit bar previous close→open, and the
jump between the signal's close and the next open is not its own. The commission falls on the
execution bar. Trades have the date of the execution bar and its open as price. A
signal that changes on the last bar is not executed: it appears in `pending_order`. If the open of
a bar is missing the previous close is used (`open_missing_bars` counts them); without an `open`
column the backtest asks for `execution="close"`.

`slippage_bps` (default 0, recommended 5; in `StrategyParams`, `/api/backtest` and serverless
site) moves the executed price against you: you buy at open × (1 + s) and sell at
open × (1 − s), and the trades report that price. The cost table (`cost_sensitivity`) uses
the same mechanism: each scenario's slippage adds to the base one on the price, not
to the commission.

`position_size_pct` (default 100; in `StrategyParams`, `RsiMacdParams`, `VolatilityBreakoutParams`, `/api/backtest`
and serverless site) is the share of the cash invested at each BUY, like the bot's `POSITION_SIZE_PCT`
(`core.engine._buy_quantity`). The rest stays in cash and the position **is not rebalanced**
until the sale: with w = share / 100 and G(t) = growth since the trade's entry, the capital
is worth `(1 − w) + w · G(t)` times that before the entry (`quant_model.scale_exposure`),
not «w × return of each bar». In the trade table `quantity`, `pnl` and `fees` are
on the invested share; `net_pct`, MAE/MFE, win rate, expectancy and `exposure_pct` do not change. The
Buy & Hold stays at 100% of the capital. The backtest's entry commission is w·E·c, the bot's
is w·E·c/(1 + c): a difference of the order of c². The bot's fixed quantity (`TRADE_QUANTITY`)
is not modeled. With a share other than 100 `sma_grid_vectorized` hands the work to
`grid_search` (same results, slower).

**Stop loss, take profit and trailing stop** (`stop_loss_pct`, `take_profit_pct`, `trailing_pct`;
default off; in `StrategyParams`, `RsiMacdParams`, `VolatilityBreakoutParams`, `/api/backtest` and serverless site)
in the bot apply **only if set** with `STOP_LOSS_PCT`, `TAKE_PROFIT_PCT` and `TRAILING_PCT`
(see «Strategy by name, lens and stops in the bot»): with those variables off a backtest with stops does not
describe the bot. In the backtest everything goes through `quant_model.position_path`, the single source of returns, costs, prices and
actual position:

- levels are measured from the executed entry price P_in (slippage included): stop at
  P_in·(1 − sl), target at P_in·(1 + tp);
- trailing: peak = maximum between P_in and the highs of the **previous** bars of the trade (the high
  of bar t counts from t+1, no look-ahead), stop at peak·(1 − tr); the higher of
  fixed stop and trailing applies;
- channel trailing (`trailing_channel_bars` = N, integer from 2 to 200, off by default): the floor of
  each bar is the minimum of the lows of the N **previous** bars (from 0 of the series, NaN before N bars); in the trade
  the level starts from the floor at entry and takes the maximum with that of every following bar, so it never
  goes down. The higher of fixed stop, trailing in % and channel applies (on a tie: stop, trailing, channel); exit
  reason `trailing_channel`, present in `exit_reasons` only with the channel on. The level at entry can be
  above the price paid (the minimum of the N bars before can be higher than the entry open): then the trade exits
  at once, at the open, and pays the two commissions;
- at every bar in position: if it opens beyond the stop or the target the exit is **at the open** (gap); if the
  low touches the stop the exit is at the stop, **even if the high touches the target** (prudent
  rule: from OHLC alone one cannot know which comes first); if the high touches the target, at the target;
- with `next_open` the entry bar checks only low and high (entry is at the open); with
  `close` the whole bar, gap included. The level P_in·(1 − sl) exceeds the open when
  slippage is greater than sl/(1 − sl), that is sl < s/(1 + s) (with s = sl = 1% it stays below, at
  0.9999·open): with `next_open` the stop or trailing exit on the entry bar is then
  at the open (never at a price above the open), as with `close`; the target has no such limit. An exit on the entry bar is a trade
  in the same bar, with two commissions: with `next_open` BUY and SELL have the same date; with
  `close` the BUY has the date of the previous bar (that of the signal, at whose close one buys) and the
  SELL that of the exit bar. With `close` every protective exit has the date of the bar in
  which it happens, while signal exits have that of the signal bar;
- the signal-exit bar is not checked (one sells at the open, before the rest);
- after a protective exit **there is no re-entry** until the signal returns to 0 and then to 1: a
  signal still at 1 at the end of the period is not a pending BUY (`pending_order`);
- the exit pays slippage and commission like every sale (also at the target); missing high or low
  count as max(open, close) and min(open, close); the `high` and `low` columns are needed.

Trades have the `reason` column (`signal`, `stop_loss`, `take_profit`, `trailing_stop`; the
JSON response of `trades` stays `date`/`side`/`price`), `round_trips` has `exit_reason` (None for
the open trade) and with stops active the metrics have `exit_reasons`, the closed trades by reason.
The Buy & Hold stays without stops; the cost table and `window_returns` (walk-forward) use the
same stops. In the cost table, with stops, slippage moves the executed entry price
and with it the levels: the exits by reason change above all, while `num_trades`
changes by at most 1 (every stretch with signal at 1 always gives a BUY and, if closed, a SELL; only
the last trade can be closed by a stop in one scenario and still open in another). With stops
active `sma_grid_vectorized` hands the work to `grid_search`. A prefix test
(`tests/test_exits.py`) checks that `backtest(data[:t+1])` coincides with the start of
`backtest(data)`. Exits inside the candle do not use detail data («lens»):
it is the prudent rule on OHLC alone.
The bot's `PaperBroker` uses the same rule for the **executed price**: `SLIPPAGE_BPS`
(default 0) moves it to price × (1 + s) on a purchase and price × (1 − s) on a sale, and the
commission is paid on that price. At equal market price the price is the backtest's;
quantity and equity differ by tiny fractions, because the broker truncates the
quantity to 6 decimals and leaves a few cents in cash. Every order reports `price`
(executed), `reference_price` (market) and `fee_bps` (commission applied); the account is
valued at the market price. A BUY at 100% of the cash takes the broker's slippage and
commission into account, so it is not rejected. If a due BUY does not go out (insufficient
cash, quantity that cannot be sized, order already rejected and not yet to be retried: it retries only if price or costs drop, or side, quantity or cash change) the reason
is in `last_signal.skipped` of `/api/status` and of `status.json` (`null` in the other cycles).

The saved state (`broker.json`) writes `slippage_bps`; an older state, without the field,
loads with 0. At every cycle of `tools/bot_once.py` commission and slippage are those of the
configuration (`FEE_BPS`, `SLIPPAGE_BPS`) for the following orders, with a log line if
they change; orders already saved stay as they were. Going back: after a cycle with this
code the state no longer loads with the previous code (the orders have fields that it
does not know); to go back `reference_price` and `fee_bps` must be removed from every order of
`broker.json` in the `bot-state` branch, or one restarts from an earlier save.

`SLIPPAGE_BPS` reaches the bot only if the environment passes it: `deploy/compose.yml` and the workflow
`pages.yml` list the variables one by one and today do not contain it, so the bots in
operation stay at 0 until the owner adds it there.

The first bars, in which the indicators are not defined (`warmup_bars`), are not evaluated:
equity, metrics (`start`, `bars`), curve and Buy & Hold start from the first bar with indicators
ready (or from `start`, if later). `data_start` is the first bar of the data. The backtest does not
download extra history: with `period=1y` and SMA 50 the evaluated bars are about 200.

The warm-up detail is in `to_dict()["warmup"]` (Python types only; the same
in the event-driven backtest, `EventBacktestResult.warmup`), from `BaseStrategy.warmup_report`:
`{"indicators": {name: {"nan_bars", "first_valid", "first_valid_time"}}, "ready_bar"}`, with
`nan_bars` the NaN bars of the indicator over the whole series, `first_valid` the position of the first
defined bar and `first_valid_time` its date (None if never defined), `ready_bar` the first bar
with all indicators defined: on clean data it equals `warmup_bars()` (SMA 20/50: `sma_long`
from 49, RSI/MACD: `rsi`, `macd_z` and `sto`, ready from 74). `nan_bars > first_valid` reveals NaN
after the warm-up (missing data, frozen windows). During the warm-up, before `ready_bar`,
no strategy in `strategy/` gives `signal` 1 (`tests/test_warmup.py`). Mid-series instead
`RsiMacdFuzzy`, without all indicators valid, keeps the state: no entries or signal exits
while the indicator is missing (a long stays open), while the backtest's stops stay
active. `VolatilityBreakout` does the same: without squeeze or channel no entry, without the middle band or the
close no exit. Whoever adds to `generate_signals` columns that are not indicators declares
`indicator_columns` (an absent name is an error).

Indicators of `strategy/indicators.py`, from the public definitions and without code from
libraries: `atr` and `adx` (+DI, −DI, ADX) of Wilder with his average (`wilder_average`: seed = simple
mean of the first n bars), `bollinger` (population σ), `donchian` (current bar
included: for a breakout one uses `upper.shift(1)`), `williams_r`, `cci` (constant 0.015), `obv` and
`mfi`. NaN until the first full window (ATR n−1, +DI/−DI n, ADX 2n−1, MFI n; OBV none): `atr()`
takes TR₀ = H − L on the first bar, while inside `adx` the TR starts from bar 1 like +DM and −DM,
with a single NaN mask for the three. On flat prices the neutral values (%R −50, CCI 0, MFI 50, DI
and DX 0, bands closed on the price), even with prices not exact in binary like 1.1. Bollinger and CCI
are computed window by window with NumPy (not `rolling().std()`), so server (pandas 2) and
browser (pandas 3) give the same numbers even after a jump in level. OBV: a bar with close
or volume NaN is NaN and does not contribute (nor does the bar after a NaN close). `tests/test_indicators.py`: values
computed by hand, NaN only in the warm-up and the value at bar t on `data[:t+1]` equal to that
on the whole series, with pandas 2 and 3. No strategy uses them yet.

`execution="close"` (parameter of `StrategyParams`, of `/api/backtest` and of the serverless
site) executes at the close of the signal bar, P(t) = close(t-1): it is Backtrader's
«cheat-on-close», kept only for comparison with earlier results.

### Parameters of `/api/backtest` and `/api/backtest/costs`

`engine` and `trade_quantity` apply **only to `/api/backtest`**: `/api/backtest/costs` and the studies
stay with the vectorized engine (they ignore them). Responses over 1 KB arrive compressed (gzip) if the
client accepts them.

Without parameters the backtest is that of the **bot's configuration**: every missing parameter
is taken from `settings` (environment variables), so by default BTC-USD at 5 minutes over the last
5 days. The serverless site (`web/static_api.py`) has the same parameters and limits; its
defaults are those of `Settings` without environment variables. A request rejected
by the API (always **422**) is also rejected by the serverless site; the error text is the
same only for the checks made by the code (period, interval, bars, capital, inconsistent
windows), not for those FastAPI makes on the numeric limits of the parameters.

Missing period and interval (`resolve_backtest_range`, the same in both):

| In the request | Used |
|---|---|
| neither `period` nor `interval` | the bot's (`DATA_INTERVAL`, `DATA_PERIOD` reduced as the bot does) |
| `period` only | `interval=1d`, as before `interval` existed |
| `interval` only | `DATA_PERIOD`, reduced to the maximum the source gives for that interval |
| both | those requested; a combination not allowed is a 422 (it is what the dashboard sends) |

If the bot runs with an interval that the backtest does not have (`2m`, `90m`) or with a period outside the
list, the request that does not indicate them receives a 422 that says so («The bot's interval
(DATA_INTERVAL=90m) is not among the backtest ones…»); with explicit `interval` and `period` the
backtest works anyway.

| Parameter | Values | Default |
|---|---|---|
| `symbol` | 1 to 20 characters | `SYMBOL` |
| `interval` | `1m`, `5m`, `15m`, `30m`, `60m`, `1h`, `1d`, `1wk`, `1mo` | `1d` if there is `period`, otherwise `DATA_INTERVAL` |
| `period` | `1d`, `5d`, `7d`, `1mo`, `60d`, `3mo`, `6mo`, `1y`, `2y`, `5y`, `10y`, `ytd`, `max` | `DATA_PERIOD` (reduced as the bot does if too long for the interval) |
| `short_window` / `long_window` | 1–400 / 2–500 | `SHORT_WINDOW` / `LONG_WINDOW` |
| `initial_capital` | from 1 to 1e12 | `INITIAL_CAPITAL` |
| `fee_bps` / `slippage_bps` | 0–500 | `FEE_BPS` / `SLIPPAGE_BPS` |
| `execution` | `next_open`, `close` | `next_open` |
| `strategy` | `moving_average_crossover`, `rsi_macd_fuzzy`, `volatility_breakout` (list in `GET /api/strategies`); no text cleaning, an unknown name is a 422 «strategy must be one of […], received '…'» (value cut to 40 characters, same text on the site) | `moving_average_crossover`, even if the bot uses another strategy |
| strategy fields (with `strategy=rsi_macd_fuzzy`) | the 15 of `RsiMacdParams` (`rsi_window`, `macd_fast`, `macd_slow`, `macd_signal`, `sto_k`, `sto_smooth`, `norm_window`, `rsi_low`/`rsi_med`/`rsi_high`, `sto_low`/`sto_med`/`sto_high`, `sigma`, `threshold`) with the limits of `/api/strategies`; a field of another strategy (for example `short_window` with RSI, or `rsi_window` without `strategy`) is a 422 «unknown parameters for …» | the bot's `STRATEGY_PARAMS` if the bot uses that strategy, otherwise those of the class (on the site always those of the class) |
| strategy fields (with `strategy=volatility_breakout`) | `bb_window` 2–200 (20), `bb_k` above 0 up to 10 (2), `squeeze_bars` 1–200 (20), `squeeze_pct` above 0 up to 100 (5), `channel` 2–200 (20), `squeeze_mode` `absolute` or `relative` (`absolute`, case-sensitive), `squeeze_recent` 2–100 (10), `squeeze_ref` 2–200 (20), `squeeze_drop_pct` 5–95 (60) | as for the other strategy fields |
| `stop_loss_pct` / `trailing_pct` | greater than 0, less than 100 | off (in the bot only with `STOP_LOSS_PCT` / `TRAILING_PCT`) |
| `trailing_channel_bars` | integer from 2 to 200 | off (in the bot only with `TRAILING_CHANNEL_BARS`) |
| `take_profit_pct` | greater than 0, up to 1000 | off (in the bot only with `TAKE_PROFIT_PCT`) |
| `position_size_pct` | greater than 0, up to 100 | `POSITION_SIZE_PCT` limited to 0–100; if it is 0 it must be given (422 «the bot does not invest: set position_size_pct») |
| `engine` (only `/api/backtest`) | `auto`, `vectorized`, `events` (real orders of the `PaperBroker`, `strict=False`, stops included) | `auto`: `events` if the request carries a `trade_quantity` > 0 or `sizer=volatility`, otherwise `vectorized` (without parameters, everything as before) |
| `trade_quantity` (only `/api/backtest`) | finite number ≥ 0 (0 = share of the cash); > 0 with `engine=vectorized` is a 422 | 0; with `engine=events` the bot's `TRADE_QUANTITY` (≤ 0 = share) **only if symbol and candles are the bot's** (2 BTC are not 2 SPY shares), otherwise 0; on the serverless site 0, as `Settings` |
| `sizer` (only `/api/backtest`) | `auto`, `percent`, `fixed` (requires `trade_quantity` > 0), `volatility` (only with the event-driven engine: with `engine=vectorized` it is a 422); `trade_quantity` > 0 only with `auto` or `fixed`; no text cleaning | `auto` (fixed quantity with `trade_quantity` > 0, otherwise share); with `engine=events` the bot's `SIZER` **only if symbol and candles are the bot's** and the request does not carry a `trade_quantity` > 0 (which wins, as an explicit `sizer` wins over the bot's `TRADE_QUANTITY`); on the serverless site `auto` |
| `risk_pct` / `atr_mult` (only `/api/backtest`) | finite numbers, greater than 0 and at most 100 (checked also with another `sizer`) | the bot's `SIZER_RISK_PCT` / `SIZER_ATR_MULT`; on the serverless site 1 / 2 |
| `atr_window` (only `/api/backtest`) | integer from 1 to 500 | the bot's `SIZER_ATR_WINDOW`; on the serverless site 14 |
| `lens` (only `/api/backtest` and `POST /api/jobs kind=backtest`) | `off`, `1m`, `5m`, `15m`, `30m`, `1h`, finer than the backtest's candles; anything else is a 422 «lens must be one of […], received '…'» or «lens=… is not finer than the backtest candles…» | `off` (no new key in the response) |
| `rating_filter` (only `/api/backtest` and `POST /api/jobs kind=backtest`) | `off`, `not_sell`, `buy` (spaces and capitals tolerated, empty = `off`); anything else is a 422 «rating_filter must be off, not_sell or buy (empty = off), received '…'» | `off` (no new key in the response; costs and studies ignore it) |
| `costs_breakdown` (only `/api/backtest`) | `true` or `false` (as FastAPI: also `1`/`0`, `yes`/`no`, `on`/`off`; no spaces at the edges) | `false`: the response's `costs_breakdown` field is `null`; with `true` gross, commissions, slippage and net (up to two more backtests) |

- Metrics are annualized with `bars_per_year(interval, market of the symbol)`: 365 × 288 for
  BTC-USD at 5 minutes, 252 × 7 for a stock at 1 hour, 52 for weekly candles. The
  exception is the intraday mock series of stocks and forex: it is continuous 24/7, so the factor is
  measured from the dates of the series (`bars_per_year=None`) instead of from the exchange session.
- The mock series covers the requested period: one bar every 5 trading days for `1wk` (Friday)
  and every 21 for `1mo` (end of month).
- `/api/backtest` (and the serverless site, with the same module `web/report.py`) also reports
  `assumptions` — `data_source`, `data_warning` (true with mock data, also as a fallback),
  `period_start`, `period_end`, `data_start`, `warmup_bars`, `bars`, `execution` (`mode` and `rule`,
  a sentence), `fee_bps`, `slippage_bps`, `sizing` (`position_size_pct`, `trade_quantity_modeled:
  false`; with `engine=events` `position_size_pct` — None with the fixed quantity —, `trade_quantity` and
  `trade_quantity_modeled: true`), `stops`, `annualization` (`bars_per_year`, `method`: `market` or
  `measured`), `initial_capital`, `engine` (`vectorized` or `events`), `dataset_sha256` and `dataset_rows` — and
  `benchmark_metrics` (`total_return_pct`, `cagr_pct`, `annual_volatility_pct`, `sharpe_ratio`,
  `max_drawdown_pct` of the Buy & Hold of the same period, with the same functions as the strategy's
  metrics). The fingerprint is the SHA-256 of the data passed to the backtest, warm-up included:
  index in nanoseconds and OHLCV in float64, the same with pandas 2 and 3; for real data (snapshot,
  Yahoo) it is the same in the browser and on the server, while the mock series generated by Pyodide may
  differ in the last digit (WebAssembly's libm) and have another fingerprint.
- `bars` (for the price chart): one entry per point of `equity_curve`, with the same
  date, `open`, `high`, `low`, `close`, `sma_short` and `sma_long` (8 significant digits; None if
  missing). The averages come from the backtest's signals (with the event-driven engine from `generate_signals` on the
  same data): the API and the serverless site compute them with the same code (`web/report.py`).
- `trade_levels` (only with `stop_loss_pct`, `take_profit_pct`, `trailing_pct` or `trailing_channel_bars` on):
  one entry per `round_trips` row, same order, `{"first", "last", "stop", "target"}`. `first` and `last` are
  positions in `bars` (inclusive), the bars on which the exit was checked; `stop` is `[[position, level], …]`,
  a new item only when the active level changes (`[]` without a stop); `target` is a number or `null`.
- With `engine=events` the response has the same keys (`metrics`, `equity_curve`, `trades`,
  `round_trips`) plus `rejected` and `skipped` (orders rejected by the broker and orders due but not
  sent), listed up to 50 with the total in `rejected_total` and `skipped_total`; orders carry
  `quantity`, `fee` and `reason` (with the request's symbol), **without `order_id`** (random uuids, which
  would make two equal responses different). The metrics say `engine`, `strict`, `sizing`
  (`fixed` or `percent`), `trade_quantity`, `rejected_orders`, `skipped_buys` and `skipped_sells`.
- The response reports `symbol`, `interval`, `period` and `data_source` actually used. With intraday candles
  the dates of the curve and of the trades also have the time (`2026-11-27T13:35:00`), so
  they are all different.
- Intraday history of the source: `1m` up to 7 days; `5m`, `15m`, `30m` up to 60 days; `60m`
  and `1h` up to 2 years. A longer period, an interval or a period outside the list, insufficient
  data for the long average or more than 20,000 bars give **422** with the reason in the `detail`
  field (on the serverless site the same message), never a 500.
- On the serverless site the price snapshot is daily: it applies only to `interval=1d`. With
  the other intervals the computation uses the mock series and declares it in `data_source`.
- `/api/status` reports in `params` the bot's configuration with the same names
  (`short_window`, `long_window`, `fee_bps`, `slippage_bps`, `initial_capital`, `interval`,
  `period`, `position_size_pct`) plus `trade_quantity`: passed as they are to `/api/backtest` they are
  a valid request: with a fixed quantity (> 0) the `auto` engine uses the event-driven one, which
  models it (it used to be ignored). It remains a 422 when the bot does not invest
  (`position_size_pct` 0: the share must be greater than 0). `position_size_pct` is the share the bot
  really invests, `POSITION_SIZE_PCT` limited to 0–100 (before it was the raw value, and 150 gave
  422); `trade_quantity` is `TRADE_QUANTITY` if the bot uses it (> 0), otherwise 0. There are also
  `sizer` (the one the bot uses: `percent`, `fixed` or `volatility`), `risk_pct`, `atr_mult` and
  `atr_window` (the `SIZER_*`): with a fixed-risk bot `sizer=volatility` brings the `auto` engine to
  the event-driven one.

### Trades and metrics

`BacktestResult.round_trips` (and `round_trips` in the response of `/api/backtest`) is the table of
trades: entry and exit, executed prices, bars, gross and **net** return
`(P_out / P_in)·(1 − c)² − 1`, PnL and commissions in currency, quantity, MAE/MFE from lows and highs,
`status` and `exit_reason`. The trade still open at the end of the period is there, with `status = "open"`, valued
at the last close and with the entry commission only; it does not enter the statistics
(`open_trades` counts it). Win rate, average gain and loss, profit factor and `avg_trade_pct` are
computed on the nets: a trade at +0.05% gross with a 10 bps commission is a loss of 0.15%.
Always on the nets (logic of the TradeTracer summary): `expectancy_pct` = share of winners ×
average gain − share of losers × |average loss|; `accuracy_magnitude_pct` = gross profit /
(gross profit + |gross loss|) and `accuracy_frequency_pct` = winners / total;
`max_consecutive_wins`, `best_trade_pct`, `worst_trade_pct`; `fragility_ratio` = (maximum tail
loss / median gain of the winners) × (tail losses / trades), where a loss is a tail one
if it is worth at least 3 median gains (0 if there are none). Example: +2, +4, +6, −1, −15% →
expectancy −0.8%, accuracy 42.86% and 60%, fragility 0.75.
With fewer than 30 round trips `sample_warning` is true: the sample is too small to trust
win rate and expectancy. The API's response (and the serverless site's) adds
`expectancy_ci95_pct` and `win_rate_ci95_pct`: 95% bootstrap intervals (2000 resamples
of the net PnLs per trade, fixed seed 12345, `None` with fewer than two trades). In Python
`res.metrics` contains them only if requested, `backtest(data, confidence=True)` (or
`compute_metrics(…, confidence=True)`): grid and genetic do not compute them.
Other metrics: `exposure_pct` (share of bars in position), `calmar_ratio` (CAGR / |max
drawdown|), `max_drawdown_duration_bars` (consecutive bars below the previous peak) and the
Sortino with the standard downside deviation, `√(mean(min(excess, 0)²))` over all bars
(before it was the standard deviation of the negative returns only: on mock SPY SMA 20/50 it goes
from 0.13 to 0.16, on mock BTC-USD from 1.897 to 1.899).

In the JSON (`to_dict`, API and serverless site) dates are `YYYY-MM-DD` with daily data and
date and time in ISO format with intraday data, where the date alone would be equal for all the bars
of a day.

**Lens on ambiguous bars** (Python only, not in the API and site). A bar in position is
ambiguous when, without a gap at the open, the low touches the stop (fixed or trailing) and the high the
target: from the candle alone one cannot know which came first and the prudent rule (stop) applies.
`backtest(data, lens=fine_candles, lens_interval="1d")` (also `position_path(..., lens=...,
lens_interval=...)` and the event-driven backtest) uses finer candles (`high` and `low` columns, for example
at 5 minutes for daily bars) **only for those bars**.

- Window of bar t: [start of t, min(start of t+1, start of t + duration)), with the duration from
  `lens_interval` (`"5m"`, `"1h"`, `"1d"`, `"1wk"`, `"1mo"`… or a `pd.Timedelta`; from one day up it is
  calendar-based, so the 23-hour daylight-saving day stays one day: this holds for an index
  with a time zone; with the UTC index without a time zone, the one the fetcher produces, `"1d"` is a fixed 24 hours, because in
  UTC there is no daylight saving). Never the sub-candles of the
  next bar; with the duration the outcome of a bar depends neither on the following bars nor on
  the start of the evaluation. Without `lens_interval` the last bar does not use the lens (`unresolved`).
- Check: at least one sub-candle, no missing value, high >= low, and the lens must
  **reproduce the bar's extremes** (high and low equal within the relative tolerance 1e-6):
  if outside they are inconsistent, if they do not reach them they are incomplete, because the missing data would make
  the visible level win. In both cases the prudent rule.
- They are walked in order: the first sub-candle that touches **only one** level decides, at the stop or at the
  target as always. They do not decide (prudent rule): a sub-candle that touches both levels and,
  with the trailing, a sub-candle that before the decision exceeds the peak at the start of the bar. The
  trailing rule stays per bar (peak from the highs of the previous bars): updating it inside the
  bar only on the ambiguous bars would make the rules different between ambiguous and non-ambiguous bars.
- Levels at the start of the bar, gaps at the open at the open, the other bars do not change.
- Limits: with sessions spanning midnight (futures, some forex: the daily bar has the
  date of the day but the session begins the evening before) or with data before the open and after the
  close in the lens, the sub-candles in the window are not the bar's session: they exceed the
  extremes or do not reproduce them and the prudent rule applies.

With the lens the metrics have `lens` = `{"used", "ambiguous_bars", "resolved", "unresolved"}` (`used`
true if there are active stops; `unresolved` are the ambiguous bars decided by the prudent rule); without the
lens the key is not there and the results are bit-identical.

**Relative to the Buy & Hold, risk profile and months.** The response of `/api/backtest` (also of the `kind=backtest`
jobs and of the serverless site, which use the same `web/report.py`) has three more keys, computed
afterwards on the equity already ready: `res.metrics`, grid and genetic do not change, and the previous fields are
identical (`tests/test_relative_months_integration.py`).

- `relative_metrics`: returns **per bar** of the strategy and of the Buy & Hold of the
  same curve (`benchmark_curve`, same capital and period), from the first bar in which the Buy & Hold is invested
  (t0 + 1, after the warm-up); `beta` = cov/var, `alpha_annual_pct` = Jensen's alpha (mean strategy excess −
  beta × mean B&H excess) × bars per year, `correlation`, `tracking_error_pct` = deviation of the active returns ×
  √bars per year, `information_ratio` = mean/deviation of the active returns × √bars per year, with the same bars
  per year and the same risk-free rate as Sharpe and Sortino (with intraday candles they are per-candle metrics).
  Under 30 bars they are computed anyway with the warning «unreliable estimates»; the IR is not defined with a tracking
  error under 0.01% a year (`RELATIVE_MIN_TRACKING_ERROR_PCT`: an always-invested strategy has beta 1 and alpha 0,
  and with the event-driven engine only rounding noise would remain). Method and notes are in the response.
- `risk_profile`: for the strategy **and** for the Buy & Hold time below the peak of the
  worst drawdown (from the last bar at the peak to the first return to that peak; «not recovered» if at the end of the
  period it is still below), average time of the recovered drawdowns, recovery factor (return / |max drawdown|) and a
  class with **our own thresholds, declared in the response** (`thresholds`, `rules`) and to be tuned: cautious if max
  drawdown < 10% **and** annual volatility < 15%, aggressive if max drawdown > 25%, otherwise moderate; recovery
  fast under 20 bars, slow over 100, medium in between. The class is decided on the values shown (2 decimals), so that
  number and class coincide; under 30 bars no class («unclassified: fewer than 30 bars»,
  `RISK_UNCLASSIFIED_TEXT`). The thresholds are in bars: with 5-minute candles «slow» means a few hours, and the
  page also shows the days.
- `monthly_summary`: from the rows of `monthly_returns` (same numbers), the first and last
  month always partial (`partial_months`), arithmetic mean of the whole months and of all months per strategy and Buy &
  Hold, positive whole months and compound (= total return of the curve). Fewer than 3 months: no mean over the whole
  months (`note`); non-date index: no months (`MONTHLY_NO_MONTHS_TEXT`).

### Event-driven backtest

`backtest/event_driven.py` redoes the backtest bar by bar with the **same `PaperBroker` as the
bot** and the same steps as `TradingEngine.run_cycle` (signal -> `Target` -> `RiskManager` ->
`Sizer` -> `Executor`), like Zipline Reloaded and Backtrader: it serves to verify the vectorized one.
Also on the serverless site, with `engine=events`: the broker no longer imports `config` at startup.
```python
from backtest.event_driven import parity_report, run_event_backtest
res = run_event_backtest(strategy, data)                     # cash share from the parameters
res = run_event_backtest(strategy, data, trade_quantity=2)   # fixed quantity, like TRADE_QUANTITY
res = run_event_backtest(strategy, data, volatility={"risk_pct": 1, "atr_mult": 2, "atr_window": 14})  # SIZER=volatility
parity_report(strategy, data, strict=False)                  # comparison with BaseStrategy.backtest
```

- `strict=True` (default): at every bar the strategy receives only `data[:t+1]`; it is O(n²).
  Measured times (mock BTC-USD at 5 minutes): SMA 1.5 s for 1440 bars and 6.9 s for 6048; RSI/MACD 6.3 s
  and 38 s. For long series use `strict=False`, which computes the signals once (0.1 s) and gives the same
  result for strategies without look-ahead (`tests/test_lookahead.py`); strict serves to prove it.
  In both a NaN signal is an error, as for the bot.
- Start: the latest bar among the warm-up (`warmup_bars()`), `start` and the last of the
  shortest series that the strategy accepts (`metrics["signal_min_bars"]`): before it the strategy rejects
  the data (`InsufficientDataError`), as with the bot. For every strategy in `strategy/`
  `signal_min_bars` = `warmup_bars()` + 1 (`tests/test_strategy_contract.py`), so the start is
  that of the vectorized one (RSI/MACD: warm-up 74, 75 bars, start from bar 74);
  `parity_report` in any case starts the vectorized one from the same bar.
- `next_open`: the decision at the close of t−1 is executed on bar t at the reference price
  (open, or previous close if missing), with the date of t; the quantity is computed there, at the
  execution price (order by value). `close`: equity of t recorded, then order at the close of t.
  A signal that changes on the last bar is `pending_order`.
- Stop loss, take profit and trailing stop with the same per-bar rule as the vectorized one
  (`_bar_exit`): with `next_open` the decision of t−1 is executed at the open, then, in position, the
  bar is checked (on the entry bar no gap and stop at min(level, open)), then the equity at the
  close, then the decision of t; with `close` the check starts from the bar after the order, gap included.
  The exit is a SELL at level X sent to the broker (executed at X·(1 − s), with commission and reason
  `stop_loss`, `take_profit` or `trailing_stop`), which does not go through the risk check; no
  re-entry until the signal returns to 0 (and no pending BUY). Metrics `exit_reasons` and, with
  `lens=`, `lens`, like the vectorized one. `high` and `low` are needed. The bot applies the strategy's stops
  only if set (`STOP_LOSS_PCT`, `TAKE_PROFIT_PCT`, `TRAILING_PCT`), with the rule of
  this engine with `close` (see «Strategy by name, lens and stops in the bot»); the bot's protections stop (`RISK_STOP_LOSS_PCT`) is
  at the cycle, at the market price: here it is a `RiskManager` that asks for the sale, and the SELL carries the
  target's reason, `risk_stop_loss` (in `trades`, `round_trips` and `exit_reasons`, which in the event-driven backtest
  also has this key). The risk notes, per bar, are in `risk_notes`.
- Which bot it represents: with `close`, daily data and `strict` it coincides order by order with
  `run_cycle` called once per bar, for any pair of windows: bot and backtest
  evaluate from the same bar (`TradingEngine.bars_needed` = `warmup_bars() + 1`, or more if the
  strategy asks, like `signal_min_bars`). The bot computes the signal on closed candles, for
  every interval, and executes at the last price, with one decision per cycle and not per bar: on
  GitHub Actions one per hourly candle (`pages.yml` uses `DATA_INTERVAL: 1h`); on the VM, with
  5-minute candles and a 60 s cycle, it evaluates about 5 times per candle, but the signal is
  recomputed only on a new candle. That rhythm is not modeled here.
- Sizing like the bot: fixed quantity if `trade_quantity` > 0 (<= 0 means share, like
  `TRADE_QUANTITY`), otherwise `position_size_pct` of the cash (default that of the strategy).
  The share follows the vectorized one and `/api/backtest`: 0 < share <= 100, otherwise `ValueError` (the bot
  would limit 150 to 100; its effective share is `resolve_position_size(None, POSITION_SIZE_PCT)`).
  A rejected BUY (insufficient cash) goes into `rejected`; as in the bot (same `Executor`) it retries only if price or costs drop, or side, quantity or cash change.
- `risk`: a `RiskManager` that receives price and account (default `NoRisk`) and, in `RiskContext`,
  `bar` (ISO date of the bar on which one decides), `equity` (cash + position × close, exact values
  of the broker: the same as the curve's) and `entry_price` (executed price of the last BUY if the position
  is open, otherwise None). A decision with `target` None and `note` (intended protection, not a
  block) when a BUY was due gives an entry in `skipped` with the note as the reason. After a protections
  stop (`risk_stop_loss`) the bot does not re-enter until the signal returns to 0: in the backtest **every
  bar with signal at 1** of that wait is a BUY due and not sent, so an entry in `skipped` with
  the note and one more in `skipped_buys` (they are not lost orders, it is the intended wait). `DataGuard`, which
  checks provenance and age of the data, makes no sense here and is a `ValueError`.
- Result: equity from the broker's cash and position, real orders (`trades` with quantity, commission
  and the date of the execution bar, the same as the broker's ledger), Buy & Hold and metrics like the
  vectorized one, with `engine = "events"`, `sizing`, `rejected_orders`, `skipped_buys` and
  `skipped_sells` (orders due and not sent: one entry per bar). `round_trips` from the orders:
  sum of `pnl` = final equity − capital; `net_pct` = pnl / (value + entry
  commission), so (1 + `net_pct`) is the vectorized one's divided by (1 − c²).

**Parity.** On SPY 2y daily and BTC-USD 5d at 5 minutes, with `next_open` and `close`, for every
strategy in `strategy/` (also RSI/MACD with short windows), commission 0–500 bps, slippage 0–20 bps,
share 100%, 50% and 30% and prices multiplied up to 1e5: same trades (dates and sides), prices bit-equal,
same pending order. The equity differs only because of two known rules, proved in
`expected_event_equity`:

- the vectorized one deducts w·E·c at entry, the broker pays the commission on the value,
  w·E·c/(1 + c). Inside each trade the broker is therefore worth (1 − w) + w·G/(1 − c²) instead of
  (1 − w) + w·G (G = growth of the invested share): with w = 1 the factor is exactly
  (1 − c²)^−entries, with w < 1 it lies between 1 and that (about w·c² per entry);
- the broker buys the ideal quantity q* = w·E/(P·(1 + c)) rounded down to the millionth,
  q = ρ·q*: then V_b = 1 − w·ρ + w·ρ·G/(1 − c²). The effect grows with price / capital and with
  entries: with BTC ×1e5 and w = 30% without this correction the gap would be ~1e-3.

`parity_report` computes the expected equity with the broker's real quantities and checks that they are the
ideal ones rounded (`max_quantity_gap` between 0 and 2e-6). Without corrections the gap reaches 3.75e-6
(BTC, 15 entries at 5 bps) and 7e-4 and beyond with 100–500 bps; with the corrections it is at most 1.7e-14
over 144 combinations, at any price (test tolerance 1e-9, `tests/test_event_driven.py`). With `execution="close"` and
`strict=True` the event-driven backtest coincides, bar by bar and order by order, with
`TradingEngine.run_cycle` called on the same daily data (share 100% and 60%, fixed quantity,
fixed risk per trade with cap 100% and 30%; SMA 10/30, 5/20 and 8/21, also with the signal already at 1
on the first evaluated bar).

With stops (`tests/test_event_stops.py`): stop loss, take profit, trailing and all three together ×
`next_open`/`close` × commission 0–500 × slippage 0–20 × share 100/50/30 on SPY (reduced grid on
BTC at 5 minutes), plus RSI/MACD and data with ambiguous bars and lens: same trades, same reasons, prices
bit-equal, same pending order; equity with the same two corrections within 1e-9 (over the 256
test combinations at most 3.5e-13; in QA's independent check the maximum is 2.6e-10, with
slippage of 150 bps). An exit on the entry bar (2892 trades in the grid) is an
entry and an exit on the same bar: `in_market` stays 0 and `expected_event_equity(...,
same_bar=...)` counts it with the same formula.

### Volatility sizing

With `SIZER=volatility` (off by default) at every BUY a fixed share of the cash is
risked: the theoretical stop is at `SIZER_ATR_MULT` × Wilder's ATR (`SIZER_ATR_WINDOW` candles) of the
**signal candle**, so

    quantity = cash × SIZER_RISK_PCT / 100 / (SIZER_ATR_MULT × ATR)

at most `POSITION_SIZE_PCT` % of the cash (net of commission and slippage), rounded down to 6
decimals. Example: cash 10,000, risk 1%, stop at 2 × ATR 50 → 100 / 100 = 1 unit; with ATR 25 → 2
units. The more the market moves, the less is bought; with a tiny or zero ATR the cap rules, identical to
`POSITION_SIZE_PCT`. The risk capital is the cash: the BUY starts only from a zero position, when
cash and equity coincide. The stop only serves to size: neither the bot nor the backtest places it. It is the
rule of the stop on ATR multiples combined with risk sizing (risked share / distance of
the stop, rounded down); formula and code written from scratch (`core/pipeline.VolatilitySizer`).

- No look-ahead: the bot computes the ATR on closed candles (never on the one forming); the event-driven
  backtest computes it once on the whole series and reads it at the signal bar (t − 1 with
  `next_open`, never the execution bar; t with `close`). Wilder is causal: same value on the same
  series; with windows that start from different bars the difference shrinks by a factor (w−1)/w at every
  bar (w = `SIZER_ATR_WINDOW`). The bot downloads its own period (`DATA_PERIOD`), not the whole history of the
  backtest: between the two a small difference may remain until many bars have passed.
  `tests/test_volatility_sizer.py` tests equality order by order on the same series.
- Without ATR (fewer than `SIZER_ATR_WINDOW` candles with high, low and close) the BUY is skipped with the reason
  («BUY skipped: ATR(14) of … not available on the signal candle …»), the same in both engines.
- Event-driven engine only: with `sizer=volatility` the `auto` engine of `/api/backtest` becomes `events`,
  `engine=vectorized` is a 422 and `parity_report` is a `ValueError`. The response's assumptions
  (`assumptions.sizing`) say `sizer`, `risk_pct`, `atr_mult`, `atr_window` and the rule; commissions and
  Buy & Hold stay as always. Same parameters in the jobs (`POST /api/jobs?kind=backtest`) and
  on the serverless site (defaults of `Settings`: 1, 2, 14).
- `deploy/compose.yml` and the workflows do not pass `SIZER*`: in production it stays off until it is
  decided to turn it on.
### Technical consensus

`GET /api/rating?symbol=SPY&timeframes=15m,1h,1d` (both optional: the bot's symbol,
all timeframes) gives a «consensus» summary for 15 minutes, 1 hour and 1 day: 21 indicators of
`strategy/indicators.py` vote +1 (buy), 0 or −1 (sell) on the **last closed candle** (the bot's
rule: closed both now and at the download time, so a candle taken from the cache while it was forming
does not vote; without the download time the last one stays open); those that cannot be computed (warm-up, MFI without volume) do not
count. Balance = (buy − sell)/voters: neutral within ±0.1, «strong» beyond ±0.5, with at least 8 voters
(otherwise «insufficient data»). Voters, in order: SMA and EMA 10/20/50/100/200 (close above or below),
RSI 14 (30/70), stochastic 14/3/3 (20/80 and K against D), CCI 20 (±100), ADX 14 (above 20, +DI against −DI),
Williams %R 14 (−80/−20), MACD 12/26/9 (histogram), MFI 14 (20/80), Bollinger 20/2 (outside the bands),
Parabolic SAR, Ichimoku 9/26/52/26 (cloud and tenkan/kijun) and ATR trailing stop 14/3; the details are in the
docstring of `strategy/rating.py`. Rules written from scratch, inspired by the public description of
TradingView's «Technical Ratings»: the numbers may differ from its own. Groups: `moving_averages` (averages,
Ichimoku, PSAR, ATR stop) and `oscillators` (the other eight).

The response also has the classic and Fibonacci **pivots** from the last closed daily candle (only
when 1d is among the requested timeframes). History downloaded: 1 month at 15 minutes, 3 months at 1 hour, 2 years
daily, with a separate fetcher (5-minute cache) that does not change the source of the bot's last download;
at most 2 requests at once (beyond: 503 with `Retry-After: 5`) and a single WARNING per type of
download error. A timeframe that cannot be downloaded stays `available: false` with the reason;
`data_warning` is true on the simulated series. On the serverless site (`web/static_api.rating`) there is only the
daily one, from the snapshot (with its time, `updated_at` of `data/index.json`) or from the mock series (last
candle open): 15m and 1h stay «only with the server». API and site give the same response and the
same error texts (`tests/test_rating.py`). It is a technical reading, not advice or a forecast.

**Optional bot filter (`RATING_FILTER`).** Off by default (no download). With
`not_sell` the bot sends a new BUY only if the daily consensus is neither «sell» nor «strong sell»;
with `buy` only with «buy» or «strong buy». Consensus not available (fallback data, insufficient
data, error) = no BUY. Sales, the bot's stops and open positions never consult it, and
the bot calls it last, only for a BUY that would go out (after the block for candle quality and
the wait for the crossover). The denied BUY is «skipped» (`skipped` and `risk_note` of the signal, log «Consensus
filter on …»), not a block of orders; the consensus is reused for 15 minutes. State in `/api/status` → `rating_filter` (null if off) and in the signal
`rating_filter` (`label`, `score`, `bar`, `allowed`) in the cycles in which the filter evaluated.

**The filter in the backtest.** `rating_filter` (`off`, `not_sell`, `buy`) of `GET /api/backtest`, of the
`kind=backtest` jobs and of the serverless site applies to the backtest the same rule as the bot. The label of day D
(`strategy.rating.daily_rating_labels`, same rule as `summarize`) holds from the first bar with time ≥ D + 1 day
(the close of `last_closed`, without the one-minute margin). A BUY executed on bar i goes through only if the label
in force on i is allowed by the mode: with daily candles the label of t decides the BUY born from the signal of t and executed
on t + 1. A denied BUY is a «skipped BUY», retried at every bar while the signal stays at 1; missing label = no BUY.
Sales, stops and open positions do not consult it; after a stop the stretch with the signal at 1 stays «already entered», as in the
bot. The last bar is not filtered (it is `pending_order`). Data: with daily candles the consensus uses the same bars as the
backtest; with other intervals (intraday, but also 5d, 1wk and 1mo) the server downloads the 1d candles (2 years) from the
bot's consensus fetcher. Without a server, with the simulated series, or with a failed, empty or unreadable download the filter stays
**off**: the response is 200, `assumptions.rating_filter` has `used: false` and the reason («filter off, no BUY
skipped»). Off (default) no download and no new key, except the field `rating_filter: "off"` in
`metrics.params`; on, `assumptions.rating_filter` (`mode`, `used`, `reason`, `daily`, `data_source`, `rule`) and
`metrics.rating_skipped_buys`. Costs and studies ignore it, like `lens` and `engine`. In Python: field `rating_filter` of
`StrategyParams`, `RsiMacdParams` and `VolatilityBreakoutParams`, `backtest(..., rating_daily=candles_1d)` and `run_event_backtest(..., rating_daily=...)`;
a `rating_filter` that is on without `rating_daily` is a `ValueError`. The dashboard has the «Consensus filter
(daily)» menu, which «Use the bot configuration» sets like the bot.

### Protected control endpoints

`POST /api/bot/*` requires the header `X-API-Key: <CONTROL_API_KEY>` when the
variable is set. In the dashboard the key is entered at the top right.

```bash
curl -X POST -H "X-API-Key: $CONTROL_API_KEY" https://quant.<IP-with-dashes>.sslip.io/api/bot/start
```

#### Fixed-name orders and emergency commands

**`client_id`.** Every order of the bot has a fixed `client_id`, `YYYYMMDD-HHMM-SYMBOL-side-rule`, with
the UTC date and time of the **closed candle that gave the signal** (not the time of the cycle), the side in lower case
(`buy`/`sell`) and the rule (the name of the strategy; `manual_flatten-<Idempotency-Key>` for «Close everything and stop», tied to the command and not to the candle; without a key, the time of the command), for example
`20240305-1400-BTC-USD-buy-moving_average_crossover`. `Order.id` stays random. Before sending, the `Executor`
looks for the `client_id` among the broker's orders: if it is already there it does not send and writes «order already sent» in the log with the
`client_id` (`signal["skipped"]` says so); the `PaperBroker` does the same check inside `place_order` too, under
the lock, so two engines on the same broker do not send two orders. Orders without a `client_id` (event-driven backtest,
serverless site) stay as they were: the `client_id` key is not in their JSON. The `client_id` protects two engines that see the same broker and the same candle redone after a crash; two
processes on the same SQLite archive are stopped instead by the archive lock (the second one has its orders suspended), and
two separate copies of `status.json` and `broker.json` are two distinct accounts. The `client_id` is stored in the
saved account (`broker.json`, SQLite archive, column `raw` of the `orders` table).

**Uncertain outcome.** A real broker, after a timeout or a network error following the send, raises
`OrderOutcomeUnknown` (it is not an order state: `ORDER_STATUSES` does not change). The engine re-reads account and orders:
if there is an order with that `client_id` it uses it (position updated, no second send); if there is none, no
new send, the symbol goes into `uncertain_symbols`, warning in the log (ERROR) and in `/api/status`, and new orders
on that symbol (sales too) are skipped with the reason in `signal["skipped"]` (it is not `orders_blocked`). The
block is lifted only by hand: `POST /api/bot/unblock?symbol=SPY` (protected; the symbol is in the query, not in the body,
because CORS admits only `X-API-Key` and `Idempotency-Key`; 404 if it is not blocked, 422 if the symbol is not valid) or the
«Unblock SYMBOL» button (with confirmation). The `PaperBroker` never produces an uncertain outcome: the option
`simulate_unknown_next` is only for tests and cannot be reached from configuration or API. Alpaca and ccxt stay
placeholders, the default broker stays `paper`.

**«Close everything and stop» and `kill_switch`.** `POST /api/bot/flatten` (protected, `Idempotency-Key`
optional as for `run-once`: a double tap with the same key sells once) saves `kill_switch = true`,
stops the bot and sells the whole position at the price of the last cycle (`last_prices`, broker slippage as for
every sale) with reason `manual_flatten`. With `kill_switch` active no new BUY (even after a restart or the
takeover by the relay); sales, protection stops and strategy exits go through. `POST /api/bot/resume`
(protected) removes it, but does not restart the bot: «Start» is needed. Without a position: only stop and `kill_switch`. On the standby
server with the VM up `flatten` answers 409 like `run-once`; if a cycle does not end within 60 s it answers 409 without
selling (`kill_switch` stays active). `kill_switch` is the state field that was first called that
(it is not an environment variable). After «Resume» a BUY with the same `client_id` as one already executed in the same
candle stays «already sent»: the BUY becomes possible again from the next candle.

**Where `kill_switch` and `uncertain_symbols` are kept.** `/api/status` and `status.json` report them (`kill_switch`
boolean, `uncertain_symbols` list of `{symbol, client_id, side, since}`; `engine.status()` does not change). They are
reloaded from: the SQLite archive (`STATE_DB_PATH`, columns `snapshots.kill_switch` and `snapshots.uncertain_symbols`,
added by themselves to old archives) and `status.json` of the `bot-state` branch (a value of the wrong shape stops
the run with the error on the page: never a restart with the block removed). Limits:

- **VM:** the block survives a restart only if `STATE_DB_PATH` is on, and today on the VM it is not (the
  variable and a volume in `deploy/compose.yml` are needed): without an archive a restart starts from a new account with
  `kill_switch` off, as already happens to the account. Turning it on is a separate item.
- **Relay on Render:** the VM exposes `kill_switch` in `/health` (outside `standby`, which reads the sentinel);
  the probe reads it and, when the bot is taken over, Render copies it into its engine (only from off to on, never the
  opposite). If Render restarts while the VM is already down, it does not know. Pressed on Render, it holds on Render until it
  restarts (like the manual stop).
- **Saving:** `uncertain_symbols` is saved at the end of the cycle; a crash right there loses it, but the `client_id`
  still protects the same candle. `kill_switch` is saved before and after the emergency sale.
- The «Close everything and stop», «Resume» and «Unblock» buttons are not on the serverless site; the rows
  «Emergency switch» and «Blocked orders (uncertain outcome)» are, from `status.json`.

### Approval on Telegram

With `BOT_MODE=approval` the bot does not send the strategy's orders by itself: it prepares them and asks for a tap on
Telegram. With `BOT_MODE=auto` (default, also when empty) everything stays as it is: orders go out on their own.

- **Variables** (environment only, never in files, logs, messages, `/api/status` or the dashboard):
  `BOT_MODE` (`auto` | `approval`; anything else = startup error), `APPROVAL_TTL_MINUTES` (default 10, from 1 to 60),
  `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (both needed). With `BOT_MODE=approval` and no token and chat, startup
  writes an ERROR and no new strategy order goes out; protections and protection exits stay active.
- **The cycle.** Signal, protections and sizing as today, then the order is *prepared* (state `pending_approval`,
  fixed name, expiry) and two plain-text messages arrive: the details (symbol, side, quantity, candle
  price, reason, protections, account state and the word SIMULATION while the broker is `paper`), then a line with the
  expiry time and the buttons «✅ Proceed» and «❌ Leave it».
- **«Proceed»** before the expiry: protections (on a copy of their state), kill_switch and budget are checked again
  on the current prices; if they pass the order goes out with the same fixed name, otherwise a message gives the
  reason. The prepared quantity is not resized: if it can no longer be paid for, the order is refused. After the
  expiry, on an order already closed or on a second tap the answer is «expired» and no order goes out (the switch from
  waiting to sending is atomic: a double tap makes a single order). «Leave it» cancels; the same proposal is not made
  again until the signal changes side or you write `/repropose`.
- **Commands** (only from the `TELEGRAM_CHAT_ID` chat; other chats are ignored and logged without the content or the
  id; commands older than the expiry are ignored): `/status`, `/repropose` (re-checks the signal on the current prices
  and, if it still holds, makes a new preparation with a new fixed name), `/stop` (the Close everything and
  stop, with a confirmation button valid until the expiry) and `/resume`.
- **Protections and exits.** `RISK_STOP_LOSS_PCT`, the daily limits and «Close everything and stop» go
  out without approval and are only notified. The strategy's sells, the BUYs and the exits of
  `STOP_LOSS_PCT`/`TAKE_PROFIT_PCT`/`TRAILING_PCT` ask for approval: for the latter the exit state does not advance
  until a decision is made, the candle is checked again at every cycle and the approved sale happens at the current
  price, not at the stop level (in the backtest it is at the level: known difference, see `tests/test_bot_exits.py`).
- **Reading.** Long polling (`getUpdates`), no webhook, and only from the active bot (the VM, or Render after taking
  over the relay; with the VM on Render it does not poll Telegram). Two readers on the same bot give HTTP 409,
  reported in `/api/status`. If Telegram does not answer: no new order in approval, positions watched and protections
  active, warning in the logs and in `/api/status["approval"]["telegram"]` (`ok`, `last_error`, `last_ok_at`); no
  error stops the bot.
- **Restart.** Pending orders are saved in the state (SQLite archive, column `snapshots.approvals`, and
  `status.json`); after a restart the expired ones are closed with a message and none goes out by itself.
- **Notifications** (also with `BOT_MODE=auto`, if Telegram is configured): orders executed or rejected, cycle error
  (only if the text changes) and unreliable data (and when it is good again).
- **The backtest does not simulate approvals**: it treats them all as given («Approvals» row in the assumptions of
  `/api/backtest`, in the static site and in the dashboard).

Known limits: `deploy/compose.yml`, `render.yaml` and the workflows do not pass `TELEGRAM_*`, `BOT_MODE` and
`APPROVAL_TTL_MINUTES` (as for Alpaca: whoever deploys must add them, and to `config/bot.json`); the hourly GitHub
Actions bot does not poll, so `approval` works only with the VM or with Render (there `bot_once.py` proposes nothing,
closes the expired ones and writes it in the logs); a wait prepared on the VM does not exist on Render (tap →
«expired»); the day loss budget is applied when the order is prepared and is not recomputed at «Proceed»;
«Proceed» prices come from the fetcher with a cache of up to `min(LOOP_INTERVAL_SECONDS, 300)` seconds; when the
server shuts down, the `getUpdates` read in progress can last up to 35 seconds before it ends.

### Local execution

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                   # then edit the values
uvicorn main:app --reload --port 10000                 # http://localhost:10000
pytest -q                                              # tests (mock data, offline)
```

### Data: provenance and order blocking

If Yahoo does not answer the fetcher uses the mock series, but declares it: `/api/status`
(`data` field) and `/api/data-health` report requested source, source used,
last candle and age. With fallback mock data or data that is too old the bot computes
the signal but **sends no orders** (`orders_blocked` in the signal), not even sales:
with old data an open position stays open until the data are valid again, because
an exit decided on wrong prices is no safer than an entry. A rejected order
(insufficient cash) is not repeated at every cycle: it retries only if price or costs drop, or side, quantity or cash change.

**Closed candles only.** At every cycle the bot discards the last candle if it is still
forming, for any interval (before only for the intraday ones, and always the last even if
already closed). The last candle counts as closed only if start + duration + a one-minute margin (at
most a fifth of the duration) has passed both by the bot's clock and by the time at which the data
were downloaded (`fetched_at`): data taken from the cache, downloaded just before the
close, do not close the candle; without the download time the last candle stays open (at
most one candle of delay). If there is already a newer candle, the one before is closed. A
`5d` candle is worth 7 calendar days (5 trading days): prudent rule, so as not to use it before it
ends. The forming candle is never used: if the closed candles are fewer than
`TradingEngine.bars_needed` — the bars with which the backtest evaluates the first bar, the strategy's `warmup_bars() + 1`
(for the moving-average crossover `long_window`; before it was `long_window + 1`, and with a
signal already at 1 the bot bought one bar after the backtest), or more if `generate_signals` rejects
them (measured the first time it happens, or declared by the strategy with `InsufficientDataError`;
for RSI/MACD `warmup_bars() + 1` are enough) — the bot does not compute the signal and does not
send orders (`orders_blocked`: «insufficient data: N closed candles, M needed», which also counts
in `blocked_cycles`).
`/api/data-health` says it with the same rule, on the same data it has just downloaded
(`closed_bars`, `bars_needed`, reason in `orders_blocked`, `ok: false`) and answers **503**: the
`curl -f` check after the deploy fails in this case too, and that is intended (the bot would not
operate). A
closed candle already evaluated is not recomputed: the signal is reused (`signal_reused`; without a VM the
`signal_key` key passes from one run to the next in `status.json`). The key contains
the last closed candle and its close, a fingerprint of the last `long_window + 1` closes (a
Yahoo correction even on the earlier candles forces a recomputation), strategy, parameters, a fingerprint
of the strategy module's code (a deploy that changes it forces a recomputation) and the version of the
engine's rules (`SIGNAL_KEY_VERSION`). Account price, risk check and comparison with the
position are redone at every cycle, so a suspended order goes out as soon as the data become valid again, even
in the same candle. What changes:

- **BTC 1h** (bot without a VM, one cycle per hour at minute 17): same decisions as before when Yahoo
  gives the candle in progress. If Yahoo is late and the last candle is already closed, it is now used
  (before the previous one was evaluated): the signal arrives an hour earlier. On the VM, with a cycle every
  minute, the signal computation is done once per candle instead of 60 times.
- **Daily stocks** (for example `SPY`, `1d`): before, the signal used today's candle with a
  non-final close during the session. Now the last closed session is used. For daily,
  weekly and monthly candles `yfinance` returns the exchange's local date at 00:00
  without a time zone, which the bot reads as 00:00 UTC: today's session counts as closed from the following
  UTC midnight (plus the minute of margin), that is 3-4 hours after the New York close at 16:00 (19:00
  in winter, 20:00 in summer). Orders go out at the first cycle after that time. For weekly and
  monthly the same rule holds (a month counts 31 days: a February closes for the bot three days later).
- **Intraday stocks** (`1h` with the New York time zone): the last candle of the session (15:30) lasts
  only half an hour, but the bot treats it as an hour: it uses it from 16:31 New York time.
- Limit: with a source that gives delayed data (for example by 15 minutes) the download time is not
  enough to know whether the last candle is final; if the source then corrects the close, the key
  changes and the signal is recomputed, but an order already sent stays.

```bash
python -m utils.data_health                 # 0 = Yahoo healthy, 1 = source blocked or old
curl -f https://<service>/api/data-health   # 503 when the bot would not send orders
```

**One single rule per cycle and check.** Cycle and `/api/data-health` count the closed
candles with the same function, `TradingEngine.data_readiness(data, info)` → (closed candles, reason
or `null`). If the strategy rejects even all the downloaded data because they are too few
(`InsufficientDataError`, subclass of `ValueError` in `strategy/quant_model.py`), the cycle
shows it as «insufficient data: M closed candles, N needed» (orders suspended, counted in
`blocked_cycles`), not as a cycle error; any other `ValueError` of the strategy stays an error.
`/api/data-health` does not call the strategy: before the first cycle the minimum is `warmup_bars() + 1`. In
`/api/status`, `params.short_window` and `params.long_window` are `null` for a strategy without
moving averages (RSI/MACD) and `strategy_params` reports all the parameters of the strategy in use.

**Bot protections, off by default.** Three variables, `0` or empty = off; a
non-numeric value, negative, ≥ 100 (the percentages) or non-integer or over 10,000 (the candles) blocks
startup:

- `RISK_MAX_DRAWDOWN_PCT`: the bot follows the equity peak, that is cash + position × **close
  of the last closed candle** (exact broker values; like `close[t]` in the event-driven backtest: a
  crash of the forming candle alone does not count). When the equity falls by this percentage or
  more below the peak, **no new BUYs** for `RISK_COOLDOWN_BARS` candles (mandatory ≥ 1 with the
  drawdown on). The pause applies to the candle of the event and to the `RISK_COOLDOWN_BARS` closed
  candles after it. It is counted on the candles **seen** by the bot, not on the cycles (on the VM, one cycle per minute,
  a 1h candle counts once) and not on elapsed time either: if GitHub skips runs, the
  pause lasts longer, never less. This is intended: exchange candles are not at regular intervals
  (weekends, holidays), and counting by time would drift from the backtest, which counts by index.
  During the pause the peak is not updated; when the pause ends it restarts from the equity of that moment.
- `RISK_COOLDOWN_BARS`: even alone, a **closing at a loss** (position from > 0 to 0 with the equity
  below that before the purchase, commissions included) starts the same pause. If during
  a pause for loss the drawdown also triggers, the pause becomes a drawdown one (peak frozen, then
  restarts at the end of the pause): every pause ends, at the latest after 2 × `RISK_COOLDOWN_BARS` + 1 candles, and
  with a flat account and frozen equity after `RISK_COOLDOWN_BARS` + 1.
- `RISK_STOP_LOSS_PCT`: **bot stop**. With an open position, if the cycle's price is ≤ the entry price
  (the executed one of the BUY, slippage included) × (1 − stop/100), the bot sells everything: it is a normal
  SELL, **at the cycle and at the market price** of that cycle (the cycle's price, not the closed
  close), with commission and slippage. The order carries the reason `risk_stop_loss` (`reason` in
  `broker.json`, in the archive's `orders` table and in the `order_reason` column of `equity.csv`):
  the history distinguishes the protections' stop from a signal SELL and from `stop_loss`, the
  strategy's stop (in the backtest and, with `STOP_LOSS_PCT`, in the bot). Then it does not re-enter until the signal returns to 0 (a new crossover, not the
  same signal as before).

The pause and the stop never stop sales and **do not suspend orders**: `orders_blocked` stays
`null` and `blocked_cycles` does not rise (no email for an intended pause). The reason is in
the signal's `risk_note` (present only with the protections on) and in the logs (warning when the note changes,
information when it repeats at every cycle); the state in
`/api/status` → `risk` (`null` if off): `max_drawdown_pct`, `cooldown_bars`, `stop_loss_pct`,
`peak_equity`, `drawdown_pct`, `paused`, `pause_reason` (`"drawdown"`, `"loss"` or `null`),
`pause_bars_left`, `stopped_out`, `last_note`. With fallback or old data the orders are already suspended
by `DataGuard` and the protections do not look at those prices (they do not update the peak and do not count the
candle). Two different rules for the stop, declared: the **bot's** triggers at the cycle, on the cycle's
market price (it may exit below the level if the price has already fallen further); the
**event-driven backtest's** triggers inside the candle, at the level. On the VM the protections' state lives in
memory (it resets at every restart, like the account), except with `STATE_DB_PATH` (archive, see
«Environment variables»); without a VM it passes from one run to the next in `status.json` (see section 2a).

**Daily limits and loss budget, off by default.** Two variables,
`RISK_DAILY_LOSS_PCT` and `RISK_DAILY_PROFIT_PCT` (percentages between 0 and 100 excluded, empty or `0` = off;
text, `nan` or out-of-range values stop the startup):

- **Result of the day** = current equity (unrealized too) / equity at the **close of the first closed
  candle of the day** − 1. The day is the **UTC date** for crypto (midnight UTC), for forex and for symbols
  without a calendar (for example `.MI` and the `=F` futures: no 17:00 New York rule), and the **session date** of the exchange for NYSE/Nasdaq, Tokyo and Hong Kong (`utils/market_calendar.py`,
  `session_day`). With **daily** candles every candle is a new day and the result is always 0:
  the limits never fire, they really apply only with intraday candles (the hourly GitHub Actions bot,
  if it skips runs, sees the first candle of the day later: the day starts from there).
- **Limit reached** (loss ≥ `RISK_DAILY_LOSS_PCT` or gain ≥ `RISK_DAILY_PROFIT_PCT`): with an open
  position the bot sells everything **at the cycle's price**, as for `RISK_STOP_LOSS_PCT`, with reason
  `risk_daily_loss` or `risk_daily_profit` on the order; **no new BUY until the first candle of the
  next day**, when the reference restarts. If in the same cycle the bot stop (`RISK_STOP_LOSS_PCT`) also fires,
  the stop wins (`risk_stop_loss`). The signal does not change: the re-entry the next day
  does not wait for a new crossover.
- **Loss budget (only with `RISK_DAILY_LOSS_PCT` on)**: before every BUY,
  `day_loss = max(0, 1 − equity / equity at start of day)` and
  `new_risk = quantity × (entry price − stop level) / equity at start of day`. The stop level
  is the **nearest** among `STOP_LOSS_PCT`, `RISK_STOP_LOSS_PCT` and the ATR stop of the `volatility`
  sizing (`SIZER_ATR_MULT` × ATR). If `day_loss + new_risk` exceeds the limit the quantity
  is reduced until it fits (rounded down to 6 decimals, then `fit_quantity`); if it stays 0 or under 1e-6 units the BUY
  is skipped with reason `risk_daily_budget`. The entry price is the executed one with slippage, without
  commissions. With the day's loss already equal to or beyond the limit and at least one stop on, the BUY
  stopped by the limit also carries the reason `risk_daily_budget`; **with no stop** the check is not made, the
  quantity does not change and `risk_note` says «day budget cannot be computed without a stop».
- With `execution="next_open"` the event-driven backtest decides at the end of the candle and buys on the next: the BUY
  uses the day state of the signal's candle.

State in `/api/status` → `risk` and in the «Protections» row of the dashboard; **only with a limit on**
there appear `daily_loss_pct`, `daily_profit_pct`, `day`, `day_start_equity`, `day_return_pct`, `daily_hit`
(`null`, `"loss"` or `"profit"`) and, with the loss limit, `daily_budget` (last outcome of the budget);
when off, the keys are those of before. The saved state (`status.json`, archive) stays `version` 1 with
optional keys. The backtest applies only with the event-driven engine: `/api/backtest` (and `POST /api/jobs` with
`kind=backtest`, and the serverless site) accepts `daily_loss_pct` and `daily_profit_pct` with the same
limits; with `engine=vectorized` it answers **422**, with `engine=auto` it switches to the event-driven backtest as for the
`volatility` sizing. In the backtest the stops available for the budget are the strategy's `stop_loss_pct` and
the ATR stop of `sizer=volatility`; the metrics have `exit_reasons` also with the reasons
`risk_daily_loss` and `risk_daily_profit`. Without the parameters everything stays as before.

### Second strategy and genetic optimization

On the same mock data (2 years: 504 sessions for SPY, 730 days 24/7 for BTC; 10,000; 5 bps):

| Data | Strategy | Ret. % | CAGR % | Sharpe | Max DD % | Trades | Buy & Hold % |
|---|---|---:|---:|---:|---:|---:|---:|
| SPY | SMA 20/50 | 1.06 | 0.59 | 0.11 | −14.48 | 9 | 13.96 |
| SPY | RSI/MACD fuzzy | 6.25 | 3.62 | 0.30 | −19.11 | 16 | 17.43 |
| BTC-USD | SMA 20/50 | 46.94 | 22.91 | 1.18 | −15.26 | 14 | 68.10 |
| BTC-USD | RSI/MACD fuzzy | 36.09 | 18.70 | 0.99 | −13.70 | 27 | 82.75 |

Execution at the open of the bar after the signal (`next_open`). With `execution="close"`, the
rule used up to rev. 48, the same rows gave return 0.69 / 5.03 / 48.42 / 38.54.

Each row is evaluated from the end of the warm-up of its own indicators (`warmup_bars`: 49
bars for SMA 20/50, 74 for RSI/MACD), and the Buy & Hold starts from the same bar, buys with
the same rule and pays the entry commission: for this reason it differs between the two strategies
(455 and 430 evaluated bars on SPY, 681 and 656 on BTC-USD). Before, the Buy & Hold started from
bar 0 (1.08% on SPY, 81.42% on BTC-USD), with 49 or 74 bars that the strategy could not use.
To compare different strategies over the same period: `backtest(data, start="2025-06-01")`.

These are synthetic data: the table shows that the two strategies work with the same
backtest, not that one earns more than the other on the real market. On mock SPY the SMA grid
(90 combinations) finds 30/71 with Sharpe 1.23; the genetic algorithm (seed 7, 110
evaluations) finds 25/56 with Sharpe 1.35, in sample. Grid, vectorized grid and genetic
evaluate all candidates from the same start: the end of the longest warm-up of the parameter
space (here bar 110 for the grid, which reaches long 111, and 119 for the genetic,
which reaches 120), or `start` if later. With the same start as the genetic
(`start=data.index[119]`) the grid gives 30/71 with Sharpe 1.24. Before this rule every pair
was evaluated from its own warm-up, that is over different periods (30/71 with 1.17 and 30/70 with 1.25).
A pair in the grid may therefore give a different result from its backtest alone.

### Strategy by name, lens and stops in the bot

**Strategy by name**. Strategies register themselves
(`BaseStrategy.__init_subclass__`, only those that declare `params_class`): today
`moving_average_crossover` (default), `rsi_macd_fuzzy` and `volatility_breakout`. `GET /api/strategies` (public, no
computation; on the serverless site `static_api.strategies()`, identical) gives for each a label, description,
allowed studies and its own fields with type, limits and default (a `type: "choice"` parameter carries its
`choices` and no `min`/`max`). The `strategy` parameter applies to
`/api/backtest`, `/api/backtest/costs`, the studies and `POST /api/jobs`, with the strategy's fields in the
query (parameter table above). Training/test and grid search pairs of moving averages: with another
strategy they are a 422 («The training/test study only applies to strategy=moving_average_crossover…», except training/test with `strategies=`),
also on the site; Monte Carlo, signal study and more symbols apply to all. The bot chooses the
strategy with `STRATEGY` and `STRATEGY_PARAMS`; at startup (also in `tools/bot_once.py`, that is in the logs
of the mode without a VM) an INFO line says which one runs: «Bot strategy: 'rsi_macd_fuzzy', parameters
rsi_window=7, …». In the page the «Strategy» menu comes from the catalog: with RSI/MACD 5 fields in view and
the other 10 in «More strategy parameters».

**Volatility breakout** (`volatility_breakout`, long-only, closed candles only). Entry: a volatility squeeze on
the bars up to t−1 and the close of t above the highest high of the `channel` bars t−channel … t−1. Exit: close
below the mean of `bb_window` closes. With `squeeze_mode=absolute` (default) the squeeze is a Bollinger width
(upper − lower)/middle·100 at most `squeeze_pct` on each of the last `squeeze_bars` bars (`bb_k`, `squeeze_bars`,
`squeeze_pct`); with `relative`, the largest standard deviation of the last `squeeze_recent` bars at least
`squeeze_drop_pct`% below the largest one of the `squeeze_ref` bars before them (`squeeze_recent`, `squeeze_ref`,
`squeeze_drop_pct`). `bb_window` and `channel` apply to both; the parameters of the other mode are checked but
have no effect. It needs `max(bb_window + squeeze_bars, channel) + 1` bars (absolute) or
`max(bb_window + squeeze_recent + squeeze_ref, channel) + 1` (relative).
**With the default thresholds it trades rarely or never on daily candles, while on intraday candles the absolute 5%
hardly filters anything**: on the daily mock series the absolute 5% gives no trade or very few (none on SPY over 5
years, one buy on BTC-USD over 5 years) and the relative 60% only a few; on 5-minute to hourly mock candles almost
every band is narrower than 5%, so the absolute mode trades as a plain channel breakout. Set the threshold for the
market and the candles and check the number of trades. A strategy without trades scores 0 and can win a
training/test comparison against losing candidates: `min_round_trips` prevents it. The state remembers the entry:
if the entry candle left the data loaded by the bot while the trade is open, the signal would restart from 0
(the same limit as RSI/MACD).

**Lens**. With take profit and stop loss (or trailing) a candle may touch
both levels: the prudent rule picks the stop. With `lens=5m` (or `1m`, `15m`, `30m`, `1h`, finer
than the candles) the API downloads those candles (the maximum Yahoo gives within the period:
`utils.data_fetcher.max_period`, for example 60 days at 5 minutes) and looks at which level comes first;
bars outside the lens or with inconsistent candles stay with the prudent rule and are counted
(`metrics.lens`: `ambiguous_bars`, `resolved`, `unresolved`). `assumptions.lens` says what was used
(candles, dates, source, SHA-256 fingerprint) or why not, always with a 200 response and the prudent rule: without take
profit and stop (no download), simulated candles («they are not market data»: with `DATA_SOURCE=mock` and
**always on the serverless site**, which downloads nothing and gives the same response), failed download, no
candle in the period, incomplete candles or with unreadable dates. With `dataset=` the lens is
downloaded again anyway (its fingerprint is in the assumptions).

**Strategy stops in the bot**. With `STOP_LOSS_PCT`, `TAKE_PROFIT_PCT` or
`TRAILING_PCT` the bot applies the strategy's stops with the backtest's rule (`EXIT_BOT_RULE` in
`core/pipeline.py`): only the candles **closed after that of the purchase** are checked (never the one
forming), with the same per-bar function as the backtests (gap at the open → exit at the open; stop and
target in the same candle → stop, counted in `prudent_bars`; trailing from the high of the
previous candles), and the sale is a SELL at the level, like a stop order already at the broker (executed by the
`PaperBroker` with slippage and commission, reason `stop_loss`, `take_profit` or `trailing_stop`). It is the
event-driven backtest with `execution="close"`: with one cycle per candle they coincide order by order (tests in
`tests/test_bot_exits.py` and `tests/test_strategy_lens_exits_integration.py`, also with RSI/MACD). After an exit
no re-entry until the signal returns to 0 on real data. With fallback data, old data or suspended archive
the check waits for the next good cycle (candles are not skipped); the relay that
blocks orders postpones the exit to the following cycle. The state travels in `last_signal.strategy_exit`
(SQLite archive on the VM, `status.json` without a VM: after a restart it resumes from there; if missing, it is
rebuilt and checked from the next closed candle, never backwards). `/api/status` has the
`strategy_exits` key (null with stops off, the only new key) with levels, position, last
exit and the rule; the page shows it in the lines «Strategy exits» and «Last strategy
exit».
Difference from `RISK_STOP_LOSS_PCT` (protections stop): that one is checked **at the cycle**,
on the cycle's price, and sells at the market price (reason `risk_stop_loss`); `STOP_LOSS_PCT` is checked
**inside the closed candles** and sells at the level. They can be on together (at startup an INFO says so):
the one that triggers first exits first, and after the strategy's stop the protections see the position already
closed (pause for closing at a loss included).

Known limits:
- the exit at the level is simulated after the fact: with the hourly cycle it can arrive up to an hour after the
  candle (more with old data or the relay), at the level or at the open, never at a better price;
- the purchase candle is not checked: a touch of the stop after the purchase but in the same candle,
  with a return above the level, does not cause an exit; if the price stays below one exits at the next candle's gap;
- with 5-minute candles and an hourly cycle the stops look at all the closed candles, the signal only
  the last: exact parity with the backtest holds with one cycle per candle;
- no lens in the bot (candles with stop and target go to the stop); Yahoo gives the lens at 1 minute for 7
  days and at 5 for 60: on long backtests the lens covers only the recent part;
- in production (`deploy/compose.yml`, `.github/workflows/pages.yml`) `STRATEGY`, `STRATEGY_PARAMS` and the
  strategy's stops are not passed: the bot stays on moving averages without stops until they are added.

### Parameter grid: loop versus vectorized version

`sma_grid_vectorized` computes all the SMA pairs in a single numpy matrix and gives the
same results as `grid_search` (one backtest per pair). `tools/bench_grid.py` checks it
and measures times (5 repetitions; each measurement lasts at least 0.5 s):

| Mock SPY 5 years, 1260 bars, 617 pairs | Time per grid (median) | Spread | Memory peak |
|---|---:|---:|---:|
| Loop (`grid_search`) | 3.12 s | 7.9% | 1.0 MB |
| Vectorized (`sma_grid_vectorized`) | 0.031 s | 13.2% | 82.2 MB |

Times depend on the machine and its load (these are from a shared cloud session,
where the spread between repetitions sometimes exceeds 10%): the ratio counts, not the absolute
value. The loop also builds the trade table at each backtest, which the vectorized
version does not compute. About 100× faster, at the price of more memory (pairs × bars matrices): with very
large grids on the VM it is better to split them into blocks. Profile with
[flameox](https://github.com/morluto/flameox) and py-spy: the loop spends its time
in the pandas overhead of each single backtest.

```bash
python tools/bench_grid.py                                   # exits with 1 if the results differ
pip install flameox py-spy
flameox capture --provider py-spy --operation rank_cpu_hotspots -- python tools/bench_grid.py --mode loop --repeat 1
```

### Comparison with Vibe-Trading and out-of-sample studies

[Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) (MIT) is a second, independent backtest engine.
It is installed in a separate environment (Python ≥ 3.11) and compared like this:

```bash
python3.11 -m venv ~/.venvs/vibe && ~/.venvs/vibe/bin/pip install vibe-trading-ai
python tools/compare_external.py --vibe-python ~/.venvs/vibe/bin/python    # 0 = differences within tolerance
```

QTS and Vibe-Trading both execute at the open of the bar after the signal; the comparison data
additionally have open(t) = close(t-1), so the price is the same even with
`execution="close"`. Vibe-Trading's forced close at the end of the backtest is charged
to QTS as well. **Comparison to be rerun**: the numbers that follow are from rev. 48, when QTS
executed at the signal's close and subtracted the commission instead of multiplying it; with the new
formula they have not been recomputed. On mock BTC-USD 2 years (SMA 20/50, 5 bps) the final equity
differed by 0.0010%, on mock SPY 5 years (SMA 10/30, 10 bps) by 0.0033%, with the same trades.

In the walk-forward the Buy & Hold of each window follows the backtest's rules: it buys on the
second bar of the window with the same execution, commission and slippage, and does not sell
(before it was close on close without costs).

In every walk-forward fold (and in the final period) all candidates are evaluated on the same
stretch of the training, from `training_evaluated_from` = max(start of the training, bar at which the
candidate with the longest warm-up is ready), as in `holdout_validation`: long averages no longer
pay for the flat warm-up bars. Something changes in every fold whose training starts
before the slowest candidate is ready and, with `training="expanding"` (training always from
bar 0), in all folds; a «rolling» fold that starts later stays as it was. `training_start` stays
the start of the training data; with fewer than 2 bars to evaluate it is an error. On the 5-year mocks
(short grid 5–50 × long 50–200, 400/150 bars, final of 150, 5 bps; longest warm-up
199 bars, SMA 200) the out-of-sample Sharpe goes:

| Symbol | `training="rolling"` (default) | `training="expanding"` |
|---|---|---|
| SPY | 1.04 → 0.90 | 0.84 → 0.90 |
| BTC-USD | 0.52 → 0.09 | 0.65 → 0.15 |
| RESEARCH | 0.17 → 0.57 | 0.15 → 0.57 |

In rolling only the folds with the training starting before bar 199 change (the first two), in
expanding all may change. The final period does not change in any of the six cases: in rolling its
training starts after the warm-up, in expanding it is evaluated from bar 199 but the choice stays
the same.

```python
from strategy.research import walk_forward
out = walk_forward(MovingAverageCrossover, data, [{"short_window": 10, "long_window": 50}, …],
                   train_bars=400, test_bars=150, holdout_bars=150)
out["folds"][0]["training_start"], out["folds"][0]["training_evaluated_from"], out["folds"][0]["chosen"]
```

**Minimum closed trades.** `walk_forward(..., min_round_trips=N)` (integer 0–500, keyword only,
0 = off): in every fold the combinations with fewer than N closed trades on the training set have `excluded: true`
and `excluded_reason` («excluded: 2 closed trades»), stay in the `training` list with their score and cannot be
chosen; the best of the others wins (on ties the first). If in a fold no combination reaches N, the whole
walk-forward stops with `NotEnoughTrades` («No combination has at least N closed trades in the training», a
`ValueError`; no test is computed). Every training row has `round_trips` in the metrics and `sample_warning`
(fewer than 30 closed trades, a fixed threshold whatever N is). The threshold counts only the training trades: the
test data never enter the choice. With N = 0 choices, scores and order are the previous ones; the only extra keys
are `round_trips` and `sample_warning`. `optimization.grid_search` and `genetic_search` have the same option (in the
grid the excluded ones go to the bottom of the list; in the genetic search they are worth −∞ in the selection). The
walk-forward has no endpoint and no page: the options apply in the library.

**Choosing the strategy too.** The candidates of `walk_forward` and `holdout_validation` can have the
key `"strategy"` (registered name: `moving_average_crossover`, `rsi_macd_fuzzy`, `volatility_breakout`); the first argument
`strategy_cls` can be `None` (then the strategy of the base parameters applies). A candidate with `"strategy"`
uses that strategy's default parameters plus the common fields of the base parameters (capital, costs, execution,
share, exits): the request's specific parameters do not apply to the candidates. The warm-up is the longest among
the strategies, the test takes no part in the choice and on ties the first of the list wins. Only if at least one
candidate has `"strategy"`: every walk-forward fold has `chosen_strategy` and the response `strategy_counts`
(folds won by each), `candidates_count` and `selection_note`; the holdout has `chosen_strategy`,
`strategy_counts` (the choice counts 1) and `selection_note` («More candidates make the training score more
optimistic: only the test counts»). A candidate with a common or unknown field next to `"strategy"`, or an unknown
field without it, is a `ValueError`. Without the key the output is the previous one.

**Empirical Bayes winner's correction.** Choosing the best among many candidates inflates the result:
the winner is often just the luckiest. `select="eb"` (keyword only, in `optimization.grid_search`,
`optimization.genetic_search`, `research.walk_forward` and `research.holdout_validation`; default `"score"` = the
usual choice) chooses the corrected average return per trade instead. `research.eb_shrink(estimates,
std_errors)` (numpy only) computes `m` = mean weighted by 1/s², `τ²` = max(0, var(x) − mean(s²)) with the
variance at ddof=0 and `x̂ᵢ = m + τ²/(τ² + sᵢ²) · (xᵢ − m)`; with τ² = 0 all are worth m. The estimates are, for
every candidate, the mean of the net returns of the closed **training** trades (percentage points, net of fees) and
the standard error s/√n with the per-trade deviation at ddof=1. Candidates with fewer than 2 closed trades or
deviation 0 (`eb: null`, not eligible), those excluded by `min_round_trips` and those without a valid score stay
out of the group. With no candidate in the group the error names the cause (N = max(threshold, 2)):
`NotEnoughTrades` if the closed trades are too few («No combination has at least N closed trades in the
training»), `NoTradeSpread` if the trades are enough but the standard errors are about 0 («select=eb cannot correct
any combination: … standard error about 0»). With `eb` the choice follows the average return per trade, **not**
the Sharpe or Jesse's score (which stay in the rows); `usable`, `degraded` and the rest are computed as always on
the chosen candidate. Every row has `eb` (`raw_pct`, `std_error_pct`, `shrunk_pct`, `reduction_pct` = raw −
corrected, `n`); `walk_forward` has the `eb` block in every fold and `select` in the response,
`holdout_validation` has them in the response with `chosen_reason` = `"eb_best"` or `"eb_tie_first_by_order"`. The
`eb` block reports `m_pct`, `tau2`, `pool`, raw, corrected and reduction of the chosen one and
`test_avg_trade_pct`, the average return per trade in the test (never used for the choice). In the genetic search
the correction needs all the candidates and cannot be the fitness: the search stays the usual one (same score) and
`select="eb"` chooses, among all the valid evaluated combinations, the one with the highest corrected value.
**Caution:** nearby candidates (SMA 20/50 and 20/60) are correlated, so the correction is an indication, it is not
exact (`EB_NOTE`). The page says «τ²=0: all the candidates in the group coincide after the correction, so the first
in order was chosen.» only when τ² is really 0 (not on every `eb_tie_first_by_order`), and with a negative
reduction (raw below the average, the correction raises it) it says so instead of «reduction». A standard error of
float noise only (below 1e-9·max(1, |mean|)) counts as 0: the candidate stays out of the group.

Three other studies in `strategy/research.py`, also as endpoints (below):

- `holdout_validation`: a single training/test cut (normally 70/30), choice of
  parameters on the training only and verification on the test with frozen parameters. The default
  objective is the optimization score of [Jesse](https://github.com/jesse-ai/jesse) (MIT),
  rewritten from scratch (`jesse_score`): `min(log10(trades) / log10(optimal_trades), 1)` × normalized
  ratio, 0.0001 with 5 trades or fewer or with ratio ≤ 0 (Jesse discards only the negative: here
  also 0, because the Sharpe arrives rounded). All candidates are evaluated on the training
  from the bar at which the one with the longest warm-up is ready (`training_evaluated_from`),
  so long averages do not pay for flat bars. Each candidate has `usable`: with "jesse" score
  above the minimum, with "sharpe" training Sharpe > 0, with "total_return" return > 0 with at least
  one closed trade. If none is, the result's `usable` is false: the choice is there but must not be used
  (on a tie the first by order wins, `chosen_reason = "first_by_order"`). `degraded` is true, with the
  reason in `degrade_reason`, in four cases: training Sharpe ≤ 0 (`training_not_positive`: the
  choice was already weak), test Sharpe not available (`test_not_available`), test ≤ 0 with
  positive training (`sign_change`), test below `degrade_threshold` (0.5) × training
  (`below_threshold`). **Rerunning it while changing the candidates after seeing the test is equivalent to
  choosing on the test**: for an honest check use `walk_forward` with the final period set aside
  (`holdout_bars`), evaluated only once.
  With `method="genetic"` the candidates are not listed: the genetic search of
  `optimization.genetic_search` chooses on the training only in the min–max space of `short_windows` and
  `long_windows` (restricted to the pairs that can have short < long), with 16 individuals × 10
  generations and a fixed seed (`seed`), so at most 176 evaluations; on a tie in score the
  first combination evaluated wins. The response has the `genetic` block (seed, population, generations,
  elite, tournament, mutation, `space`, `history` with the best score per generation,
  `evaluations`, `valid`, `shown`), `candidates` with the first 20 rows (the choice on top) and
  `candidates_count` = `valid`; with the grid `method` is `"grid"` and `genetic` is `null`.
  With `min_round_trips=N` (0–500, 0 = off) the rows with fewer than N closed trades on the training set
  are `excluded` (with `excluded_reason`), stay in `candidates`, cannot be chosen and do not count for
  `usable_candidates` or `chosen_reason`; the response reports `min_round_trips` only if it is > 0, and if no row
  reaches it that is an error (`ValueError` «No combination has at least N closed trades in the training», 422 in
  the API). Every row has `sample_warning` (fewer than 30 closed trades on the training set).
  With `strategies=moving_average_crossover,rsi_macd_fuzzy` (1 to 4 registered names, without
  repetitions, only with `method=grid`: with the genetic search 422; an unknown name is a 422 «strategies must be
  one of […]») the candidates are, in the order of the names, the usual moving-average pairs and for every other
  strategy one combination with the default parameters (at most 40 in total); in this case the request is no longer
  limited to the moving averages: `strategy` and its parameters only give the common fields. See above for
  `chosen_strategy` and `strategy_counts`.
- `monte_carlo`: shuffles (`shuffle`) or resamples (`bootstrap`) the closed trades of the
  `round_trips` table and gives the 5/25/50/75/95 percentiles of final return and drawdown. With
  `shuffle` the final return does not change (only the drawdown does). The drawdown is on the equity at the
  end of the trade: it underestimates the per-bar one, so it must be compared with `actual`, not with
  `max_drawdown_pct`. With `position_size_pct` < 100 it passes `exposure=position_size_pct / 100`.
  At most 10,000 scenarios and n · trades ≤ 20 million; seed in [0, 2³²). With `bands=True` it also gives
  the bands for the fan chart: `{"step": [0…K], "p5", "p25", "p50", "p75", "p95", "actual"}`
  in % of the capital, with step j = equity after the j-th closed trade (0 = initial capital) and
  `actual` the real path; at most 200 steps (first and last included), only if
  n · (K + 1) ≤ 2,000,000, otherwise `bands` is `null` and `bands_note` says why. The bands do not
  change the other numbers (same seed, same percentiles). On the time axis: with
  `execution="next_open"` step j falls on the `exit_time` of the j-th closed trade (there
  `actual[j]` is the backtest's equity); with `execution="close"` the backtest's equity pays the exit
  on the bar **after** `exit_time`, so step j must be placed on that bar.
- `signal_study`: return at 1, 5 and 20 bars after each entry (signal from 0 to 1
  between two bars after the warm-up: a signal already at 1 on the first valid bar does not count),
  from the signal's close or the next open, compared with the same measure over all bars
  (baseline). It measures the quality of the signal, not an obtainable return: no costs or exits.
  Closes that are not finite or ≤ 0 after the warm-up give an error, as in the backtest.

```python
from strategy.research import holdout_validation, monte_carlo, signal_study
holdout_validation(MovingAverageCrossover, data, candidates, train_frac=0.7, optimal_trades=30)
res = MovingAverageCrossover(params).backtest(data)
monte_carlo(res.round_trips, n=1000, seed=12345, method="shuffle", exposure=params.position_size_pct / 100,
            bands=True)
signal_study(MovingAverageCrossover(params), data, horizons=(1, 5, 20), entry="next_open")
```

The same studies are endpoints, with the backtest's parameters (`symbol`, `period`, `interval`,
windows, costs, `execution`, `position_size_pct`, stops…; the bot's defaults) plus the study's
options, and only with the vectorized engine:

| Endpoint | Options (default) | Limits |
|---|---|---|
| `GET /api/backtest/holdout` | `train_frac` (0.7), `objective` (`jesse`, `sharpe`, `total_return`), `degrade_threshold` (0.5), `short_windows` (5,10,20,30,50), `long_windows` (50,100,150,200), `method` (`grid` or `genetic`), `seed` (12345, only with `genetic`), `min_round_trips` (0, off: minimum closed trades on the training set to be eligible), `strategies` (comma-separated names, 1 to 4, only with `grid`), `select` (`score` or `eb`, `score`: with `eb` the average return per trade corrected with Empirical Bayes wins, on the training set only) | `min_round_trips` 0–500; `strategies` at most 4 registered names and 40 candidates in total; `train_frac` 0.5–0.9; with `grid` candidates = pairs with short < long, from 1 to 40; with `genetic` the lists give the ranges (minimum short < maximum long is required), at most 176 evaluations, `seed` 0–4294967295 |
| `GET /api/backtest/monte-carlo` | `n` (1000), `seed` (12345), `method` (`shuffle` or `bootstrap`), `bands` (true) | `n` 1–2000; bands if n · (trades + 1) ≤ 2,000,000; `exposure` = `position_size_pct` / 100 |
| `GET /api/backtest/signal-study` | `horizons` (1,5,20), `entry` (= `execution`) | at most 5 horizons, each ≤ 250 |
| `GET /api/backtest/grid` | `short_windows` (5,10,20,30,50), `long_windows` (50,100,150,200), `metric` (`sharpe`, `total_return`, `cagr`, `max_drawdown`) | cells = pairs with short < long, from 1 to 400; at most 40 with stops or a share other than 100 |
| `GET /api/backtest/multi` | `symbols` (required, e.g. `SPY,QQQ,BTC-USD`) | from 1 to 6 symbols, without repetitions; each from 1 to 20 characters among letters, digits and `^ = . -` (like the snapshot names) |

```bash
curl "http://localhost:10000/api/backtest/holdout?symbol=SPY&period=5y&objective=sharpe&short_windows=5,20&long_windows=50,100"
curl "http://localhost:10000/api/backtest/holdout?symbol=SPY&period=5y&method=genetic&seed=7&short_windows=5,50&long_windows=60,200"
curl "http://localhost:10000/api/backtest/monte-carlo?symbol=SPY&period=5y&n=500&method=bootstrap"
curl "http://localhost:10000/api/backtest/signal-study?symbol=SPY&period=5y&horizons=1,5,20"
curl "http://localhost:10000/api/backtest/grid?symbol=SPY&period=5y&short_windows=5,10,20&long_windows=50,100&metric=sharpe"
curl "http://localhost:10000/api/backtest/multi?symbols=SPY,QQQ,BTC-USD&period=5y&short_window=20&long_window=50"
```

The response is the result of the `research.py` function (JSON types only: non-finite values as
`null`) plus `symbol`, `interval`, `period` and `data_source`; the holdout also has `candidates_count` (with
`method=genetic` the valid combinations evaluated) and the note «rerunning it after seeing the
test amounts to choosing on the test». The signal study also has `confusion` (2×2 table per horizon, with
the threshold taken from `fee_bps`). In the signal study the
`events` list has at most the last 500 events (`events_total` counts them all, `events_truncated`
says whether it is cut; the per-horizon statistics always use all of them): so the response stays under
65 KB even with 5 horizons. An invalid option gives 422 with the same message as the serverless
site (value received repeated for at most 40 characters; beyond 300 characters the value is
rejected before converting it). A parameter repeated with different values
(`horizons=1&horizons=7`) and an unknown one that resembles a known parameter also give 422, with the suggestion
(`horizon` → «maybe 'horizons'?»); the other unknown parameters are ignored, as in
`/api/backtest`, and so are the options of the other studies. They are public endpoints and heavy for the 1 GB VM:
besides the limits **one study at a time** runs; while one is in progress the others receive **503
«Study busy»** with `Retry-After: 5` (the normal backtest does not wait). On the GitHub Pages site
the same studies run in the browser with `web/studies.py` (`holdout`, `monte_carlo`, `signal_study`,
same arguments as `static_api.backtest`): the same JSON byte for byte as the API on mock data
(`tests/test_studies_api.py`), also checked in Pyodide 314.0.8 (numpy 2.4.6, pandas 3.0.2).

**In-sample grid.** `/api/backtest/grid` computes with
`sma_grid_vectorized` (in blocks of at most 1,000,000 pairs × bars elements, for the 1 GB
VM) all the pairs short < long and returns one cell per pair (return, CAGR, Sharpe,
drawdown, trades, `round_trips`, `sample_warning` (fewer than 30 closed trades: «small sample» badge) and `value` = the chosen metric), the best (`best`), the Buy & Hold of the same
period and capital and the note «in-sample choice: verify it in "Training and test"»: the best cell
is chosen by looking at all the data, so it must be verified with the holdout or the walk-forward. All cells
start from the same start (`start`, end of the warm-up of the largest long window): a
cell coincides with `/api/backtest` of the same windows when its long is the largest of the
grid, otherwise with the backtest from the same `start`. Over 400 cells: 422. With an invested share
other than 100% or with stop, take profit or trailing every cell is a backtest of its own: at most 40 cells
and 800,000 cells × bars, otherwise 422. A long window that would leave fewer than 30 evaluated bars
does not enter the computation (its cells are `null`). With `metric=max_drawdown` a cell without trades
(drawdown 0) always wins: also look at `num_trades`. Same rules as the
studies (one computation at a time, 503 with `Retry-After`, public read) and same function on the static
site (`web.studies.grid`).

**More symbols.** `/api/backtest/multi?symbols=SPY,QQQ` runs the same
vectorized backtest (same parameters, `symbol` does not count) on each symbol: one row per symbol
with the metrics of `/api/backtest` for that symbol, its Buy & Hold (`buy_and_hold`, same
period, capital and entry commission) and `excess_return_pct`, plus the `average` row (simple mean
of the successful rows: each symbol has its own period and data, it is not a portfolio).
A row on a simulated series (`data_source` = `mock`, requested or fallback when Yahoo does not answer, or
on the static site a symbol without a snapshot) has `data_warning: true` and stays out of the mean if
at least one other symbol has real data (`mock_count` counts them, `average.mock_excluded` says how many
were left out); if all are simulated, the mean uses them all.
A symbol that fails (insufficient data, unreadable snapshot, unexpected error of the computation or
of the source) has `error` and the other keys `null`, and does not stop the others: for insufficient data the
message, for an unexpected error only the type and a generic text (the detail with the traceback is in
the server log). When Yahoo does not answer and the source falls back to the simulated series, instead, the
row has no `error`: it has `data_warning: true`, as above. On the static site
`web.studies.multi(params, {symbol: csv})` uses each symbol's daily snapshot (`data/<SYMBOL>.csv`, normally SPY, QQQ, AAPL, MSFT, BTC-USD
and ETH-USD, `SNAPSHOT_SYMBOLS`) and the mock series for the others or with non-daily candles;
`web.studies.multi_symbols(params)` says which snapshots to load. On the server the symbols' data are
downloaded inside the studies queue: until they all arrive (up to 6 requests to Yahoo) the other
studies receive 503.

#### Background computations

The heaviest studies (and the backtest too) can be launched in the background, with status and
cancellation (`web/jobs.py`). `kind` and parameters are in the query, the same
as the corresponding GET: same validation, same error texts and a result identical to the GET's
JSON.

```bash
curl -X POST 'localhost:10000/api/jobs?kind=holdout&symbol=SPY&period=2y'   # 202 {"id", "status_url", …}
curl localhost:10000/api/jobs/<id>            # queued → running → done (or failed / cancelled), "result"
curl -X POST localhost:10000/api/jobs/<id>/cancel
curl localhost:10000/api/jobs/stats           # on?, runner, running, queued (no id)
```

`kind` = `backtest`, `costs`, `holdout`, `monte-carlo`, `signal-study`, `grid`, `multi`. The computation
runs in a child process (`python -m web.job_worker`, with `nice 10` and a single BLAS thread), one at a
time, on the same «slot» as the GET studies: while a job is running or waiting for the slot, the GETs
of the studies answer 503 as before. During the computation cancellation stops the child (SIGTERM, then
SIGKILL after 2 s) and the bot, in the same process as the API, keeps running. The data download
instead cannot be interrupted: a cancellation requested at that moment answers immediately with
`status: "running"` and the job becomes `cancelled` as soon as the download ends, without computing; the client
must therefore keep polling `/api/jobs/<id>` until the status is final. Limits: the same as the GETs
for the parameters, at most 3 jobs waiting (503 beyond), a 120 s deadline (504; counted
from the start of the download but it stops only the computation: a slow download finishes anyway, then 504), a job that
nobody polls for 120 s is canceled (410). A result stays available for up to 10 minutes, but only
as long as it is among the last 5 finished jobs (`KEEP_FINISHED`): with many jobs an older one disappears
earlier (404), so it is best to read it as soon as it is `done`. Everything is lost at every restart. The id (22 characters) is the job's key: there is no
list of jobs and in the logs, which are public, only its 6-character prefix appears. With the
`thread` runner (development) cancellation during the computation discards the result but does not stop the CPU.
A grid that is too slow (share other than 100 or stops, over 40 cells) is discovered only with the data loaded: the GET
answers 422 at once, the job instead is accepted (202) and ends `failed` with the same 422 and the same text.
The uvicorn access log (the container's stdout, not `/api/logs`) reports whole paths, so also the complete ids
in `/api/jobs/<id>`: whoever reads those logs can read or cancel the jobs as long as they exist.

### Reference apps analyzed with REA

`tools/analyze_apps.sh` uses [REA](https://github.com/morluto/REA) (MIT) on your computer, with the
phone connected via adb: it copies the APKs of TradingView, BTS, TradeTracer and Replay Trader out of
the repo, reads their manifest, libraries and strings, and `tools/app_report.py` writes one sheet per
app in `docs/analyzed-apps/` (charts, indicators, notifications, backtest
and replay). The sheets contain only declarations and counts, no copied code.

### Browser test of the dashboard

`tools/smoke_dashboard.sh` uses [agent-browser](https://github.com/vercel-labs/agent-browser)
(Apache-2.0): it starts the app with mock data, opens the dashboard at 1280×800 and 390×844, checks
metrics, chart and absence of errors in the page, a backtest with invested share 50% and stops
(exit reasons, note «In the bot they apply only if set…», BUY and SELL on the same bar, «Advanced options»
open at 390 px without sideways scrolling), «Use the bot configuration» with the server at
`POSITION_SIZE_PCT=50`, `STOP_LOSS_PCT=5` and `TAKE_PROFIT_PCT=10` (the bot's stops enter the form), tests Start/Stop without a key (401) and with a key, saves the screenshots.
It also checks the price chart (one candle per bar, increasing times, a mark per
order, drawdown, TradingView logo, click on a trade row that takes the chart to that stretch),
a backtest with the event-driven engine equal to `/api/backtest?…&engine=events&trade_quantity=3` (on the serverless site
equal to the local Python) and Subresource Integrity: the two CDN scripts have `integrity`,
`crossorigin` and `defer`, and an altered copy of Lightweight Charts or Chart.js is rejected by the
browser (for Chart.js the page says the equity chart is not there). Without a network
to the CDN: `CHARTJS_FILE=…/chart.umd.js` and `LWC_FILE=…/lightweight-charts.standalone.production.js`
(from `npm pack chart.js@4.4.1` and `npm pack lightweight-charts@5.3.0`), which the page loads with the
same `integrity` as its tags (the browser verifies the hash), or `ALLOW_NO_CHARTJS=1` and
`ALLOW_NO_LWC=1` to skip those checks.
Both also test the backtest history: at 1280 and 390 px two backtests with different SMAs, two
tests ticked, comparison and chart present, history still there after reopening and page that does not scroll sideways.
Per window it also checks the repeatable data (shared block `check_same_data`): «Redo with the same data» and
«Redo» from the history send `dataset=<fingerprint>` and give the same metrics, an invented fingerprint gives the 404 text
(with the server equal to that of `/api/backtest`) and «Redo with today's data», and SPY's candle quality uses the
NYSE/Nasdaq calendar. With the server the studies go through background computations: the script counts the `POST /api/jobs` and
the outcome of each job (before it counted the 503s), cancels with a real click a long study (grid with share 50% on BTC-USD
5m, or genetic holdout if the grid ends first) at 390 and 1280 px, checking that the page does not scroll sideways, that
«Cancel» is visible, that `/api/status` answers in under 2 s and that «Run a cycle» works during the computation, and that after
cancellation `/api/jobs/stats` has no computations in progress within 5 s. With `PAGES=1` it checks that the `POST /api/jobs`
from another origin goes through without preflight and that the preflight with `X-API-Key` is authorized. `tools/smoke_static.sh`
additionally checks that the site never requests `/api/jobs` and that `py/manifest.json` contains `utils/market_calendar.py`.
Against a published dashboard (`BASE_URL`) the repeatable-data checks require a server with `dataset=`.
It also checks (`check_rating_and_sizing`) the three technical-consensus badges equal to `/api/rating`, the page that does not scroll sideways at
390 px, the 7 classic-pivot lines with the prices of `/api/rating?symbol=SPY&timeframes=1d` and a backtest with fixed
risk per trade equal to `/api/backtest?…&sizer=volatility`; on the serverless site (`check_rating_and_sizing_static`) 15m and 1h
«only with the server», the daily one computed in Pyodide and the pivots equal to the local Python.
It also checks (`check_strategies`) the «Strategy» menu equal to `/api/strategies` (with `PAGES=1` also the CORS of that GET),
an RSI/MACD backtest equal to `/api/backtest?strategy=rsi_macd_fuzzy…`, training/test and grid blocked with RSI and the
Monte Carlo that answers, the 5m lens (on the mock server the «Lens» line with the API's reason), the «Strategy
exits» line equal to `/api/status`, the history with an RSI test and an SMA one compared; without a server
(`check_strategies_static`) the catalog from Pyodide equal to `static_api.strategies()`, the RSI backtest in pandas 3 equal
to the local Python, the lens with the local Python's reason and a `status.json` with only the exits state in
`last_signal` (no error, «Last signal» empty).
`tools/smoke_static.sh` does the same on the serverless site, with the bot at `POSITION_SIZE_PCT=50`. With `PAGES=1` it serves the page as `pages.yml`
publishes it (with `config.js`) from another origin and also checks CORS: dashboard's origin
authorized, `X-API-Key` preflight, foreign origin rejected. With
`BASE_URL=https://lorenzomp7.github.io/QuantTradingSystem/ API_KEY=…` it tests the published
dashboard against the API indicated by its `config.js` (or by `API_URL`) without changing the
bot's state: Start is tested only if it is already on, Stop never; `ALLOW_CONTROL=1` gives
consent to start and stop it. In CI it runs as the optional job `smoke-dashboard`,
in both modes. (The static-site check `tools/smoke_static.sh` is not part of it any more: it runs as the
blocking CI job `smoke-static`.)

The API key entered in the dashboard stays only in the tab (`sessionStorage`):
the origin `lorenzomp7.github.io` is shared by all the GitHub Pages pages of the account,
which with `localStorage` could read it. For the same reason CORS authorizes the whole
origin, not just the project: a dedicated domain for Pages would make it separate.

```bash
npm i -g agent-browser && agent-browser install --with-deps
bash tools/smoke_dashboard.sh          # 0 = all ok, 1 = first check failed
```

---

## Phase 3 — Deployment instructions

### 1. GitHub

Create an **empty** repository on GitHub (without README/.gitignore) called
`QuantTradingSystem`, then from the project folder:

```bash
cd QuantTradingSystem
git init
git add .
git commit -m "Initial commit: QuantTradingSystem"
git branch -M main
git remote add origin https://github.com/<YOUR-USER>/QuantTradingSystem.git
git push -u origin main
```

Before pushing, check that `.env` does **not** appear in `git status`
(it is excluded by `.gitignore`).

### 2a. Free serverless deployment: GitHub Pages + GitHub Actions

It is the active mode as long as the repo has no `USE_VM` (= `true`) or `API_HOST` variables.
Cost: €0 (public repo: free Actions and Pages minutes).

CI and supply chain for this mode:

- `pages.yml` installs `requirements-lock.txt` with `pip install --require-hashes` (hash-pinned, PyPI only,
  Python 3.12 / Linux). Regenerate it after changing `requirements.txt`:
  `pip-compile --generate-hashes --strip-extras --output-file=requirements-lock.txt requirements-lock.in`.
  The CI job `lock` repeats that install, and `.github/dependabot.yml` proposes one monthly update PR.
- The Pyodide version is set only by `PYODIDE_URL` in `tools/build_static_site.py`. The CI job
  `pytest-pandas-pyodide` runs `tests/test_static_site.py` with the numpy/pandas versions of that Pyodide
  release (read from its `pyodide-lock.json`), because the server uses pandas 2 while Pyodide ships pandas 3.
- `.github/workflows/secrets.yml` runs `scripts/check_secrets.py` on every push and pull request: it fails if
  a tracked file looks like it holds a key or token (values are never printed; known placeholders are listed in
  `EXCEPTIONS`). It always scans from the repository root, decodes UTF-16 files, and checks GitHub (`ghp_`, `gho_`, `ghu_`, `ghs_`,
  `ghr_`, `github_pat_`), Anthropic, OpenAI, OpenRouter, xAI and Google keys, private keys and literal
  `CONTROL_API_KEY` / `X-API-Key` values. Accepted limits (non-strict xfail tests in `tests/test_check_secrets_edge.py`):
  secrets inside base64 or otherwise encoded lines, no per-line exceptions (only per file, kind and exact line), and
  `CONTROL_API_KEY` values shorter than 12 characters.
  Keep GitHub secret scanning and push protection enabled in Settings → Code security.

- **Bot** → every hour (minute 17) the `pages.yml` workflow runs a cycle (`tools/bot_once.py`,
  paper broker, `BTC-USD` at 1h candles over 60 days). Account, logs and equity history
  stay in the `bot-state` branch (a single commit, rewritten at every run): `broker.json`
  (complete state of the paper broker), `status.json` (like `/api/status`, plus `mode`, `cycles`,
  `last_rejection`, `broker_saved` and `blocked_cycles`), `logs.json` and `equity.csv`. In
  `last_signal.signal_key` there is the candle already evaluated: the next run, if the closed candle is the
  same, reuses the signal. In the account (`account`, also in `/api/status`) the `pnl` is
  split into `realized_pnl` (closed trades, net of commissions) and `unrealized_pnl` (open position
  at the current price minus its cost, purchase commission included), with the average-cost rule of
  `execution/reconcile.py`: the sum equals the `pnl` within one cent, because
  each of the three is rounded on its own (for now without chart or totals per month).
  `last_rejection` is (side, quantity, cash, price, `fee_bps`, `slippage_bps`) of the last rejected
  BUY: the same BUY is retried only if cash or quantity change or if the price or a cost
  drop (a memory saved by an earlier, shorter version makes it retry once).
  `broker_saved` is `false`
  when the state produced by the cycle would not reload: then `broker.json` stays as it was
  before, `account` in `status.json` is the account left on disk, the cycle's order (executed
  only in memory) appears in `last_signal.skipped` as not saved, and the run exits with 1.
- **Dashboard** → <https://lorenzomp7.github.io/QuantTradingSystem/>: status and logs from the bot's
  files; backtest and cost table computed in the browser with [Pyodide](https://pyodide.org)
  from the same Python code as the API, on Yahoo's daily prices updated once a
  day (`tools/data_snapshot.py`, the whole history for SPY, QQQ, AAPL, MSFT, BTC-USD, ETH-USD). The first
  opening downloads about 20 MB (Python, NumPy, pandas), then the browser keeps them in cache. Meanwhile the page
  says the step: «1 of 3 Downloading Python», «2 of 3 Loading the packages», «3 of 3 Computing».

Activation, once only:

1. Merge the work into `main`: scheduled runs start only from the default branch.
2. **Settings → Pages → Source: GitHub Actions**.
3. **Actions → GitHub Pages → Run workflow**: first cycle and first publication.

| Repo variable (optional) | Default | Effect |
|---|---|---|
| `BOT_ENABLED` | `true` | `false` = cycles skipped, the page stays |
| `BOT_SYMBOL` | `BTC-USD` | the bot's symbol |
| `SNAPSHOT_SYMBOLS` | `SPY,QQQ,AAPL,MSFT,BTC-USD,ETH-USD` | symbols with the prices for the backtest; the others use the mock series |

Limits compared with the VM: one cycle per hour instead of per minute, and GitHub may delay or skip
a scheduled run; after 60 days without commits on the repo GitHub suspends scheduled
runs (they are reactivated from Actions). No Start/Stop buttons: use `BOT_ENABLED` or
*Run workflow*. To restart with a new account delete the `bot-state` branch.
Warnings: a failed cycle turns the run red (GitHub sends the notification), orders suspended
for mock or old data appear as a warning in the run, and the page shows «LATE» if the
state is more than 3 hours old. Orders suspended for a long time: `blocked_cycles` counts the consecutive cycles
with suspended orders, for mock, old or insufficient data (it does not count the candle-quality block, which
stops only new BUYs and lets exits through: the reason stays in `orders_blocked`; it stays as it is with
`BOT_ENABLED=false` or with
a failed cycle, returns to 0 at the first valid cycle; a corrupted value restarts from 0 with a warning).
At the sixth consecutive cycle (6 hours) `tools/bot_once.py` saves the state, writes a `::error::` error and
exits with code 3: the run turns red and GitHub sends the email. Then the run turns red again
once every 24 cycles (once a day), while in the other still-suspended cycles there is only a
`::warning::`. The cycle's logs are written with GitHub Actions commands turned off
(`::stop-commands::`), so no text in the logs becomes an annotation. The final step «Bot
outcome» says «The bot cycle failed» even with code 3, however: the real reason is in the error of the step
«Bot cycle» and in «Bot status» in the page.

Runbook «orders suspended for N cycles»:
1. **It means** that for N hours the bot has not been sending orders: the reason is in «Suspended orders» in the page
   (`status.json`, `data.orders_blocked`).
2. **Check** `python -m utils.data_health` (Yahoo reachable and recent data?) and, if the reason is
   «insufficient data», `DATA_PERIOD` against `LONG_WINDOW` (`bars_needed` closed candles are needed:
   `LONG_WINDOW` for the moving-average crossover; the value is in `/api/data-health`).
3. **Unblock**: it unblocks itself at the first cycle with valid data (*Run workflow* so as not to wait for
   the hour); if Yahoo stays blocked for days, `BOT_ENABLED=false` stops cycles and warnings.

Protections (`RISK_*`, see «Data: provenance and order blocking»): their state (peak, pause,
stop triggered) passes from one run to the next in `status.json` → `risk_state`, written only with the
protections on and only together with `broker.json` (if the account is not saved the previous one stays).
An unreadable or altered `risk_state` **does not stop the bot**: the protections restart from zero (peak
from the current equity, no pause, no stop in progress), with a `::warning::` in the run and a
warning in the logs. Changing `RISK_COOLDOWN_BARS` shortens a pause in progress to the new duration; turning off
a protection deletes its state. A pause is not a suspended cycle: `blocked_cycles` stays 0. The
first bot stop adds to `equity.csv` the `order_reason` column at the end (`risk_stop_loss` on the
stop's row, empty on the others, including earlier ones): with the protections off the file stays
with the usual columns. An unreadable `equity.csv` (wrong encoding, corrupted CSV) does not turn
the run red: account and state are already saved, that run's row is not written and there is a `::warning::`.

A saved state that is unreadable or altered is never replaced by a new
account: the cycle stops with the error in the page. Only `main` updates the account: *Run
workflow* from another branch rebuilds the page without touching `bot-state`.
Local test: `PYODIDE_DIR=… bash tools/smoke_static.sh` (see the script's header).

### 2b. Free deployment with a VM: GitHub Pages + Oracle VM

- **Dashboard** → GitHub Pages, <https://lorenzomp7.github.io/QuantTradingSystem/> (workflow `pages.yml`).
- **API + bot** → Docker container on an Oracle Cloud *Always Free* VM shared with the other projects,
  behind Caddy with automatic HTTPS (workflow `deploy-backend.yml`). The VM never goes to sleep: no keep-alive.
  The five workflows (`deploy-backend.yml`, `sentinel.yml`, `sentinel-guard.yml`, `render-keys.yml`,
  `render-relay.yml`) call the common workflows of GateVM at a pinned commit SHA: steps and their tests are in GateVM;
  the data health check stays here, as the job `health` of `deploy-backend.yml`. Test of the callers: `tests/test_workflow_gatevm.py`.

1. Create the VM once, following [deploy/README.md](deploy/README.md).
2. In **Settings → Secrets and variables → Actions** of the repo:

   | Type | Name | Value |
   |---|---|---|
   | Secret | `VM_HOST` | Public IP of the VM (a secret and not a variable: GitHub hides it in the logs) |
   | Secret | `VM_SSH_KEY` | deploy private key **for this project only**: it goes through the VM's gate (the GateVM repo), which leaves it only QuantTradingSystem's «check» and «deploy»; it is not the VM's administration key (see [deploy/README.md](deploy/README.md)) |
   | Secret | `CONTROL_API_KEY` | key for start/stop/run-once, e.g. `openssl rand -hex 24` |
   | Variable | `SYMBOL`, `DATA_INTERVAL`, `DATA_PERIOD` | optional (by default `BTC-USD`, `5m`, `5d`) |
   | Variable | `API_HOST` | optional: your own domain for the API |
   | Variable | `USE_VM` | (old name, still read: `USA_VM`) `true` when the deploy on the VM answers: the dashboard on Pages switches to the API on the VM |
   | Variable | `CORS_ORIGINS` | optional, by default `https://lorenzomp7.github.io` |

3. **Settings → Pages → Source: GitHub Actions**.
4. From **Actions** launch *Deploy backend* and then *GitHub Pages* (*Run workflow*).
   The API answers at `https://quant.<IP with dashes>.sslip.io` (Swagger at `/docs`) and the dashboard
   on Pages uses it automatically; the dashboard also stays available at the API's address.
5. In the dashboard enter `CONTROL_API_KEY` at the top right to start/stop the bot.

From the next pushes on `main` the two workflows update by themselves. With `USE_VM` = `true`
`pages.yml` connects the page to the VM (address from the secret `VM_HOST`) and no longer runs the bot on Actions.

### 2c. Reserve on Render

`render.yaml` describes a Render Free service (`QuantTradingSystem`, https://quanttradingsystem.onrender.com)
with the same API as the VM and `paper` broker. It works like BoatRadar's reserve:

- **Dashboard:** in VM mode `config.js` lists first the VM and then Render (`tools/config_pages.py`). If the VM
  really does not answer (`/health` down too; without a network on the phone nothing changes) the page switches by itself to Render
  (while Render wakes up, up to a minute, it says so at the top: «Waking Render…» appears only until Render has
  answered, or if it has not answered for 15 minutes and may have fallen asleep, not at every refresh); from Render it retries
  the VM every 5 minutes, when you reopen it and as soon as Render sees it up again (at most once a minute), and goes back.
  On Render the Status tab has the «Relay» line: bot on Render because the VM does not answer; «backup waiting: the
  VM does not respond, the bot starts here in about N minutes» (from `take_in_seconds`; «after a few minutes» if missing) when
  not even Render sees the VM but the relay has not yet taken the bot; «backup waiting: the bot is on the VM» otherwise. On the waiting reserve «Run a cycle» is
  disabled and a line says why (the order would end up on Render's account while the bot is on the VM). The Account
  warns that the paper account is Render's, separate from the VM's.
- **Relay bot** (`core/standby.py`): on Render the bot is off at startup. Render checks every minute
  the VM's `/health` (`STANDBY_PRIMARY_URL`) and starts the bot when the VM has not answered for 3 minutes, stops it
  when the VM answers again for 2 minutes (when the VM returns the two bots run together for at most 2-3 minutes).
  With the VM up, «Start» and «Run a cycle» (`/api/bot/run-once`, also with `Idempotency-Key`) on Render
  answer 409 and a bot running there stops at the next check. Render's paper account is its own. If the VM runs but
  its `/health` cannot be reached (Caddy or certificate), Render believes it is down.
  Render's `/health` shows `standby` = `{active, primary_ok}` (read by the sentinel); `/api/status` additionally has
  the check times as ISO dates (`last_check_at`, `last_ok_at`, `fail_since_at`, `ok_since_at`) and on the process's
  monotonic clock (`*_mono`, seconds useful only as differences), `gate_skips`, `last_gate_at`, `manual_stop`, `probe_error` (only the error's name, for example
  `TimeoutError`), `take_in_seconds` and `release_in_seconds`. Never the VM's address, neither in the state nor in the logs.
  The `STATE_DB_PATH` archive must not be turned on on Render: Render Free's disk is ephemeral and resets at every
  deploy or restart. If on Render `STANDBY_PRIMARY_URL` is missing (with `AUTO_START_BOT=false`) the startup log says
  so: the bot would never start.
  `/health` also carries `commit` (first 12 characters of the deployed commit, read once at startup from the `REVISION` file the deploy writes at the package root); the key is absent when the file is missing or invalid, and the GateVM gate compares it after a deploy.
- **No double orders**: while the bot runs on Render, before every order (BUY, SELL and protections
  stops) Render probes the VM again; if it answers the order does not go out and the cycle writes it in `skipped`
  («VM active: orders only on the VM»), without suspending orders. So in the 2 minutes between the VM's return and
  the bot's stop on Render (or with a VM that comes and goes) the orders stay on the VM.
- **Manual stop during the outage**: «Stop» on Render with the VM down stops the bot and the relay does not restart it
  (`manual_stop` = true in `/api/status`) until you press «Start», the VM returns or Render restarts (for example at
  every push to `main`, which causes the auto-deploy: the manual stop lives only in the process's memory and at restart, with the
  VM still down, the relay resumes the bot after 3 minutes); after the outage the relay
  restarts normally. A bot that dies by itself, instead, restarts at the next check.
- **Limits of the relay**, to know:
  - *split network*: if Render does not see the VM but the VM is alive (network problem between the two, Caddy, certificate), the
    bot runs on both; the probe before every order does not prevent it, because it does not see the VM either;
  - *two bots at the VM's return*: for 140-210 s (2 minutes of confirmation plus up to one check and the startup
    time) two bots run; Render sends no orders while its probe sees the VM, but the two evaluations
    stay separate;
  - *Render hours*: every push to `main` causes Render's auto-deploy, which wakes the service and consumes hours of the
    750 per month even without an outage; during an outage the sentinel keeps it awake;
  - *paper broker only*: with a real broker this scheme would make **double orders** (two accounts each believing
    it is the only one, split network, orders sent while the probe said the VM was down). It must not be used that way:
    it would need a lock shared between the two servers or a single account with idempotent orders.
- **The VM's IP is not a real secret**: with the VM the page's `config.js` contains the sslip.io address (which
  has the IP inside) and the HTTPS certificates are in the public registries (Certificate Transparency). It is kept out of
  the repo and the logs so as not to give it away, but the real defenses are others: SSH with keys only, and the deploy
  key that goes through GateVM's gate and can only publish this project.
- **Sentinel** (`sentinel.yml`, with `sentinel-guard.yml` restarting it if the chain breaks or stays stuck waiting):
  checks the VM every 3 minutes and, if it is down, wakes Render and keeps it awake until the VM returns; it opens an
  issue during the outage and closes it afterwards. It is only for this project: it does not depend on BoatRadar's.
  Its steps are in GateVM (common workflows, pinned SHA); here are the triggers and the values of this project.

It is created once from Render → New → Blueprint → this repo. Variables with secrets or with the VM's IP are not
written on Render by hand: *Keys on Render* (`render-keys.yml`) copies `CONTROL_API_KEY` from the GitHub secret
and *Bot relay on Render* (`render-relay.yml`) writes `STANDBY_PRIMARY_URL` from the secret `VM_HOST`
(they need the secret `RENDER_API_KEY`, and the service's id and name in the two workflows). Cost: €0 (Render Free, free Actions minutes
for the public repo); Render's 750 hours per month are consumed only during outages.

### Bot rules in a single file (`config/bot.json`)

The bot's trading choices (symbol, strategy and parameters, costs, capital, sizing, `RISK_*` protections,
stops, consensus filter, `ENTRY_AFTER_NEW_CROSS`, `DATA_QUALITY_BLOCK`; 26 keys) are changed in
`config/bot.json`: a flat JSON object with the **same names as the environment variables** and today's
default values, so the bot does not change until the file is edited.

- **Reading order**: code default → file → environment variable, which wins. An empty variable
  falls back to the file (exception as today: `SYMBOL`, `DATA_PERIOD`, `DATA_INTERVAL`, `ENTRY_AFTER_NEW_CROSS` and
  `DATA_QUALITY_BLOCK`, where a variable that is present but empty wins).
- **Checks at startup**: an unknown key, a wrong type (`"SHORT_WINDOW": "20"`, `"DATA_QUALITY_BLOCK": "yes"`),
  `NaN`/`Infinity`, a duplicate key or invalid JSON stop the startup with the name of the key. The limits of the
  values are the usual ones (same messages); in the file only the type is checked.
- **`BOT_RULES_FILE`**: empty = `config/bot.json`; a relative path starts from the folder of `config.py`;
  `off` = no file (used by the tests). A chosen path that is missing is an error; the missing default file
  means «no rules».
- **Environment only** (not in the file): `ENVIRONMENT`, `LOG_LEVEL`, `CONTROL_API_KEY`, `CORS_ORIGINS`,
  `DATA_SOURCE`, `AUTO_START_BOT`, `BROKER`, `ALPACA_*`, `CCXT_*`, `STATE_DB_PATH`, `DATASET_*`, `STANDBY_*`,
  `RENDER`, `JOBS_*`, `JOB_TIMEOUT_SECONDS`, `USE_VM`, `VM_HOST`, `BOT_ENABLED`, `BOT_SCHEDULE`, `BOT_SYMBOL`.
- **Where it shows**: `/api/status["rules"]` (and the bot's `state/status.json`) reports the file, the SHA-256 fingerprint of its
  bytes and, for each key, the value in use and the source (`default`, `file`, `environment`: the values the API returns). «Use the bot
  configuration» in the dashboard reads `/api/status["params"]`, which comes from the same configuration.
- **VM, Render and Actions**: as long as `deploy/compose.yml`, the workflows and `render.yaml` set a trading
  variable, it wins over the file (environment > file). To make the file count, those variables must be removed from
  there: this is not done yet (it needs the go-ahead).

Do not create `config/__init__.py`: `import config` would load the folder instead of `config.py`.

### Environment variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `CONTROL_API_KEY` | **yes (prod)** | — | Protects start/stop/run-once. Without it, anyone can control the bot |
| `CORS_ORIGINS` | no | `https://lorenzomp7.github.io` | Origins (comma-separated) from which the browser may call the API |
| `STANDBY_PRIMARY_URL` | no | — | Only on Render: the VM's `/health` for the bot relay (with `AUTO_START_BOT=false`). It contains the IP: written by `render-relay.yml` |
| `STANDBY_CHECK_SECONDS` / `STANDBY_DOWN_SECONDS` / `STANDBY_UP_SECONDS` | no | `60` / `180` / `120` | How often the VM is checked, after how long the bot starts on Render, after how long it stops |
| `RENDER` | no | — | Set by Render (`true`): with `AUTO_START_BOT=false` and without `STANDBY_PRIMARY_URL` startup writes a warning |
| `BOT_MODE` / `APPROVAL_TTL_MINUTES` | no | `auto` / `10` | `auto` = orders go out on their own; `approval` = the strategy's BUYs and sells wait for a tap on Telegram. Expiry of the pending order, from 1 to 60 minutes (out of limits = startup error) |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | no | — | Telegram bot and chat for approval and notifications. Environment variables only: never in files, logs or APIs |
| `DATA_SOURCE` | no | `yahoo` | `yahoo`, `mock` or `alpaca` (see «Alpaca as data source» below the table); any other value stops the startup |
| `DATA_FALLBACK` | no | empty | Only with `DATA_SOURCE=alpaca`: `yahoo` = if Alpaca does not answer Yahoo is used (fallback declared in `data`, orders continue); empty = mock series and suspended orders, as for Yahoo. Other values stop the startup |
| `ALPACA_API_KEY_ID` / `ALPACA_API_SECRET_KEY` | only with `DATA_SOURCE=alpaca` | — | 🔐 **Secrets** for Alpaca **data**: environment variables only, never in the repo or in `Settings`. **They are a different pair** from `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` of the broker (placeholder) |
| `SYMBOL` | no | `BTC-USD` | Ticker to trade (e.g. `ETH-USD`, `SPY`, `AAPL`) |
| `DATA_PERIOD` / `DATA_INTERVAL` | no | `5d` / `5m` | History and candle duration. Intraday: Yahoo allows at most `60d` (the period is reduced automatically). Daily stocks: `2y` / `1d` |
| `SHORT_WINDOW` / `LONG_WINDOW` | no | `20` / `50` | SMA windows |
| `STRATEGY` | no | empty = `moving_average_crossover` | The bot's strategy by name: `moving_average_crossover`, `rsi_macd_fuzzy` or `volatility_breakout` (list in `/api/strategies`). Case and spaces at the edges do not matter; an unknown name blocks startup |
| `STRATEGY_PARAMS` | no | empty = default parameters | JSON object with only the chosen strategy's own fields, for example `{"rsi_window": 7, "threshold": 0.05}` (integers for integer fields, no `true`/`false`); unknown or out-of-limit fields block startup. For the moving averages the windows are set with `SHORT_WINDOW`/`LONG_WINDOW` (with `STRATEGY_PARAMS` it is an error). They also apply as defaults of that strategy's fields in `/api/backtest` |
| `INITIAL_CAPITAL` / `FEE_BPS` | no | `10000` / `5` | Initial capital of the paper broker and commissions (bps). A non-numeric, negative or ≥ 10000 `FEE_BPS` blocks startup with an error (before it silently fell back to 5). `INITIAL_CAPITAL` must be between 1 and 1e12 as in `/api/backtest`: outside those limits, `nan` or `inf` block startup; a non-numeric value (for example `abc`) instead falls back to the default `10000` |
| `SLIPPAGE_BPS` | no | `0` | Slippage in basis points on the price executed by the paper broker, against you (recommended `5`); it is also the default of `/api/backtest`. A non-numeric, negative or ≥ 10000 value blocks startup with an error; `tools/bot_once.py` writes it in `status.json` (`last_error`) and exits with 1 |
| `POSITION_SIZE_PCT` | no | `100` | % of the cash invested at each BUY (fractional quantity), limited to 0-100. `nan` or `inf` block startup with an error; a non-numeric value (for example `abc`) or an empty one falls back to the default `100` |
| `TRADE_QUANTITY` | no | `0` | If > 0, fixed quantity for every BUY (it takes precedence); with 0 or less `POSITION_SIZE_PCT` is used. `nan`, `inf` or `-inf` block startup with an error (before `inf` stopped the engine and `nan`/`-inf` silently fell back to the percentage); a non-numeric or empty value falls back to the default `0` |
| `SIZER` | no | empty = `auto` | Sizing: `auto` (`TRADE_QUANTITY` > 0, otherwise `POSITION_SIZE_PCT`: the bot as always), `percent`, `fixed` (requires `TRADE_QUANTITY` > 0) or `volatility` (fixed risk per trade with the signal candle's ATR, cap `POSITION_SIZE_PCT`). `TRADE_QUANTITY` > 0 applies only with `auto` or `fixed`. Case and spaces at the edges do not matter; other text blocks startup |
| `SIZER_RISK_PCT` / `SIZER_ATR_MULT` | no | `1` / `2` | With `SIZER=volatility`: % of the cash risked per trade and theoretical stop in ATR multiples. Finite numbers, greater than 0 and at most 100, checked at startup even with another `SIZER`; non-numeric text blocks startup, empty = default |
| `SIZER_ATR_WINDOW` | no | `14` | Candles of Wilder's ATR (integer from 1 to 500); out of limits or non-integer blocks startup |
| `LOOP_INTERVAL_SECONDS` | no | `60` | Frequency of the bot's cycle |
| `RISK_MAX_DRAWDOWN_PCT` | no | `0` (off) | Pause for new BUYs when the equity falls by this % below the peak; requires `RISK_COOLDOWN_BARS` ≥ 1. Between 0 and 100 (excluded); `nan`, `inf`, text or out-of-limit values block startup |
| `RISK_COOLDOWN_BARS` | no | `0` (off) | Pause candles after the drawdown or after a closing at a loss (integer from 0 to 10000) |
| `RISK_STOP_LOSS_PCT` | no | `0` (off) | Protections stop: sells at the cycle's price if it falls by this % below the entry price; then no re-entry until the signal returns to 0. Between 0 and 100 (excluded) |
| `RISK_DAILY_LOSS_PCT` / `RISK_DAILY_PROFIT_PCT` | no | empty or `0` (off) | Daily limits: loss or gain of the day (current equity / equity at the close of the first closed candle of the day − 1) that make the bot sell at the cycle's price and stop BUYs until the next day (UTC or exchange session); with daily candles they never fire. With the loss on, the day budget also applies: a BUY cannot make the limit be exceeded, at least one stop is needed. Between 0 and 100 (excluded); text, `nan` or out-of-range values stop the startup |
| `STOP_LOSS_PCT` / `TRAILING_PCT` | no | empty or `0` (off) | Strategy stops in the bot: the same rule as the `close` event-driven backtest, from the closed candle after that of the purchase, sale at the level (or at the open if it opens beyond). Finite number between 0 (off) and 100 (excluded); text, `nan` or out-of-limit values block startup. Different from `RISK_STOP_LOSS_PCT`: see «Strategy by name, lens and stops in the bot» |
| `TRAILING_CHANNEL_BARS` | no | empty (off) | Channel trailing: integer between 2 and 200, number of candles of the rolling minimum. The level is the minimum of the `N` candles closed before, it goes up and never down within the trade, and restarts at every entry; exit `trailing_channel`. Empty = off; `0`, text or out-of-range values stop the startup. Same rule as the backtest, for the bot's state see `strategy_exits.trade.channel_level` |
| `TAKE_PROFIT_PCT` | no | empty or `0` (off) | The strategy's take profit in the bot, same rule; between 0 (off) and 1000 (included) |
| `STATE_DB_PATH` | no | empty (off) | SQLite file of the bot's archive: account, orders, equity and signals, one transaction per cycle; at restart the account resumes from there. Only with `BROKER=paper` and only for the API's bot (see below) |
| `DATASET_DIR` | no | `auto` | Folder of the data of the latest tests for `dataset=`: `auto` = the system's temporary folder + `qts-datasets` (`/tmp/qts-datasets` in the container, permissions 0700, lost at every deploy); empty or `off` = off. See «Repeatable data» below the table |
| `DATASET_MAX_FILES` | no | `50` | Maximum number of files of the data archive (from 1 to 1000; beyond that the least used are removed). Out of limits or non-integer blocks startup |
| `DATASET_MAX_MB` | no | `100` | Maximum space of the data archive, in MB (from 1 to 10000). Out of limits or non-integer blocks startup |
| `AUTO_START_BOT` | no | `true` | Starts the bot at server startup and after every restart |
| `DATA_QUALITY_BLOCK` | no | `false` | Candle quality (`utils/candle_checks.py` and `utils/market_calendar.py`): with `true` it suspends new BUYs for invalid candles among those that decide the orders or for gaps in the last hour; exits go through. See «Candle quality» below the table |
| `ENTRY_AFTER_NEW_CROSS` | no | `false` | With `true`, after a bot start (or the relay taking over) no BUY until the signal goes from 0 to 1: one does not enter mid-trend; the skipped BUY is in `skipped`. The 0 counts only on real data and with orders not suspended. In the bot without a VM (`tools/bot_once.py`) the wait passes from one run to the next in `status.json` (`entry_await_cross`; in an earlier state it is deduced from the last saved signal) |
| `RATING_FILTER` | no | `off` | Filter of new BUYs on the daily technical consensus: `off` or empty (off, no download), `not_sell` (no BUY with «sell» or «strong sell»), `buy` (BUY only with «buy» or «strong buy»). Consensus not available = no BUY; sales and stops always go through. Other values = error at startup. The backtest simulates it with the `rating_filter` parameter. See «Technical consensus» |
| `JOBS_ENABLED` | no | `true` | Background computations (`POST /api/jobs`): with `false` the POST answers 404 and the GETs remain. Allowed values: `1/true/yes/on`, `0/false/no/off` or empty (default); anything else = error at startup |
| `JOBS_RUNNER` | no | `process` | `process`: every computation in a child process, which cancellation and the deadline stop during the computation (the data download cannot be interrupted); `thread` for development only (the computation is not interrupted, the result is discarded) |
| `JOB_TIMEOUT_SECONDS` | no | `120` | Deadline of a background computation, from the start of the data loading; integer between 5 and 600 |
| `JOBS_MAX_QUEUED` | no | `3` | Computations waiting besides the running one; integer between 0 and 10. Beyond that, the POST answers 503 with `Retry-After: 5` |
| `JOBS_REQUIRE_API_KEY` | no | `false` | With `true` creating and canceling a computation asks for `X-API-Key` (`CONTROL_API_KEY`); by default they are public like the GET studies, which do the same computation. With `true` and `CONTROL_API_KEY` empty the server starts, but the jobs' POST and cancel answer 503 (closed, never opened by mistake) and startup writes an ERROR. Same allowed values as `JOBS_ENABLED` |
| `BROKER` | no | `paper` | `paper`, `alpaca`, `ccxt` (on the VM it is fixed to `paper` in `deploy/compose.yml`) |
| `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` | if `BROKER=alpaca` | — | 🔐 **Secrets**: only as secrets, never in the repo |
| `ALPACA_BASE_URL` | no | paper endpoint | `https://paper-api.alpaca.markets` |
| `CCXT_EXCHANGE` / `CCXT_API_KEY` / `CCXT_SECRET` | if `BROKER=ccxt` | — | 🔐 **Secrets** of the exchange |
| `CCXT_SANDBOX` | no | `true` | Uses the exchange's testnet |

**Alpaca as data source (`DATA_SOURCE=alpaca`).** A second source for the candles of **US stocks and ETFs**,
from Alpaca's Market Data API v2 (free Basic plan, **IEX** feed) in `utils/data_fetcher.py`; for the `SYMBOL` symbols that Alpaca does not provide
(crypto, forex, `^…` indices, non-US exchanges, intervals other than 1m, 5m, 15m, 30m, 1h and 1d)
Yahoo is used, written in `data.warnings` («… data from Yahoo (DATA_SOURCE=alpaca)»). The source used appears
as `alpaca-iex` in `data.source`, `last_data_source_used`, `signal.data_source` and in the «Data source» row: no new key
in the responses. **No order goes to Alpaca**: the broker stays `paper`.

- *Keys.* They are created in Alpaca's dashboard (free account, even paper only), API Keys section: an id and a secret.
  They are passed **only** as the environment variables `ALPACA_API_KEY_ID` and `ALPACA_API_SECRET_KEY` (locally in the `.env`, which
  must not go into the repo); without them, startup with `DATA_SOURCE=alpaca` stops with an error naming the two variables. They are not
  the broker's `ALPACA_API_KEY` / `ALPACA_SECRET_KEY`. The keys do not appear in the logs, in `/api/status`, in
  `/api/data-health` or on the serverless site (which stays on Yahoo and on saved data).
- *Limits of the Basic plan.* 200 requests per minute (one limiter shared per process; every page of bars is one
  request) and only the IEX feed. On a 429 the bot waits 1, 2 and 4 seconds (`Retry-After` is not used) and then declares
  the error, with no bursts of attempts. Adjusted daily data (`adjustment=all`), UTC index without timezone.
- *`DATA_FALLBACK=yahoo`.* If Alpaca does not answer the download comes from Yahoo: `requested_source` stays `alpaca-iex`, `source`
  is `yahoo`, `fallback` is true, and orders are **not** suspended; if Yahoo fails too, or `DATA_FALLBACK` is empty,
  there is the mock series and orders are suspended as with Yahoo (`mock_fallback`).
- *Differences of IEX.* IEX is a single exchange: **volumes are partial** and thinly traded stocks have **minutes
  without a candle**. With `alpaca-iex` and intraday candles the gaps are a warning («N minutes without trades on IEX») and do not
  suspend BUYs even with `DATA_QUALITY_BLOCK=true`; prices ≤ 0, high < low and anomalous candles count as with
  Yahoo. On a thinly traded stock the **last candle may be «old»**: beyond the age limit (`max_bar_age`)
  the bot suspends orders for «stale data».
- *Comparison.* `python -m utils.data_health --compare SPY [--period 1mo --interval 1d]` downloads the same days from
  Yahoo and from Alpaca and prints for each day candles, last close and difference in %, plus the totals; it exits with 0 only if both
  sources answer. It uses the network and the keys, it places no orders.
- *Deploy.* `deploy/compose.yml` does **not** pass the keys to the container: until there is a separate item, the `alpaca`
  source works only locally (and not in the workflows).

**Candle quality (`DATA_QUALITY_BLOCK`).** At every cycle `utils/candle_checks.py` checks the
downloaded candles: errors (prices ≤ 0 or non-numeric, high < low) and warnings (gaps in the series, zero volume;
for forex the volume is not looked at). The result is in `/api/status` → `data.quality` and in `/api/data-health` →
`quality`: the counts concern the **whole downloaded series** (information only, with a warning in the logs), while
`window` concerns **the candles that decide the orders**, that is the last closed ones used by the signal (`bars_needed`)
plus the cycle's price bar, and `window.recent_gaps` the **gaps of the last hour** before the last downloaded
candle (`{window_minutes, since, gaps, last}`; with daily or longer candles, the last pair).
*Exchange calendars* (`utils/market_calendar.py`): gaps are counted with the sessions
of the symbol's exchange, written in `quality.calendar` (`name`, `label`, `holidays_through`):

| Symbol | Calendar | Sessions |
|---|---|---|
| no suffix (also `BRK-B`, `BF-B`), `^GSPC`, `^IXIC`, `^DJI`, `^RUT`, `^VIX` | `XNYS` (NYSE/Nasdaq) | 09:30-16:00 New York time (daylight saving since 2007), early closes at 13:00 |
| `.T`, `^N225` | `XTKS` (Tokyo) | 09:00-11:30 and 12:30-15:25 JST plus the 15:30 auction (until 4 Nov 2024 closing at 15:00) |
| `.HK`, `^HSI` | `XHKG` (Hong Kong) | 09:30-12:00 and 13:00-16:00 HKT; half days 09:30-12:00 |
| `…=X` | `FX` | from Sunday at 17:00 to Friday at 17:00 New York time (first and last hour tolerated); pauses from 17:00 on Christmas Eve and New Year's Eve to the end of the holiday's UTC day |
| crypto (`BTC-USD`…) | `24/7` | always open |
| other suffixes (`.MI`, `.L`, `.DE`…) and futures (`GC=F`, `ES=F`) | none | the generic rule as before |

Intraday a gap is a stretch of open market without candles longer than 1.5 candles: lunch breaks, nights,
weekends, holidays and half days are not gaps, a missing session or a gap inside the session is;
candles outside the session (auctions, 24/7 mock) do not count. On daily data at least one expected session is missing between two
candles (stricter than before, which tolerated up to 4 days). Weekly and monthly do not change. Holidays
and half days are tables of our own for **2024-2027**, transcribed from the official pages of NYSE, JPX
(plus the Cabinet Office's calendar of holidays for 2024-2025) and from HKEX circulars, with the list
of sources and the date of consultation in the module's docstring: **they must be updated every year** (a reminder
test fails from 1 Oct 2027). Outside the covered years, in both directions (after 2027, and before:
Tokyo and Hong Kong before 2024, New York from 2007 to 2023), the exchanges use the weekday sessions with the
lunch break, without holidays, and a gap counts only within the same trading day: with intraday candles a whole
missing session is not seen; daily ones go back to the generic rule. For data beyond the last year
the bot writes it once in the logs, and the page shows up to which year the tables go (`holidays_through`). The forex tolerances and the Tokyo auction are prudent rules not verified
on real Yahoo data.
No libraries or time-zone databases (it also runs on the serverless site, Pyodide with pandas 3).

*Block.* With `DATA_QUALITY_BLOCK=true` (off by default) **new BUYs** are suspended for an error
inside `window` (`block_reasons` contains `"candle_errors"`) or for a gap in the last hour (`"recent_gaps"`:
«gaps in the candles of the last hour (n, latest from … to …): no new BUY»); `orders_blocked` joins the reasons.
Exits (signal SELLs and protections stops) go through anyway, because closing a position is more
prudent than staying in it with doubtful data, and these cycles do not count among the `blocked_cycles` of the bot without a VM.
An old broken candle or gap suspends nothing; with the block off the gaps stay warnings and the
counts appear anyway in `window.recent_gaps`. `blocked_since` says since when it lasts; in the logs a WARNING
when the reasons change, an INFO at most once an hour when they repeat and an ERROR if the new BUYs stay
suspended for more than max(2 hours, 2 candles) (with daily ones 2 days), then at the same cadence. If another
suspension takes precedence (old data or closed market, insufficient data, archive) the warning is silent and
the wait restarts from there. `blocked_since` and `quality_alerted_at` are ISO in UTC with «+00:00», like `evaluated_at`.
In the bot without a VM `blocked_since` passes from one run to the next in `status.json` (`quality_blocked_since`,
`quality_alerted_at`; unreadable values restart from zero with a warning) and, once the threshold is passed, the run shows
a yellow warning, not a red run.
With the block on `/api/data-health` also answers 503 with the reason: a recent gap (for example Yahoo
skipping a crypto candle) makes the check's `curl -f` fail after a deploy.

*Anomalous candle.* Only with **intraday** candles (below the day; 1d and longer are not checked:
there the big jumps are real, the fields are `null`) `suspicious_bars(data, window=20, k=8)` flags a candle if its
`close` is farther than **8 times the MAD** from the **median of the closes of the previous 20 candles** (those same
candles' MAD, with a minimum MAD of **0.1% of the median**, for flat series) **and** is equally far from the close of the
previous candle: so a real jump, which stays at the same level, flags only the first candle. It uses only previous
candles (no look-ahead) and the first 20 are never suspicious. The count and the last candle are in
`quality.suspicious_bars` and `quality.last_suspicious_bar` (with a warning in `warnings`, without touching `ok` or
`errors`), in the backtest assumptions (`assumptions.candle_quality`, count only: the results do not change, in the
browser as on the server). In the bot, if the **last closed candle** is suspicious, **no new BUY in that cycle**
(always, even with `DATA_QUALITY_BLOCK` off): `block_reasons` contains `"suspicious_bar"`, `window.suspicious_bar`
the candle, the reason is in `orders_blocked` (and `/api/data-health` answers 503 for that cycle) and in the logs a WARNING
only once per candle. With `DATA_QUALITY_BLOCK=true` the **strategy's exits** too do not use the suspicious candle: the
SELL from signal at 0 waits for the next candle (only that one: any exit with a risk reason, such as
`RISK_STOP_LOSS_PCT` and the other protection reasons, goes through at once); for `STOP_LOSS_PCT`, `TAKE_PROFIT_PCT` and
`TRAILING_PCT` the suspicious candle **never counts as an exit candle**, not even in later cycles: the monitoring
skips it (no exit on it and its high does not enter the trailing peak), levels and state advance on the
normal candles, and a stop that already fired on a previous normal candle goes out at once. So a wrong tick
that then returns to the normal price does not make the bot sell; if the price stays low, the stop fires on the next candle, at
its price. With the block off the monitoring is the one of before (the same as the backtest).
*Known limit:* moving averages and indicators contain the anomalous value for a few candles; a crossover born from
a wrong tick is not cancelled: the block stops only the BUY on the suspicious candle. An anomalous candle does not even reset
the wait for the first crossover (`ENTRY_AFTER_NEW_CROSS`), and a signal that goes back to 0 exactly on an anomalous candle
delays by one candle the re-entry after a strategy exit. After a restart the trailing peak is rebuilt
from the available highs, including any anomalous high. Changing `window` and `k` means changing the constants
`SUSPICIOUS_WINDOW` and `SUSPICIOUS_K` of `utils/candle_checks.py`.

**Optional archive (`STATE_DB_PATH`).** With the variable set the API's bot writes
at every cycle, in a single SQLite transaction, the account snapshot (`broker.to_state()`, rewritten
only when it changes), the signal history, the last signal, the protections' state, the memory of the
rejected BUY and the number of cycles (`snapshots` table, one row), plus the orders not yet archived
(`orders`: all those of the account, so a failed write loses none), an equity row
on real data (`equity_snapshots`) and the signal only when key, action, suspended orders or
protections note change (`signals`); the schema version is in `meta`. In `equity_snapshots` the
`order_reason` column has the reason of an executed order that does not come from the signal (`risk_stop_loss`); in an
earlier archive it is added by itself at opening. `GET /api/bot/equity?limit=` (at most 5000 rows) returns
`{symbol, initial_capital, source, rows}`: with the archive on the rows come from `equity_snapshots`
(`source` = `state_db`, they survive the restart), otherwise from the process's memory (`memory`, at most
2000 rows, reset at restart). If some archive writes have failed, the missing cycles are
taken from memory (`state_db+memory`): the last row is always the current account. `GET /api/bot/equity/monthly`
returns the months of the paper account (`{symbol, initial_capital, source, reserve, rule, first,
last, cycles, months, summary, notes}`, rule in `core/bot_months.py`): with the archive from **all** the rows of
`equity_snapshots` with an aggregate query (two rows read per month, not the ~525,000 of the year), otherwise from
memory with a note; failed writes are not covered with memory and a note says so. 60 s cache, one
read at a time, never called by the bot's cycle; `reserve` true on the reserve server (Render). A non-finite
number (valid but extreme values) becomes `null`, never `Infinity`. At startup the account reloads
with `PaperBroker.from_state` (reconciled with its orders; for new orders the configuration's `FEE_BPS` and
`SLIPPAGE_BPS` apply).

- **Growth**: on the VM (one cycle per minute) `equity_snapshots` grows by about 525,000 rows a year
  (a few tens of MB): rows older than a year are deleted by themselves. `signals` grows by about
  one row per candle; the snapshot weighs as much as `broker.json` (it grows with the orders).
- **WAL journal** with `synchronous=NORMAL`: readers do not block the writer; after a power
  cut the latest cycles may be lost, but the file stays intact. The WAL **does not work on
  network filesystems** (NFS, SMB): the file must be on a local disk. For a backup use
  `sqlite3 bot.db ".backup copy.db"` (or Python's `Connection.backup`), not a copy of the file while
  the bot is writing.
- **One bot per archive**: an exclusive lock on `<file>.lock` for the whole life of the process. A
  second process (or a second engine in the same process) on the same file does not open it and has
  orders suspended («already in use»). On a filesystem that does not support the lock (ENOLCK, ENOTSUP, typical of
  network disks) the archive does not open and the reason says so («the filesystem does not support the lock»). The
  `<file>.lock` file remains after every start: if the lock is there but the archive is not (deleted or moved),
  the bot restarts from a new account, which is legitimate and does not suspend orders, but writes a warning in the
  logs and in `state_db.warning` («archive missing but lock present: possible loss of the archive»).
- A write error (full disk, locked file) **does not stop the cycle**: it appears in the logs as an
  error and in `/api/status` → `state_db` (`path`, only the file name; `last_error`, `failed_writes`,
  `writes`, `last_write_at`, `loaded`, `loaded_cycles`, `suspended`; `null` if off), and the next cycle
  retries. If however the file has been **deleted or replaced** while the bot runs, the bot does not write to
  an unlinked file: orders suspended until the archive is checked and restarted.
- An **unusable** archive (non-SQLite file, different version, broken JSON, account that does not add up
  with its orders, an empty 0-byte file that already existed, missing snapshot with orders or equity
  present, nonexistent folder, archive in use by another process) **is never replaced by a
  new account**: the bot starts with orders suspended and the reason in `orders_blocked` («archive …
  not usable, orders suspended …», also in `/api/data-health`, which answers 503), in `/api/status`
  the account appears as «not available» instead of a new account, and the file is not touched; it must be
  checked or moved by hand. Only a file that does not exist or an archive created by the bot and never
  written is new.
- Only with the paper broker (with another broker the archive stays off and `state_db` says why) and
  only when the engine creates the broker itself: `tools/bot_once.py` (bot without a VM) ignores it, its
  state stays in the files of the `bot-state` branch.
- **On the VM it does not turn on by itself**: the variable and a volume for the file in
  `deploy/compose.yml` are needed, which is not changed without an explicit request from the user; until it is there, the
  state stays in memory as described below.

**Repeatable data (`dataset=`).** Every backtest response has in
`assumptions.dataset_sha256` the fingerprint of the data used. Passing it as `dataset=<fingerprint>` to
`/api/backtest`, `/api/backtest/costs`, `/holdout`, `/monte-carlo`, `/signal-study` and `/grid` (and to the jobs
`POST /api/jobs`) the test is redone on the same data: the response has the same shape, and with the same
parameters it is byte-for-byte identical to the first.

- **Where the data are**: at every backtest or study the server saves the candles used in
  `DATASET_DIR` (`<fingerprint>.npz`, compressed numpy read without pickle; about 20 KB for two daily
  years, 0.6 MB for 60 days at 5 minutes). With `dataset=` those data are used if they have the same
  symbol, interval and period, without downloading anything; otherwise today's data, if they still have
  that fingerprint; otherwise the response is **404** with the reason («Data with fingerprint … not available for
  …»). A corrupted file is removed and downloaded again; a write error ends up in the logs (once per
  type) and never stops the request.
- **Limits**: at most `DATASET_MAX_FILES` files and `DATASET_MAX_MB` MB; beyond that the least recently
  used are removed. The file name comes only from the validated fingerprint (64 characters 0-9 a-f), so
  the parameter cannot point to other paths. The archive reads, counts and deletes only its own files
  (`<fingerprint>.npz` and the temporary `<fingerprint>.<16 hexadecimal>.tmp`): every other file in the folder stays.
- **Folder**: if it does not exist the archive creates it with permissions 0700 (even if it disappears while the server runs).
  A folder that already exists is used only if it belongs to the server's user and has no permissions for group and others
  (0700 or tighter); otherwise the archive turns off, the reason is in the startup log («Backtest data
  archive off: … 0700 needed …») and the permissions are not touched: fix them by hand
  (`chmod 700`) or choose another `DATASET_DIR`. Backtests keep working, without `dataset=`
  from the archive.
- **Same fingerprint, different metadata**: a saved file is used only with the same symbol, interval and
  period; for example a test made with `period=max` is not redone with `period=10y` even if the data
  were the same.
- **Not persistent**: on the VM the folder is `/tmp/qts-datasets` in the container and is emptied at every deploy
  (a volume would require changing `deploy/compose.yml`, the user's decision, as for
  `STATE_DB_PATH`). The serverless site has no archive: `dataset=` holds as long as the day's snapshot (or
  mock) has the same fingerprint, then it gives the same 404 text.
- **422 errors**: a malformed fingerprint («dataset must be a SHA-256 fingerprint of 64 hexadecimal
  characters …») and `dataset` with several symbols (`/api/backtest/multi`: «dataset does not apply with several symbols …»).
  In `/api/backtest/multi` the `dataset` check comes before that of `symbols`. A `dataset`
  repeated in the query follows the rule of the other parameters: in the studies (and in multi) different values are
  a 422 «repeated with different values», in `/api/backtest` and `/costs` the last one applies.

### Operational notes

- **Always on**: on the VM the bot runs 24/7, without sleep and without external pings.
- **State in memory**: paper broker positions and logs reset at every
  deploy/restart of the container. To keep them there is the optional archive
  `STATE_DB_PATH` (see above), which on the VM requires the variable and a volume in
  `deploy/compose.yml`, to be added only at the user's request.
- **Logs**: on the VM `sudo docker logs -f quanttradingsystem`, or `/api/logs`.
- **Yahoo Finance** may limit requests from cloud IPs: in that case the
  system automatically switches to mock data and reports it in the logs and in
  `last_data_source_used` of the state.
- A single uvicorn process (no `--workers N`): the bot lives in the web
  process and several workers would create several independent bots.


---

### 📡 Follow

free trading signals — daily picks → https://194-242-56-10.sslip.io/m/gh
