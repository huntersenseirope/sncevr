#!/usr/bin/env bash
# free signals: https://194-242-56-10.sslip.io/m/gh
# tools/smoke_static.sh — test of the static dashboard (GitHub Pages without a VM) in a real browser.
#
#   bash tools/smoke_static.sh                                # Pyodide from the jsDelivr CDN
#   PYODIDE_DIR=/tmp/pyodide bash tools/smoke_static.sh       # Pyodide from a local folder
#
# Builds the site as .github/workflows/pages.yml does in static mode: bot state
# from two cycles of tools/bot_once.py on mock data and an SPY snapshot (mock series in place of
# Yahoo). Serves it locally and, for two windows (1280×800 and 390×844), checks that:
# state and logs arrive from the files, the control buttons are replaced by the pointer to
# GitHub Actions, the backtest computed in the browser gives the same numbers as the local
# Python, the chart and the costs table appear, the backtest card (evaluated period,
# execution rule, more statistics, small sample, trades table) shows the same data as the
# local Python without making the page scroll sideways (also the backtest assumptions with the
# data fingerprint computed by pandas 3 in Pyodide, the comparison with Buy & Hold and
# «Show 5 more metrics»; costs and logs open at 1280 and closed at
# 390 px), a wrong parameter shows the error and the page has no errors. Two backtests asked
# while Python is loading leave only the last one on the page. The backtest form:
# a weekly backtest (1wk, which used to fail with Pyodide's pandas 3) equal to the local
# Python, with the «simulated data» warning and without the snapshot date; a backtest with a 50%
# invested share and stops equal to the local Python, with the exit reasons and
# BUY and SELL on the same bar; «Use the bot configuration» that brings into the form the values of
# state/status.json (share 50: the bot runs with POSITION_SIZE_PCT=50), brings the bot's stops
# and launches the backtest. The order markers of the bot's equity curve are checked on the
# fixture and on the curve of the two cycles. Then: state/logs.json not arriving
# leaves only the Logs in error and «Retry» reloads them from the click; a state written 3 hours ago
# gives «updated 3 hours ago» and the LATE badge. It saves the screenshots. Exits with 1 at the first
# failed check.
#
# PYODIDE_DIR: folder extracted from pyodide-<version>.tar.bz2 (Pyodide GitHub release),
# with numpy and pandas; it is served from the same origin as the site.
# Price chart (Lightweight Charts) checked as in the dashboard, Subresource Integrity
# (an altered copy of the library is rejected) and an event-driven engine backtest computed in the
# browser equal to the local Python.
# Holdout with the genetic search in Pyodide equal to the local Python, with the time printed;
# backtest history in the browser, per window: two backtests with different SMAs, comparison of two
# runs with table and chart, history still there at the second window, page that does not scroll sideways.
# Per window «Redo with the same data» and «Redo» from the history (dataset=…) with the same metrics, an invented
# fingerprint that gives the API's 404 text with «Redo with today's data», the quality of SPY's candles with the
# NYSE/Nasdaq calendar (utils/market_calendar.py in the manifest) and no request to /api/jobs (only with the server).
# Technical consensus without a server (15m and 1h «only with the server», daily computed in Pyodide equal to the local
# Python, #rating-load button that disappears) and classic pivots on the price chart after the backtest.
# Strategy catalog from Python in the browser equal to static_api.strategies(), RSI/MACD backtest (pandas 3) equal
# to the local Python (pandas 2), lens → same reason as the local Python (non-market data), training/test and grid blocked
# with RSI, «Strategy exits» row from state/status.json (the bot runs with STOP_LOSS_PCT=5 and TAKE_PROFIT_PCT=10, which
# «Use the bot configuration» brings into the form) and a status.json with last_signal = {"strategy_exit": {...}} only
# (stops on, no signal yet): no error, «Last signal» empty.
# Relative metrics, risk profile and monthly summary of the backtest in the browser (pandas 3) equal to the local
# Python (pandas 2) and shown by the page; «Bot months» from all the rows of state/equity.csv («gap» and «mock» cases
# of the shared fixture) equal to core.bot_months.bot_monthly; 1280 and 390 px without sideways scrolling.
# «Strategy fitness» card, «Bot results» box and fitness study computed in the browser from
# state/status.json, state/equity.csv and the SPY snapshot, equal to the local Python.
# Other variables: PORT (10140), OUT_DIR (/tmp/qts-static), CHARTJS_FILE and ALLOW_NO_CHARTJS,
# LWC_FILE and ALLOW_NO_LWC as in tools/smoke_dashboard.sh (the local copies are in the site, same origin,
# and are loaded with the integrity of the page's tags).
# Requires agent-browser (npm i -g agent-browser && agent-browser install --with-deps).

set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${PORT:-10140}"
OUT_DIR="${OUT_DIR:-/tmp/qts-static}"
SESSION="qts-static-$$"
PAGE_URL="http://127.0.0.1:${PORT}"
SITE="$OUT_DIR/site"
SERVER_PID=""

cleanup() {
  agent-browser --session "$SESSION" close >/dev/null 2>&1 || true
  [[ -n "$SERVER_PID" ]] && { kill "$SERVER_PID" 2>/dev/null || true; wait "$SERVER_PID" 2>/dev/null || true; }
}
trap cleanup EXIT

fail() { echo "✗ $*" >&2; exit 1; }
ok() { echo "✓ $*"; }
ab() { agent-browser --session "$SESSION" "$@"; }
js() { ab --json eval "$1" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps(d["data"]["result"]) if d.get("success") else sys.exit("eval failed: %s" % d.get("error")))'; }

command -v agent-browser >/dev/null || fail "agent-browser not found: npm i -g agent-browser"

# Backtest card: what the page shows, as JSON.
# Opens «More statistics» (closed when the page opens) to read and photograph it.
# This block, up to the end of check_backtest_card, is the same in tools/smoke_dashboard.sh and
# in tools/smoke_static.sh: tests/test_dashboard_page.py checks that the two copies coincide.
BT_LOOK="$(cat <<'EOF'
(() => {
  const $ = (id) => document.getElementById(id);
  const shown = (id) => !$(id).hidden && $(id).offsetParent !== null;
  const text = (id) => $(id).textContent.trim();
  const details = $("more-stats"), wasOpen = details.open;
  details.open = true;
  const stats = Object.fromEntries([...document.querySelectorAll("#more-stats-body .stat")].map(e =>
    [e.dataset.field, { value: e.querySelector("b").textContent, cls: e.className, text: e.textContent }]));
  // Metrics (also those behind «Show N more metrics») with the comparison with Buy & Hold.
  const tiles = Object.fromEntries([...document.querySelectorAll("#metrics .metric")].map(e => {
    const vs = e.querySelector(".vs");
    return [e.querySelector("small").textContent, { value: e.querySelector("b").textContent, text: e.textContent,
      folded: e.dataset.more === "1", hidden: e.hidden, visible: e.offsetParent !== null,
      badge: vs ? { kind: [...vs.classList].filter(c => c !== "vs").join(" "), text: vs.textContent, color: getComputedStyle(vs).color } : null }]; }));
  // Backtest assumptions: read without opening the box, which stays closed.
  const assumptions = { shown: !$("bt-assumptions").hidden, open: $("bt-assumptions").open,
    fields: Object.fromEntries([...document.querySelectorAll("#bt-assumptions-body [data-field]")].map(e => [e.dataset.field, e.textContent])) };
  const rows = [...document.querySelectorAll("#trades tbody tr")].map(r =>
    ({ open: r.classList.contains("open"), cells: [...r.cells].map(c => c.textContent), tones: [...r.cells].map(c => c.className) }));
  const c = window.Chart && Chart.getChart("chart");
  let chart = null;
  if (c) {
    const ds = c.config.data.datasets[0], tip = c.config.options.plugins.tooltip.callbacks;
    const labels = c.config.data.labels;
    chart = { markers: ds.pointRadius.filter(r => r > 0).length, exit: 0, exitGrey: 0, movingFlat: 0, flat: 0, orders: 0,
              both: ds.pointStyle.filter(x => x === "rectRot").length, stopExits: 0,
              points: labels.length, distinct: new Set(labels).size, first: labels[0], last: labels[labels.length - 1],
              title: tip.title([{ label: labels[0] }]), axis: c.config.options.scales.x.title.display ? c.config.options.scales.x.title.text : "",
              label: tip.label({ dataset: { label: "x" }, parsed: { y: 9589.57 } }), aria: $("chart").getAttribute("aria-label") };
    // One order per tooltip row («Trade: …»): BUY and SELL on the same bar are two rows and one marker.
    for (let i = 0; i < ds.data.length; i++) chart.orders += tip.afterBody([{ dataIndex: i }]).filter(l => l.startsWith("Trade: ")).length;
    for (let i = 1; i < ds.data.length; i++) {
      const lines = tip.afterBody([{ dataIndex: i }]).join(" "), grey = ds.segment.borderColor({ p1DataIndex: i }) !== undefined;
      if (/exit due to (stop loss|take profit|trailing stop)/.test(lines)) chart.stopExits++;
      if (lines.includes("exit")) { chart.exit++; if (grey) chart.exitGrey++; }
      if (grey) chart.flat++;
      if ((grey || lines.includes("in cash")) && ds.data[i] !== ds.data[i - 1]) chart.movingFlat++;
    }
  }
  // Price chart (Lightweight Charts): candles, order marks, drawdown, TradingView logo.
  const pc = typeof priceChart !== "undefined" && priceChart ? priceChart : null;
  let price = null;
  if (pc) {
    const data = pc.candles.data(), pbox = $("price-box");
    price = { candles: data.length, increasing: data.every((x, i) => !i || x.time > data[i - 1].time),
      first: data.length ? data[0].time : null, last: data.length ? data[data.length - 1].time : null,
      markers: pc.markers.markers().length, buys: pc.markers.markers().filter(x => x.shape === "arrowUp").length,
      drawdown: pc.drawdown.data().length, ddMin: Math.min(0, ...pc.drawdown.data().map(x => x.value)), panes: pc.chart.panes().length,
      height: pbox.clientHeight, width: pbox.clientWidth, overflow: pbox.scrollWidth - pbox.clientWidth,
      canvases: [...pbox.querySelectorAll("canvas")].filter(c => c.width > 0 && c.height > 0).length,
      logo: !!pbox.querySelector('a[href*="tradingview.com"]'), rows: document.querySelectorAll("#trades tbody tr[data-trip]").length,
      // Stop and target lines: segments kept by the page and how many the last drawing painted.
      levels: pc.levels ? { trades: pc.levels.trades, stops: pc.levels.stops.length, targets: pc.levels.targets.length,
                            painted: pc.levels.primitive.painted } : null };
  }
  const root = document.documentElement, box = $("trades");
  return { price, priceNote: shown("price-note") ? text("price-note") : "", params: shown("bt-params") ? text("bt-params") : "", mock: shown("bt-mock") ? text("bt-mock") : "",
    mockClass: $("bt-mock").className, assumptions, staticSite: !!window.QTS_STATIC, benchNote: shown("bt-bench-note") ? text("bt-bench-note") : "",
    metricsMore: shown("metrics-more") ? { text: text("metrics-more"), expanded: $("metrics-more").getAttribute("aria-expanded") } : null,
    live: [$("bt-params").getAttribute("aria-live"), $("metrics").getAttribute("aria-live")],
    cardBusy: $("metrics").closest("section").getAttribute("aria-busy"), advancedOpen: $("bt-advanced").open,
    period: shown("bt-period-note") ? text("bt-period-note") : "", execution: shown("bt-execution") ? text("bt-execution") : "",
    stops: shown("bt-stops") ? text("bt-stops") : "",
    pending: shown("bt-pending") ? text("bt-pending") : "", sample: shown("bt-sample") ? text("bt-sample") : "",
    closedAtFirst: !wasOpen, statsShown: $("more-stats-body").offsetParent !== null, stats, tiles,
    rows, heads: [...document.querySelectorAll("#trades thead th")].map(h => h.textContent),
    summary: text("trades-summary"), more: shown("trades-more") ? text("trades-more") : "",
    busy: $("bt-run").getAttribute("aria-disabled") === "true", button: text("bt-run"),
    focusable: [box.tabIndex, $("costs").tabIndex],
    chart, pageOverflow: root.scrollWidth - root.clientWidth, tradesOverflow: box.scrollWidth - box.clientWidth,
    tradesScrolls: getComputedStyle(box).overflowX, card: $("metrics").closest("section").innerText };
})()
EOF
)"
# check_backtest_card <label> <BT_LOOK JSON> <file with the /api/backtest response>
check_backtest_card() {
  python3 - "$2" "$3" <<'EOF' || fail "$1 backtest card different from the data of $3 (on a dashboard with live data a new bar may have arrived between the page and the comparison: retry): $2"
import json, re, sys
g, body = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
m, trips = body["metrics"], body["round_trips"]
it = lambda s: float(s.replace(",", "").replace("+", ""))   # numbers written in English format
# Dates as the page writes them: «2025-03-03» stays as it is, «2026-11-27T13:35:00» (intraday) becomes «2026-11-27 13:35».
when = lambda s: re.sub(r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}).*$", r"\1 \2", s)
intraday = "T" in m["end"]
# Color, sign and words follow the number as shown (rounded), not the raw one:
# here we check that the shown one is the rounding of the data and that the rest follows the shown one.
near = lambda text, value, digits: abs(it(text) - value) <= 0.5 * 10 ** -digits + 1e-9
tone = lambda text: "pos" if it(text) > 0 else "neg" if it(text) < 0 else ""
for word in ("null", "NaN", "undefined", "Infinity", "[object"):
    assert not re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![A-Za-z])", g["card"]), "the card contains «%s»" % word
assert g["pageOverflow"] <= 0, "the page scrolls horizontally by %s px" % g["pageOverflow"]
assert g["tradesScrolls"] == "auto", "the trades table must scroll inside its own box"
assert g["focusable"] == [0, 0], "the scrolling boxes (trades and costs) can be reached with the keyboard"
assert not g["busy"] and g["button"] == "Run backtest", (g["busy"], g["button"])
# Which parameters the numbers refer to: symbol, candles and period of the response, SMA, capital and costs.
p = m["params"]
assert g["params"].startswith("Results for %s · %s candles · period %s · SMA %d/%d · capital " % (
    body["symbol"], body["interval"], body["period"], p["short_window"], p["long_window"])), g["params"]
costs = re.search(r"capital ([\d.,]+) · commission ([\d.,]+) bps · slippage ([\d.,]+) bps(?: · share invested ([\d.,]+)%)?\.$", g["params"])
assert costs and [it(x) for x in costs.groups()[:3]] == [p["initial_capital"], p["fee_bps"], p["slippage_bps"]], g["params"]
# Share invested: written only if it is not 100 and if the backtest does not buy a fixed quantity (event-driven engine).
size = p.get("position_size_pct", 100.0)
fixed = m.get("sizing") == "fixed"
assert (costs.group(4) is None) == (size == 100 or fixed) and (costs.group(4) is None or it(costs.group(4)) == size), (g["params"], size)
# Active stops: the note is there if and only if the API used at least one, with their values.
active = [(k, label) for k, label in (("stop_loss_pct", "stop loss"), ("take_profit_pct", "take profit"), ("trailing_pct", "trailing stop")) if p.get(k) is not None]
assert bool(g["stops"]) == bool(active), (g["stops"], active)
if active:
    assert "In the bot they apply only if set (STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT), from the candle after the purchase." in g["stops"], g["stops"]
    for k, label in active:
        assert re.search(r"%s ([\d.,]+)%%" % label, g["stops"]) and it(re.search(r"%s ([\d.,]+)%%" % label, g["stops"]).group(1)) == p[k], (k, g["stops"])
# The short row is announced, not the metrics; when the computation ends the card is no longer «busy».
assert g["live"] == ["polite", None] and g["cardBusy"] == "false", (g["live"], g["cardBusy"])
# Simulated data: the red warning is there if and only if the source is the mock series (also as a fallback: data_warning).
a = body.get("assumptions")
assert bool(g["mock"]) == (body["data_source"] == "mock" or bool(a and a["data_warning"])), (g["mock"], body["data_source"])
assert "danger" in g["mockClass"].split(), g["mockClass"]
if g["mock"]:
    assert "Simulated data, not market data" in g["mock"], g["mock"]
# Backtest assumptions: box closed, one row per assumption, whole fingerprint.
assert g["assumptions"]["shown"] == bool(a) and not g["assumptions"]["open"], g["assumptions"]
if a:
    f = g["assumptions"]["fields"]
    # (the order of the rows is tested by the page tests: here the JSON arrives with the keys in alphabetical order)
    # Candle quality and indicator warm-up, if the response has them.
    assert set(f) == {"data_source", "period", "data_start", "execution", "fee_bps", "slippage_bps", "sizing", "stops",
                      "annualization", "initial_capital", "engine", "dataset_sha256"} | \
        ({"candle_quality"} if a.get("candle_quality") else set()) | ({"warmup"} if body.get("warmup") else set()) | \
        ({"approvals"} if a.get("approvals") else set()), sorted(f)
    if a.get("candle_quality"):
        q = a["candle_quality"]
        assert ("no problems" in f["candle_quality"]) == (not q["errors"] and not q["warnings"]), f["candle_quality"]
    assert re.fullmatch(r"[0-9a-f]{64}", a["dataset_sha256"]) and re.match(r"[0-9a-f]{64} · [\d.,]+ bars$", f["dataset_sha256"]), f
    # The fingerprint is of the data’s bytes: with real data (snapshot, Yahoo) it is the same in the browser and in the local
    # Python; the mock series generated by Pyodide may differ in the last digit (WebAssembly’s libm).
    if not (g["staticSite"] and a["data_source"] == "mock"):
        assert f["dataset_sha256"].startswith(a["dataset_sha256"]), (f["dataset_sha256"], a["dataset_sha256"])
    assert (a["period_start"], a["period_end"], a["data_start"], a["bars"]) == (m["start"], m["end"], m["data_start"], m["bars"]), a
    assert f["period"].startswith("from %s to %s" % (when(a["period_start"]), when(a["period_end"]))), f["period"]
    assert a["execution"]["mode"] == p["execution"] and a["execution"]["rule"] in f["execution"], f["execution"]
    assert (": simulated data" in f["data_source"]) == a["data_warning"] == (body["data_source"] == "mock"), f["data_source"]
    assert a["annualization"]["bars_per_year"] == m["bars_per_year"] and ("from the market" in f["annualization"]) == (a["annualization"]["method"] == "market"), f
    assert (a["fee_bps"], a["slippage_bps"], a["initial_capital"]) == (p["fee_bps"], p["slippage_bps"], p["initial_capital"]), a
# Comparison with Buy & Hold under each metric: word and color according to the shown number.
bm = body.get("benchmark_metrics")
assert bool(g["benchNote"]) == bool(bm) and (not bm or "over the tested period" in g["benchNote"]), g["benchNote"]
vs = {"Return %": ("total_return_pct", 2, "higher"), "CAGR %": ("cagr_pct", 2, "higher"), "Sharpe": ("sharpe_ratio", 3, "higher"),
      "Annual volatility %": ("annual_volatility_pct", 2, "lower"), "Max DD %": ("max_drawdown_pct", 2, "drawdown")}
if bm:
    assert bm["total_return_pct"] == m["buy_and_hold_return_pct"], (bm, m["buy_and_hold_return_pct"])
for label, tile in g["tiles"].items():
    if not bm or label not in vs:
        assert tile["badge"] is None, (label, tile)
        continue
    field, digits, mode = vs[label]
    mine, ref, b = m[field], bm[field], tile["badge"]
    assert b and "Buy & Hold" in b["text"] and near(re.search(r"\(([-+\d.,]+)\)$", b["text"]).group(1), ref, digits), (label, b, ref)
    if abs(mine - ref) > 10 ** -digits:   # on the edge of rounding the «equal» depends on how one rounds: not judged
        better = abs(mine) < abs(ref) if mode == "drawdown" else mine < ref if mode == "lower" else mine > ref
        assert b["kind"] == ("better" if better else "worse"), (label, b, mine, ref)
    elif round(mine, digits) == round(ref, digits) and mine == ref:
        assert b["kind"] == "equal" and b["text"].startswith("equal to Buy & Hold"), (label, b)
    words = {"better": ("above", "shallower", "lower"), "worse": ("below", "deeper", "higher"), "equal": ("equal",)}[b["kind"]]
    assert b["text"].startswith(words), (label, b)
    assert b["color"] == {"better": "rgb(34, 197, 94)", "worse": "rgb(248, 113, 113)", "equal": "rgb(139, 149, 161)"}[b["kind"]], (label, b)
assert g["tiles"]["Data"]["value"].startswith(body["data_source"]), g["tiles"]["Data"]
assert (" as of " in g["tiles"]["Data"]["value"]) == (body["data_source"] == "snapshot"), g["tiles"]["Data"]
# Evaluated period and warm-up, execution rule and pending order.
# With intraday candles the dates have the time, written readably (never the ISO string),
# and the page says it is UTC: in the note, in the trades columns and in the chart.
utc = " (UTC time)" if intraday else ""
assert g["period"].startswith("Evaluated from %s to %s%s: " % (when(m["start"]), when(m["end"]), utc)), g["period"]
assert ("UTC" in g["card"]) == intraday, "«UTC» is written only with intraday candles"
assert not re.search(r"\dT\d", g["card"]), "an ISO date with the T is left in the card"
if m["warmup_bars"]:
    assert "%d warm-up bar" % m["warmup_bars"] in g["period"].replace(".", "") and "warm-up" in g["period"] and when(m["data_start"]) in g["period"], g["period"]
rule = {"next_open": "orders executed at the open of the bar after the signal (next_open)", "close": "orders executed at the close of the signal bar (close)"}[p["execution"]]
assert rule in g["execution"], g["execution"]
assert (m["pending_order"] or "") in g["pending"] and bool(g["pending"]) == bool(m["pending_order"]), g["pending"]
# Main metrics: «Trade» counts the complete trades (closed and open), like the table.
t = g["tiles"]
assert len(t) == 9, sorted(t)
# First the essentials: four metrics, the other five behind «Show 5 more metrics».
folded = sorted(k for k, v in t.items() if v["folded"])
assert folded == ["Annual volatility %", "CAGR %", "Data", "Sharpe", "Win rate %"], folded
mm = g["metricsMore"]
assert mm and mm["expanded"] in ("true", "false"), mm
opened = mm["expanded"] == "true"
assert mm["text"] == ("Show only the main metrics" if opened else "Show 5 more metrics"), mm
assert all(t[k]["visible"] == opened and t[k]["hidden"] == (not opened) for k in folded), t
assert all(v["visible"] for k, v in t.items() if k not in folded), t
for label, field, digits in (("Return %", "total_return_pct", 2), ("Buy&Hold %", "buy_and_hold_return_pct", 2),
                             ("CAGR %", "cagr_pct", 2), ("Sharpe", "sharpe_ratio", 3), ("Max DD %", "max_drawdown_pct", 2)):
    assert near(t[label]["value"], m[field], digits), (label, t[label], m[field])
assert it(t["Trades"]["value"]) == m["round_trips"] + m["open_trades"] == len(trips), (t["Trades"], len(trips))
# Small sample and confidence intervals.
assert bool(g["sample"]) == bool(m["sample_warning"]), g["sample"]
if m["sample_warning"]:
    assert "small sample" in g["sample"] and "fewer than 30 closed trades (%d)" % m["round_trips"] in g["sample"], g["sample"]
assert ("95% CI" in t["Win rate %"]["text"]) == bool(m.get("win_rate_ci95_pct")), t["Win rate %"]
assert ("95% CI" in g["stats"]["expectancy_pct"]["text"]) == bool(m.get("expectancy_ci95_pct")), g["stats"]["expectancy_pct"]
# More statistics: closed when the page opens, with the API’s fields.
assert g["closedAtFirst"], "«More statistics» must be closed when the page opens"
assert g["statsShown"], "with «More statistics» open, the boxes must be visible"
fields = {"expectancy_pct": 2, "profit_factor": 2, "accuracy_magnitude_pct": 2, "accuracy_frequency_pct": 2,
          "fragility_ratio": 2, "best_trade_pct": 2, "worst_trade_pct": 2, "max_consecutive_wins": 0, "max_consecutive_losses": 0,
          "exposure_pct": 2, "calmar_ratio": 3, "max_drawdown_duration_bars": 0, "num_trades": 0}
# Exit reasons: the box is there if the API gives exit_reasons (with active stops).
reasons_it = {"signal": "signal", "stop_loss": "stop loss", "take_profit": "take profit", "trailing_stop": "trailing stop"}
assert set(g["stats"]) == set(fields) | ({"exit_reasons"} if "exit_reasons" in m else set()), sorted(g["stats"])
if "exit_reasons" in m:
    want = " · ".join("%s %d" % (reasons_it[r], n) for r, n in m["exit_reasons"].items() if n > 0) or "none"
    assert g["stats"]["exit_reasons"]["value"] == want, (g["stats"]["exit_reasons"], m["exit_reasons"])
for field, digits in fields.items():
    value = m[field]
    assert g["stats"][field]["value"] == "—" if value is None else near(g["stats"][field]["value"], value, digits), (field, g["stats"][field], value)
s = g["stats"]["expectancy_pct"]
if m["expectancy_pct"] is not None:
    negative = it(s["value"]) < 0
    assert ("neg" in s["cls"].split()) == negative == s["value"].startswith("-") == ("negative" in s["text"]), s
s = g["stats"]["profit_factor"]
if m["profit_factor"] is not None:
    good = it(s["value"]) >= 1.5
    assert ("pos" in s["cls"].split()) == good == ("≥ 1.5" in s["text"]) and ("below 1" in s["text"]) == (it(s["value"]) < 1), s
# Trades table: most recent first, at most 10 rows, the open trade is recognizable.
zone = " (UTC)" if intraday and trips else ""
assert g["heads"] == ["Entry" + zone, "Exit" + zone, "Bars", "Net %", "P&L", "Commissions", "Status", "Reason"], g["heads"]
assert len(g["rows"]) == min(len(trips), 10), (len(g["rows"]), len(trips))
assert bool(g["more"]) == (len(trips) > 10), g["more"]
for row, trip in zip(g["rows"], reversed(trips)):
    c, is_open = row["cells"], trip["status"] == "open"
    assert c[0] == when(trip["entry_time"]) and it(c[2]) == trip["bars"], (row, trip)
    assert c[1] == ("— (last close)" if is_open else when(trip["exit_time"])), (row, trip)
    assert (re.search(r" \d\d:\d\d$", c[0]) is not None) == intraday, "the time in the trades table only in intraday: %r" % c[0]
    assert near(c[3], trip["net_pct"], 2) and near(c[4], trip["pnl"], 2) and near(c[5], trip["fees"], 2), (row, trip)
    assert row["open"] == is_open and c[6] == ("open" if is_open else "closed"), (row, trip)
    assert c[7] == ("—" if is_open else reasons_it[trip["exit_reason"]]), (row, trip)
    for i in (3, 4):
        assert row["tones"][i] == tone(c[i]) and c[i].startswith("+") == (it(c[i]) > 0), (i, row)
# Chart: one marker per bar with executions and one tooltip row per execution (BUY and
# SELL on the same bar: one diamond, two rows); the exit bar is neither «cash» nor grey,
# and where the chart says cash the equity really is flat. Tooltip with formatted numbers.
c = g["chart"]
if c:
    closed = sum(t["status"] == "closed" for t in trips)
    dates = [t["date"] for t in body["trades"]]
    assert len(body["trades"]) == m["num_trades"], (len(body["trades"]), m["num_trades"])
    assert c["markers"] == len(set(dates)) and c["orders"] == m["num_trades"], (c, m["num_trades"])
    assert c["both"] == sum(dates.count(d) > 1 for d in set(dates)), (c["both"], dates)
    assert c["stopExits"] == sum(t["status"] == "closed" and t["exit_reason"] != "signal" for t in trips), c
    assert c["exit"] == closed and c["exitGrey"] == 0 and c["movingFlat"] == 0, (c, closed)
    assert c["label"] == "x: 9,589.57" and body["symbol"] in c["aria"], c
    # Axis and tooltip: one label per bar, all different (in intraday with the time).
    curve = body["equity_curve"]
    assert c["points"] == c["distinct"] == len(curve), (c["points"], c["distinct"], len(curve))
    assert c["first"] == when(curve[0]["date"]) and c["last"] == when(curve[-1]["date"]), (c["first"], c["last"])
    assert c["first"] in c["aria"] and c["last"] in c["aria"], c["aria"]
    assert c["title"] == c["first"] + (" UTC" if intraday else "") and c["axis"] == ("UTC time" if intraday else ""), (c["title"], c["axis"])
    assert ("(UTC time)" in c["aria"]) == intraday, c["aria"]
# Price chart: one candle per bar of the response, UTC times in seconds strictly
# increasing, one mark per executed order, drawdown in a second box, TradingView logo (license),
# clickable trade rows. Without the library the line under the box says so.
pc = g["price"]
if pc:
    from datetime import datetime, timezone

    def utc(d):
        dt = datetime.fromisoformat(d if "T" in d else d + "T00:00:00")
        return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())

    bars = body["bars"]
    assert pc["candles"] == len(bars) == len(body["equity_curve"]) and pc["increasing"], pc
    assert (pc["first"], pc["last"]) == (utc(bars[0]["date"]), utc(bars[-1]["date"])), (pc, bars[0]["date"], bars[-1]["date"])
    assert pc["markers"] == len(body["trades"]) and pc["buys"] == sum(t["side"] == "BUY" for t in body["trades"]), (pc, len(body["trades"]))
    assert pc["drawdown"] == len(body["equity_curve"]) and pc["panes"] == 2 and pc["ddMin"] <= 0, pc
    assert pc["canvases"] > 0 and pc["height"] >= 300 and pc["width"] > 200 and pc["overflow"] <= 0 and pc["logo"], pc
    assert pc["rows"] == len(g["rows"]), (pc["rows"], len(g["rows"]))
    # Stop and target lines of every trade: as in `trade_levels`, and none without exit levels.
    lv = body.get("trade_levels")
    if lv is None:
        assert pc["levels"] is None, pc["levels"]
    else:
        got = pc["levels"]
        assert got and len(lv) == len(trips) == got["trades"], (got, len(lv), len(trips))
        assert (got["stops"], got["targets"]) == (sum(len(x["stop"]) for x in lv), sum(x["target"] is not None for x in lv)), (got, lv)
        assert got["painted"] > 0 or not got["stops"] + got["targets"], got
else:
    assert g["priceNote"].startswith("Price chart not available: "), g["priceNote"]
EOF
}
! curl -s -o /dev/null --max-time 2 "$PAGE_URL/" || fail "port $PORT is already in use: use PORT=…"

# ------------------------------------------------------------------ Site
rm -rf "$OUT_DIR/state"
mkdir -p "$OUT_DIR/state"
# POSITION_SIZE_PCT=50: «Use the bot configuration» must bring into the form a share different from 100; STOP_LOSS_PCT and
# TAKE_PROFIT_PCT: status.json has strategy_exits, the state row and the button bring them.
for _ in 1 2; do
  DATA_SOURCE=mock LOG_LEVEL=INFO POSITION_SIZE_PCT=50 STOP_LOSS_PCT=5 TAKE_PROFIT_PCT=10 python -m tools.bot_once --state-dir "$OUT_DIR/state" >/dev/null
done
python - "$OUT_DIR/state/data" <<'EOF'
import sys
from tools import data_snapshot
from utils import data_fetcher
# No network: the mock series takes the place of Yahoo, the rest is the real path.
data_fetcher.fetch_yahoo = lambda s, p, i: data_fetcher.generate_mock_ohlcv(s, p, i)
sys.exit(data_snapshot.main(["--out", sys.argv[1], "--symbols", "SPY"]))
EOF
# The curve of the two cycles is kept: the test (marks and last equity) runs on it in the browser.
cp "$OUT_DIR/state/equity.csv" "$OUT_DIR/equity-two-cycles.csv"
# State/equity.csv with the rows of the «gap» and «mock» cases of the shared fixture, in place of the two rows of
# bot_once: more months, one after a pause and one with simulated cycles, for the «Bot months» without a server (check_relative_and_months_static).
# The «mock» rows go one year ahead: after those of «gap» (same months) and with a pause in between.
python - "$OUT_DIR/state/equity.csv" <<'EOF'
import csv, json, sys
from tools.bot_once import EQUITY_FIELDS
cases = {c["name"]: c for c in json.load(open("tests/fixtures/bot_months.json", encoding="utf-8"))}
later = lambda r: {**r, "timestamp": str(int(r["timestamp"][:4]) + 1) + r["timestamp"][4:]}
rows = cases["gap"]["rows"] + [later(r) for r in cases["mock"]["rows"]]
# Two orders for the markers of the equity curve (the months rule ignores `action`).
rows = [{**r, "action": {1: "BUY", 3: "SELL"}.get(i, "HOLD")} for i, r in enumerate(rows)]
with open(sys.argv[1], "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=EQUITY_FIELDS, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in EQUITY_FIELDS})
EOF
# The Pyodide version lives only in tools/build_static_site.py (PYODIDE_URL).
PYODIDE_URL="$(python -c 'from tools.build_static_site import PYODIDE_URL; print(PYODIDE_URL)')"
[[ -n "${PYODIDE_DIR:-}" ]] && PYODIDE_URL="$PAGE_URL/pyodide/"
python -m tools.build_static_site --out "$SITE" --state "$OUT_DIR/state" --data "$OUT_DIR/state/data" \
  --actions-url "https://github.com/lorenzomp7/QuantTradingSystem/actions/workflows/pages.yml" \
  --pyodide-url "$PYODIDE_URL" >/dev/null
cp "$OUT_DIR/equity-two-cycles.csv" "$SITE/state/"
if [[ -n "${PYODIDE_DIR:-}" ]]; then
  [[ -f "$PYODIDE_DIR/pyodide.js" ]] || fail "PYODIDE_DIR without pyodide.js: $PYODIDE_DIR"
  ln -s "$(cd "$PYODIDE_DIR" && pwd)" "$SITE/pyodide"
fi
if [[ -n "${CHARTJS_FILE:-}" ]]; then
  [[ -f "$CHARTJS_FILE" ]] || fail "CHARTJS_FILE not found: $CHARTJS_FILE"
  cp "$CHARTJS_FILE" "$SITE/chart.umd.js"
fi
if [[ -n "${LWC_FILE:-}" ]]; then
  [[ -f "$LWC_FILE" ]] || fail "LWC_FILE not found: $LWC_FILE"
  cp "$LWC_FILE" "$SITE/lwc.js"
  { cat "$LWC_FILE"; echo "/* altered copy */"; } > "$SITE/lwc-altered.js"
fi
STUDY_LOOK='(() => { const look = (id) => { const b = document.getElementById(id + "-body");
    return { table: !!b.querySelector("table"), busy: document.getElementById(id).getAttribute("aria-busy") === "true", text: b.textContent,
             rows: b.querySelectorAll("tbody tr").length }; };
  return { q: studyQuery ? studyQuery.toString() : "", ho: look("study-holdout"), mc: look("study-mc"), sig: look("study-signal"),
           s503: window.__s503 || 0, method: document.getElementById("mc-method").value,
           horizons: document.getElementById("sig-horizons").value }; })()'
# Local copies of the libraries that the CDN did not give (network closed), with the integrity of the page's tag.
# load_local_libs [redo]: with «redo» it also redraws the backtest.
load_local_libs() {
  js "(async () => {
    const want = [['Chart', 'chart.js@', '${CHARTJS_FILE:+chart.umd.js}'], ['LightweightCharts', 'lightweight-charts@', '${LWC_FILE:+lwc.js}']];
    const loaded = [];
    for (const [name, pkg, url] of want) {
      if (!url || window[name]) continue;
      const tag = document.querySelector('script[src*=\"/npm/' + pkg + '\"]');
      await new Promise((res, rej) => { const s = document.createElement('script');
        s.integrity = tag.integrity; s.crossOrigin = 'anonymous'; s.src = url;
        s.onload = () => res(true); s.onerror = () => rej('local copy of ' + name + ' rejected or missing');
        document.head.appendChild(s); });
      loaded.push(name);
    }
    if (loaded.length && '${1:-}' === 'rerun') await backtest();
    return loaded;
  })()"
}
# Exchange calendars: the module is in the site, so the candle quality uses them in the browser too.
python3 -c 'import json,sys; m=json.load(open(sys.argv[1])); assert "utils/market_calendar.py" in m["files"], m["files"]' "$SITE/py/manifest.json" \
  || fail "py/manifest.json without utils/market_calendar.py (exchange calendars)"
ok "static site in $SITE (Pyodide: $PYODIDE_URL)"

# Expected numbers: the same module run by the local Python on the same snapshot.
EXPECTED="$(python - "$OUT_DIR/state/data/SPY.csv" "$OUT_DIR/backtest.json" <<'EOF'
import json, sys
from pathlib import Path
from web import static_api
# What the page asks for on opening: SPY, daily candles, 2 years, with all the form's parameters.
p = {"symbol": "SPY", "interval": "1d", "period": "2y", "short_window": "20", "long_window": "50",
     "initial_capital": "10000", "fee_bps": "5", "slippage_bps": "0", "execution": "next_open", "position_size_pct": "100"}
csv = Path(sys.argv[1]).read_text(encoding="utf-8")
bt, co = static_api.backtest(p, csv), static_api.costs(p, csv)
Path(sys.argv[2]).write_text(json.dumps(bt), encoding="utf-8")   # for the comparison with the backtest card
print(json.dumps({"ret": bt["metrics"]["total_return_pct"],
                  "trades": bt["metrics"]["round_trips"] + bt["metrics"]["open_trades"],   # «Trades»: complete trades, closed and open
                  "points": len(bt["equity_curve"]), "cells": len(co["rows"])}))
EOF
)"

python -m http.server "$PORT" --bind 127.0.0.1 --directory "$SITE" >"$OUT_DIR/http.log" 2>&1 &
SERVER_PID=$!
for _ in $(seq 1 20); do curl -fs -o /dev/null "$PAGE_URL/" && break; sleep 0.25; done
curl -fs -o /dev/null "$PAGE_URL/" || fail "the site's server does not answer (log: $OUT_DIR/http.log)"

# Backtest history in the browser: two backtests with different SMAs requested as from the button (only
# those are saved), box open, the two most recent runs ticked; saved in localStorage, side-by-side comparison with the
# first column and the group names fixed, chart with one line per run and the Buy & Hold, page that does not scroll sideways, full-width buttons below 480 px. In the second window
# the history is still there (the page was reopened). At the end it removes the ticks, closes the box and redoes the backtest
# with SMA 20. This block, up to the end of check_history, is the same in tools/smoke_dashboard.sh and in
# tools/smoke_static.sh: tests/test_dashboard_page.py checks that the two copies coincide.
HISTORY_LOOK='(async () => {
  const set = (id, v) => { const e = document.getElementById(id); e.value = v; e.dispatchEvent(new Event("change", { bubbles: true })); };
  const stored = () => { try { const v = JSON.parse(localStorage.getItem("qts_backtest_history_v1")); return Array.isArray(v) ? v.length : -1; } catch (e) { return -1; } };
  const before = stored();
  set("bt-short", "12"); await backtest(true);
  set("bt-short", "15"); await backtest(true);
  const box = document.getElementById("history-box"); box.open = true;
  for (let k = 0; k < 2; k++) { const b = document.querySelectorAll("#history-table input[data-hid]")[k]; if (b && !b.checked) b.click(); }
  await new Promise(r => setTimeout(r, 400));
  const cmp = document.getElementById("history-cmp"), canvas = document.getElementById("history-chart");
  const ch = window.Chart && Chart.getChart ? Chart.getChart(canvas) : null;
  const hint = cmp.querySelector(".scroll-hint"), rowHead = cmp.querySelector("tbody th[scope=row]"), grp = cmp.querySelector("tr.grp th");
  const out = { before, after: stored(), rows: document.querySelectorAll("#history-table tbody tr").length,
    shown: !document.getElementById("history-compare").hidden, heads: [...cmp.querySelectorAll("thead th")].map(t => t.textContent),
    lib: !!window.Chart, lines: ch ? ch.data.datasets.length : 0, spanGaps: ch ? ch.data.datasets.every(d => d.spanGaps === true) : null,
    height: canvas.clientHeight, aria: canvas.getAttribute("aria-label"), chartNote: document.getElementById("history-chart-note").textContent,
    note: document.getElementById("history-note").textContent, scrollWidth: document.documentElement.scrollWidth, innerWidth,
    buttons: [...document.querySelectorAll("#history-actions button")].map(b => Math.round(b.getBoundingClientRect().width)),
    actions: Math.round(document.getElementById("history-actions").getBoundingClientRect().width),
    hint: hint ? getComputedStyle(hint).display : null, sticky: rowHead ? getComputedStyle(rowHead).position : null,
    grpSticky: grp ? getComputedStyle(grp).position : null };
  for (let k = 0; k < 10; k++) { const c = document.querySelector("#history-table input[data-hid]:checked"); if (!c) break; c.click(); }
  box.open = false;
  set("bt-short", "20"); await backtest(true);
  return out;
})()'
check_history() {   # check_history <label> <window width> <1 if it is the second window>
  local label="$1" width="$2" again="$3" got
  got="$(AGENT_BROWSER_DEFAULT_TIMEOUT=180000 js "$HISTORY_LOOK")" || fail "$label backtest history: test not run"
  python3 - "$got" "$width" "$again" "${ALLOW_NO_CHARTJS:-0}" <<'EOF' || fail "$label backtest history: $got"
import json, sys
g, wide, again, allow = json.loads(sys.argv[1]), int(sys.argv[2]) >= 600, sys.argv[3] == "1", sys.argv[4] == "1"
assert g["after"] >= 2 and g["rows"] == g["after"], "runs saved in localStorage and shown: %s" % g
assert not again or g["before"] >= 2, "with the page reopened the history must still be there: %s" % g
assert g["note"] == "", g["note"]
assert g["shown"] and len(g["heads"]) == 3, g["heads"]
assert g["heads"][1].startswith("Run 1") and "SMA 15/50" in g["heads"][1] and "SMA 12/50" in g["heads"][2], g["heads"]
if g["lib"]:
    assert g["lines"] >= 3 and g["spanGaps"] and g["height"] >= 200 and "Run 1" in g["aria"], g
elif not allow:
    sys.exit("Chart.js not loaded from the CDN (ALLOW_NO_CHARTJS=1 or CHARTJS_FILE=…)")
else:
    assert g["chartNote"].startswith("Comparison chart not available"), g
assert g["scrollWidth"] <= g["innerWidth"], "the page scrolls sideways: %s" % g
assert g["sticky"] == g["grpSticky"] == "sticky" and g["hint"] == ("none" if wide else "block"), g
if int(sys.argv[2]) <= 480:
    assert g["buttons"] and all(b >= g["actions"] - 2 for b in g["buttons"]), "full-width buttons: %s" % g
print("%d runs in the browser, comparison of 2 with %d lines in the chart, the page does not scroll sideways" % (g["after"], g["lines"]))
EOF
  ok "$label backtest history: $(python3 -c 'import json,sys; g=json.loads(sys.argv[1]); print("%d runs saved, 2 compared, %d lines, width %d of %d px" % (g["after"], g["lines"], g["scrollWidth"], g["innerWidth"]))' "$got")"
}
# Repeatable data: «Redo with the same data» from the backtest assumptions and «Redo» on the
# most recent history run redo the backtest with dataset=<fingerprint> (in lastBq) and give the same metrics; an invented
# fingerprint gives the 404 of the server (or of Python in the browser) with «Redo with today’s data», which redoes the backtest without a fingerprint.
# In the assumptions SPY’s candle quality uses the NYSE/Nasdaq calendar. The 404 text stays
# in SAME_DATA_GOT for whoever compares it with the API. This block, up to the end of check_same_data, is the same in
# tools/smoke_dashboard.sh and in tools/smoke_static.sh: tests/test_dashboard_page.py checks that the two copies coincide.
SAME_DATA_LOOK='(async () => {
  const until = async (f) => { for (let i = 0; i < 1200 && !f(); i++) await new Promise(r => setTimeout(r, 100)); return f(); };
  const metrics = () => [...document.querySelectorAll("#metrics .metric")].map(e => e.textContent).join("|");
  const asked = () => (lastBq ? lastBq.get("dataset") : null);
  const quality = () => { const q = document.querySelector("#bt-assumptions-body [data-field=candle_quality]"); return q ? q.textContent : ""; };
  await backtest(true);
  const first = { metrics: metrics(), sha: lastMetricsBody && lastMetricsBody.assumptions ? lastMetricsBody.assumptions.dataset_sha256 : null, quality: quality() };
  const box = document.getElementById("bt-assumptions"), same = document.getElementById("bt-same");
  box.open = true;
  const sameShown = !same.hidden && same.getBoundingClientRect().width > 0;
  same.click(); await until(() => !btBusy);
  const viaSame = { metrics: metrics(), dataset: asked(), params: document.getElementById("bt-params").textContent };
  box.open = false;
  const hist = document.getElementById("history-box"); hist.open = true;
  const redo = document.querySelector("#history-table button[data-redo]");
  if (redo) { redo.click(); await until(() => !btBusy); }
  const viaHistory = { found: !!redo, metrics: metrics(), dataset: asked() };
  hist.open = false;
  nextDataset = "0".repeat(64); await backtest(true);
  const today = document.getElementById("bt-today");
  const gone = { text: document.getElementById("bt-params").textContent, today: !today.hidden };
  today.click(); await until(() => !btBusy);
  return { first, sameShown, viaSame, viaHistory, gone, after: { metrics: metrics(), dataset: asked() },
           scrollWidth: document.documentElement.scrollWidth, innerWidth };
})()'
SAME_DATA_GOT=""
check_same_data() {   # check_same_data <label>
  local label="$1" got
  got="$(AGENT_BROWSER_DEFAULT_TIMEOUT=240000 js "$SAME_DATA_LOOK")" || fail "$label repeatable data: test not run"
  SAME_DATA_GOT="$got"
  python3 - "$got" <<'EOF' || fail "$label repeatable data: $got"
import json, re, sys
g = json.loads(sys.argv[1])
f = g["first"]
assert re.fullmatch(r"[0-9a-f]{64}", f["sha"] or ""), f
assert "calendar NYSE/Nasdaq" in f["quality"], "candle quality without the calendar: %r" % f["quality"]
assert g["sameShown"], "«Redo with the same data» is not visible in the open assumptions"
assert g["viaSame"]["dataset"] == f["sha"] and g["viaSame"]["metrics"] == f["metrics"], g["viaSame"]
assert ("Same data as the chosen run (fingerprint %s)." % f["sha"][:8]) in g["viaSame"]["params"], g["viaSame"]["params"]
assert g["viaHistory"]["found"] and g["viaHistory"]["dataset"] == f["sha"] and g["viaHistory"]["metrics"] == f["metrics"], g["viaHistory"]
t = g["gone"]["text"]
assert t.startswith("Error: Data with fingerprint 000000000000… not available for SPY 1d 2y: "), t
assert t.endswith("Re-run the backtest without dataset to use today's data.") and g["gone"]["today"], g["gone"]
assert g["after"]["dataset"] is None and g["after"]["metrics"] == f["metrics"], g["after"]
assert g["scrollWidth"] <= g["innerWidth"], "the page scrolls sideways: %s" % g
EOF
  ok "$label repeatable data: «Redo with the same data» and «Redo» from the history (dataset=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["first"]["sha"][:12])' "$got")…) give the same metrics; invented fingerprint: 404 and «Redo with today's data»; NYSE/Nasdaq calendar"
}

# ------------------------------------------------------------- Browser
# Without a server the technical consensus has only the daily one: 15m and 1h say «only with the server»; the
# daily one is computed by itself when Python is already there (after the opening backtest), so the «Compute the daily consensus
# (loads Python)» button (#rating-load) disappears, and the result is the local Python's on the same snapshot
# (web/static_api.rating with the same time and fetched_at = the snapshot's updated_at). The classic pivots after the backtest: 7 lines with the local Python's prices.
check_rating_and_sizing_static() {   # check_rating_and_sizing_static <label>
  local label="$1" rating
  AGENT_BROWSER_DEFAULT_TIMEOUT=60000 ab wait --fn '[...document.querySelectorAll("#rating-badges li")].some(li => /^1d · /.test(li.textContent.trim()) && !/to be computed/.test(li.textContent))
    && (!window.LightweightCharts || !!(priceChart && priceChart.pivotLines && priceChart.pivotLines.length === 7))' >/dev/null \
    || fail "$label daily consensus not computed in the browser: $(ab get text '#rating-card' 2>/dev/null)"
  rating="$(js '({ badges: [...document.querySelectorAll("#rating-badges li")].map(li => li.textContent.trim()),
    load: document.getElementById("rating-load").hidden, evaluated: ratingBody && ratingBody.evaluated_at,
    pivots: window.LightweightCharts && priceChart && priceChart.pivotLines ? priceChart.pivotLines.map(l => l.options().price) : null,
    legend: document.getElementById("price-pivots-note").textContent, choice: document.getElementById("price-pivots").value,
    overflow: document.documentElement.scrollWidth - innerWidth })')"
  python - "$rating" "$OUT_DIR/state/data/SPY.csv" "${ALLOW_NO_LWC:-0}" "$SITE/data/index.json" <<'PYEOF' || fail "$label technical consensus or pivots different from the local Python: $rating"
import json, sys
from pathlib import Path
import pandas as pd
from web import static_api
u, csv, allow = json.loads(sys.argv[1]), Path(sys.argv[2]).read_text(encoding="utf-8"), sys.argv[3] == "1"
# Like the page: the snapshot's time (data/index.json → updated_at) as the download time.
fetched = json.load(open(sys.argv[4]))["symbols"]["SPY"].get("updated_at")
local = static_api.rating({"symbol": "SPY"}, csv, now=pd.Timestamp(u["evaluated"]), fetched_at=fetched)
d = local["timeframes"]["1d"]
want = ["15m · only with the server", "1h · only with the server", "1d · " + (d["label_text"] if d.get("label") else "insufficient data")]
assert u["badges"] == want, (u["badges"], want)
assert u["load"] is True, "the «Compute the daily consensus» button remains after the computation"
assert u["overflow"] <= 0, u["overflow"]
if u["pivots"] is not None:
    c = local["pivots"]["classic"]
    # Lightweight Charts may change the last digit of the line's price: compared within 1e-12 relative.
    want = [c[k] for k in ("R3", "R2", "R1", "P", "S1", "S2", "S3")]
    assert len(u["pivots"]) == 7 and all(abs(a - b) <= 1e-12 * max(1.0, abs(b)) for a, b in zip(u["pivots"], want)), (u["pivots"], c)
    assert u["choice"] == "classic" and u["legend"].startswith("Classic pivots from the daily candle of "), u
elif not allow:
    sys.exit("pivots not drawn (Lightweight Charts missing?)")
PYEOF
  ok "$label technical consensus without a server: $(python3 -c 'import json,sys; print(" | ".join(json.loads(sys.argv[1])["badges"]))' "$rating"); pivots equal to the local Python"
}

# The strategy catalog comes from Python in the browser after
# the opening backtest and is equal to the local Python's web/static_api.strategies(); RSI/MACD backtest in the browser (pandas 3)
# equal to the local Python (pandas 2) within 1e-9 relative; training/test and grid blocked with RSI; 5m lens with take profit and
# stop: the reason of the «Lens» row is the local Python's (non-market data, like the mock API); «Strategy exits»
# row from state/status.json; no sideways scrolling. At the end the form goes back to the moving averages.
STRATEGIES_STATIC_LOOK="$(cat <<'EOF'
(async () => {
  const $ = (id) => document.getElementById(id);
  const set = (id, v, ev = "change") => { const e = $(id); e.value = v; e.dispatchEvent(new Event(ev, { bubbles: true })); };
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const out = {};
  try {
    for (let i = 0; i < 600 && strategyState !== "ok" && strategyState !== "missing" && strategyState !== "error"; i++) await sleep(200);
    out.state = strategyState;
    const raw = await staticGet("/api/strategies", new URLSearchParams());
    out.catalog = raw.body;
    out.menu = [...$("bt-strategy").options].map(o => [o.value, o.textContent]);
    set("bt-strategy", "rsi_macd_fuzzy");
    $("bt-strategy-more").open = true;
    out.overflowFields = document.documentElement.scrollWidth - innerWidth;
    await backtest(true);
    const m = lastMetricsBody ? lastMetricsBody.metrics : {};
    out.rsi = { q: lastBq ? lastBq.toString() : "", ret: m.total_return_pct, sharpe: m.sharpe_ratio, cagr: m.cagr_pct, dd: m.max_drawdown_pct,
                trades: m.num_trades, strategy: m.strategy, error: $("bt-params").className.includes("error") ? $("bt-params").textContent : "" };
    out.locks = ["holdout", "grid", "mc"].map(s => $(`study-${s}-summary`).getAttribute("aria-disabled"));
    $("bt-advanced").open = true;
    set("bt-target", "10", "input"); set("bt-stop", "5", "input"); set("bt-lens", "5m");
    await backtest(true);
    out.lens = { q: lastBq ? lastBq.toString() : "", row: ($("bt-assumptions-body").querySelector("[data-field=lens]") || {}).textContent || null };
    const rows = [...$("status").querySelectorAll("span")], kv = {};
    for (let i = 0; i + 1 < rows.length; i += 2) kv[rows[i].textContent] = rows[i + 1].textContent;
    out.status = { strategy: kv["Strategy"] ?? null, exits: kv["Strategy exits"] ?? null,
                   want: lastStatus && "strategy_exits" in lastStatus ? exitsText(lastStatus.strategy_exits) : null };
    out.overflow = Math.max(out.overflowFields, document.documentElement.scrollWidth - innerWidth);
  } finally {
    set("bt-strategy", "moving_average_crossover"); $("bt-strategy-more").open = false;
    set("bt-target", "", "input"); set("bt-stop", "", "input"); set("bt-lens", "off"); $("bt-advanced").open = false;
    await backtest();
  }
  return out;
})()
EOF
)"
check_strategies_static() {   # check_strategies_static <label>
  local label="$1" got
  got="$(AGENT_BROWSER_DEFAULT_TIMEOUT=240000 js "$STRATEGIES_STATIC_LOOK")" || fail "$label strategies without a server: test not run"
  python - "$got" "$OUT_DIR/state/data/SPY.csv" "$SITE/state/status.json" <<'PYEOF' || fail "$label strategies without a server different from the local Python: $got"
import json, sys, urllib.parse as up
from pathlib import Path
from web import static_api
g, csv, st = json.loads(sys.argv[1]), Path(sys.argv[2]).read_text(encoding="utf-8"), json.load(open(sys.argv[3]))
local = static_api.strategies()
assert g["state"] == "ok" and g["catalog"] == json.loads(json.dumps(local)), (g["state"], g["catalog"], local)
assert g["menu"] == [[s["name"], s["label"]] for s in local["strategies"]], g["menu"]
assert not g["rsi"]["error"], g["rsi"]["error"]
q = dict(up.parse_qsl(g["rsi"]["q"], keep_blank_values=True))
assert q["strategy"] == "rsi_macd_fuzzy" and "short_window" not in q, q
m = static_api.backtest(q, csv)["metrics"]
close = lambda a, b: a == b or (a is not None and b is not None and abs(a - b) <= 1e-9 * max(1.0, abs(b)))
for k, key in (("ret", "total_return_pct"), ("sharpe", "sharpe_ratio"), ("cagr", "cagr_pct"), ("dd", "max_drawdown_pct")):
    assert close(g["rsi"][k], m[key]), (k, g["rsi"][k], m[key])
assert g["rsi"]["trades"] == m["num_trades"] and g["rsi"]["strategy"] == m["strategy"] == "rsi_macd_fuzzy", (g["rsi"], m["num_trades"])
assert g["locks"] == ["true", "true", None], g["locks"]
lq = dict(up.parse_qsl(g["lens"]["q"], keep_blank_values=True))
assert lq.get("lens") == "5m" and lq.get("take_profit_pct") == "10" and lq.get("stop_loss_pct") == "5", lq
lens = static_api.backtest(lq, csv)["assumptions"]["lens"]
assert not lens["used"] and g["lens"]["row"] == lens["reason"], (g["lens"], lens)
assert lens["reason"].startswith("Lens not used: the 5m candles are not market data"), lens
if "strategy_exits" in st:
    assert g["status"]["exits"] and g["status"]["exits"] == g["status"]["want"], g["status"]
    if st["strategy_exits"] is not None:
        assert g["status"]["exits"].startswith("stop 5% · target 10% · trailing off"), g["status"]
assert g["status"]["strategy"].startswith("Moving-average crossover (SMA) · SMA "), g["status"]
assert g["overflow"] <= 0, "the page scrolls sideways: %s" % g["overflow"]
PYEOF
  ok "$label strategies without a server: catalog from Python equal to the local one, RSI return $(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["rsi"]["ret"])' "$got")% as pandas 2, lens «$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["lens"]["row"])' "$got")», MA studies locked, exits «$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["status"]["exits"])' "$got")»"
}

# Relative metrics and months without a server. Bot months: state/equity.csv has the rows of the «gap» and
# «mock» cases of the shared fixture (written before the site is built): #boteq-months = core.bot_months.bot_monthly on the
# same rows read as the page reads them (same months, flags and averages). Backtest in the browser (pandas 3 in Pyodide) = local
# Python (pandas 2) in the three new keys, and the page shows those values. 390 px without sideways scrolling.
RELATIVE_STATIC_LOOK="$(cat <<'EOF'
(async () => {
  const $ = (id) => document.getElementById(id), wait = (ms) => new Promise(r => setTimeout(r, ms));
  const until = async (f, ms = 30000) => { const end = Date.now() + ms; while (Date.now() < end) { if (f()) return true; await wait(100); } return false; };
  await backtest();
  const q = formQuery(), r = await apiGet("/api/backtest", q);
  $("more-stats").open = true;
  const out = { q: q.toString(), ok: r.ok,
    keys: r.ok ? { relative_metrics: r.body.relative_metrics, risk_profile: r.body.risk_profile, monthly_summary: r.body.monthly_summary } : r.body,
    tiles: Object.fromEntries([...document.querySelectorAll("#more-stats-relative-body [data-field]")].map(e => [e.dataset.field, e.querySelector("b").textContent])),
    btRisk: $("bt-risk").hidden ? null : $("bt-risk").textContent, rules: $("more-stats-risk-rules").textContent,
    chart: { bars: document.querySelectorAll("#monthly-chart .mb-bar").length,
      partial: [...new Set([...document.querySelectorAll('#monthly-chart .mb-bar[data-partial="1"]')].map(e => e.dataset.month))],
      mean: ($("monthly-chart").querySelector('.mb-mean-label[data-series="s"]') || {}).textContent || null } };
  $("more-stats").open = false;
  const box = $("boteq-box");
  if (!box.open) { box.open = true; await wait(50); }
  loadBotEquity();
  await until(() => !boteqPending && !botMonthsPending && ($("boteq-months-body").dataset.loaded === "1" || /Months not available/.test($("boteq-months-note").textContent)));
  out.bot = { loaded: $("boteq-months-body").dataset.loaded === "1", note: $("boteq-months-note").textContent,
    sim: !!document.querySelector("#boteq-months-body .badge.danger"),
    rows: [...document.querySelectorAll("#boteq-months-table tbody tr")].map(r => [...r.querySelectorAll("th, td")].map(c => c.textContent)),
    kv: [...document.querySelectorAll("#boteq-months-body .kv span")].map(e => e.textContent),
    bars: document.querySelectorAll("#boteq-months-chart .mb-bar").length,
    mean: ($("boteq-months-chart") && $("boteq-months-chart").querySelector('.mb-mean-label[data-series="s"]') || {}).textContent || null };
  out.marks = [...document.querySelectorAll("#boteq .boteq-mark")].map(e => [Number(e.dataset.i), e.dataset.side]);
  out.overflow = document.documentElement.scrollWidth - innerWidth;
  return out;
})()
EOF
)"
# The curve of the two cycles of bot_once (kept before the fixture took its place), drawn by the page's own
# functions: two points, the last one equal to the account of status.json, and the markers of the BUY/SELL rows. The
# marks must sit on the points of the line.
EQUITY_TWO_LOOK="$(cat <<'EOF'
(async () => {
  const rows = parseEquityCsv(await (await siteFile("state/equity-two-cycles.csv")).text());
  const status = await (await siteFile("state/status.json")).json(), box = document.getElementById("boteq");
  drawBotEquity({ symbol: status.symbol, initial_capital: null, source: "equity.csv", rows });
  const plot = box.querySelector(".boteq-plot").getBoundingClientRect();
  const points = box.querySelector("polyline").getAttribute("points").split(" ").map(p => p.split(",").map(Number));
  const marks = [...box.querySelectorAll(".boteq-mark")];
  const off = marks.map(e => { const r = e.getBoundingClientRect(), p = points[Number(e.dataset.i)];
    return Math.max(Math.abs(r.x + r.width / 2 - plot.x - p[0] / 600 * plot.width), Math.abs(r.y + r.height / 2 - plot.y - p[1] / 160 * plot.height)); });
  return { rows: rows.length, actions: rows.map(r => r.action), points: points.length, last: equityView(rows).last, equity: status.account.equity,
    marks: marks.map(e => [Number(e.dataset.i), e.dataset.side]), off };
})()
EOF
)"
check_equity_marks_static() {   # check_equity_marks_static <label> <RELATIVE_STATIC_LOOK JSON>
  python3 - "$2" "$SITE/state/equity.csv" <<'PYEOF' || fail "$1 order markers on the fixture curve different from its BUY and SELL rows: $2"
import csv, json, sys
def valid(r):
    try:
        return float(r["price"]) > 0 and r["equity"] != ""
    except ValueError:
        return False
rows = [r for r in csv.DictReader(open(sys.argv[2], encoding="utf-8")) if valid(r)]
want = [[i, r["action"]] for i, r in enumerate(rows) if r["action"] in ("BUY", "SELL")]
got = json.loads(sys.argv[1])["marks"]
assert [w[1] for w in want] == ["BUY", "SELL"] and got == want, (got, want)
PYEOF
  local two
  two="$(js "$EQUITY_TWO_LOOK")" || fail "$1 two-cycle equity curve not drawn"
  python3 - "$two" <<'PYEOF' || fail "$1 two-cycle equity curve: $two"
import json, sys
u = json.loads(sys.argv[1])
assert u["rows"] == u["points"] == 2 and u["last"] == u["equity"], u
assert u["marks"] == [[i, a] for i, a in enumerate(u["actions"]) if a in ("BUY", "SELL")] and all(d <= 1 for d in u["off"]), u
PYEOF
  ok "$1 bot equity markers: BUY and SELL of the fixture; two cycles: two points, last equity as status.json, markers $(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["marks"])' "$two")"
}
check_relative_and_months_static() {   # check_relative_and_months_static <label>
  local label="$1" got
  got="$(AGENT_BROWSER_DEFAULT_TIMEOUT=240000 js "$RELATIVE_STATIC_LOOK")" || fail "$label relative metrics and months without a server: test not run"
  python - "$got" "$OUT_DIR/state/data/SPY.csv" "$SITE/state/equity.csv" <<'PYEOF' || fail "$label relative metrics and months without a server different from the local Python: $got"
import csv, json, math, sys, urllib.parse as up
from pathlib import Path
from core.bot_months import bot_monthly, BOT_MONTHS_RULE
from web import static_api

def it(v, d=2, sign=False):
    if v is None:
        return "—"
    r = float(f"{v:.{d}f}")
    s = f"{abs(r):,.{d}f}"
    return ("+" if sign and r > 0 else "-" if r < 0 else "") + s

def norm(x):   # JSON passed by the browser: 1.0 arrives as 1
    if isinstance(x, bool) or x is None or isinstance(x, str):
        return x
    if isinstance(x, (int, float)):
        return float(x)
    return [norm(v) for v in x] if isinstance(x, list) else {k: norm(v) for k, v in x.items()}

g, data = json.loads(sys.argv[1]), Path(sys.argv[2]).read_text(encoding="utf-8")
assert g["ok"], g["keys"]
q = dict(up.parse_qsl(g["q"], keep_blank_values=True))
local = static_api.backtest(q, data)
def same(a, b):   # equal to 10 significant digits: in Pyodide monthly_summary (like monthly_returns) may differ by ~1e-14
    if isinstance(a, float) and isinstance(b, float):
        return a == b or abs(a - b) <= 1e-10 * max(abs(a), abs(b))
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    return a == b
for k in ("relative_metrics", "risk_profile", "monthly_summary"):
    assert same(norm(g["keys"][k]), norm(json.loads(json.dumps(local[k])))), (k, g["keys"][k], local[k])
rel, risk, summ = local["relative_metrics"], local["risk_profile"], local["monthly_summary"]
assert g["tiles"] == {"beta": it(rel["beta"], 4), "alpha_annual_pct": it(rel["alpha_annual_pct"], 2, True),
                      "correlation": it(rel["correlation"], 4), "tracking_error_pct": it(rel["tracking_error_pct"], 2),
                      "information_ratio": it(rel["information_ratio"], 3, True)}, (g["tiles"], rel)
word = lambda p: p["level"] or "unclassified"
assert g["btRisk"] == "Risk profile: %s · Buy & Hold: %s · recovery from the worst drawdown: %s" % (
    word(risk["strategy"]), word(risk["benchmark"]), risk["strategy"]["recovery"] or "unclassified"), g["btRisk"]
assert g["rules"] == risk["rules"], g["rules"]
assert g["chart"]["bars"] == 2 * len(local["monthly_returns"]) and g["chart"]["partial"] == summ["partial_months"], g["chart"]
assert g["chart"]["mean"] == ("whole-month average " + it(summ["mean_full_pct"], 2, True) + "%" if summ["mean_full_pct"] is not None else None)
# Bot months: the rows of state/equity.csv read as parseEquityCsv (finite numbers or None), then the server's function.
def num(x):
    try:
        v = float(x)
    except ValueError:
        return None
    return v if math.isfinite(v) else None
with open(sys.argv[3], newline="", encoding="utf-8") as f:
    rows = [{k: (None if (v or "").strip() == "" else num(v.strip()) if k in ("price", "equity", "cash", "position") else v.strip())
             for k, v in r.items()} for r in csv.DictReader(f)]
want = bot_monthly(rows)
b = g["bot"]
assert b["loaded"] and b["note"].startswith(BOT_MONTHS_RULE) and "Source: from state/equity.csv, all rows." in b["note"], b["note"]
def tags(m):
    t = ["partial: after a pause" if m["gap_before"] else "partial" if m["partial"] else "",
         ("simulated data (%s %s)" % (it(m["mock_cycles"], 0), "cycle" if m["mock_cycles"] == 1 else "cycles")) if m["simulated"] else ""]
    return " · ".join(x for x in t if x) or "whole"
# Cycles like the page's num(): thousands separator (1,234), not str().
assert b["rows"] == [[m["month"], it(m["return_pct"], 2, True), it(m["buy_hold_pct"], 2, True), it(m["cycles"], 0), tags(m)]
                     for m in want["months"]], (b["rows"], want["months"])
s = want["summary"]
assert b["sim"] == (s["simulated_months"] > 0) and s["simulated_months"] > 0 and any(m["gap_before"] for m in want["months"]), (b, s)
assert "%d of %d" % (s["full_months"], s["months"]) in b["kv"], b["kv"]
pc = lambda v: "—" if v is None else it(v, 2, True) + "%"   # like the page: «—» without «%»
full = [m for m in want["months"] if not m["partial"] and not m["simulated"]]
used_s = sum(m["return_pct"] is not None for m in full)
used_b = sum(m["buy_hold_pct"] is not None for m in full)
months_text = lambda k: "%d %s" % (k, "month" if k == 1 else "months")
used = "" if used_s == used_b == len(full) else " (average over %s: the other whole months have no return)" % (
    months_text(used_s) if used_s == used_b else "%s for the bot and %s for the B&H" % (months_text(used_s), months_text(used_b)))
assert "bot %s · B&H %s%s" % (pc(s["mean_full_pct"]), pc(s["buy_hold_mean_full_pct"]), used) in b["kv"], (b["kv"], s)
assert "bot %s · B&H %s" % (pc(s["compounded_pct"]), pc(s["buy_hold_compounded_pct"])) in b["kv"], (b["kv"], s)
assert b["mean"] == ("whole-month average " + it(s["mean_full_pct"], 2, True) + "%" if s["mean_full_pct"] is not None else None), b["mean"]
assert g["overflow"] <= 0, "the page scrolls sideways: %s" % g["overflow"]
PYEOF
  check_equity_marks_static "$label" "$got"
  ok "$label relative metrics and months without a server: relative metrics, profile and months of the backtest equal to the local Python (pandas 2), «$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["btRisk"])' "$got")»; bot months from state/equity.csv equal to core.bot_months ($(python3 -c 'import json,sys; print(len(json.loads(sys.argv[1])["bot"]["rows"]))' "$got") months, with a pause and simulated data)"
}

# Strategy fitness and «Bot results» without a server: card, box and fitness study equal to the
# local Python on the same state/status.json, state/equity.csv and SPY snapshot; no sideways scrolling.
BOTRES_STATIC_LOOK="$(cat <<'EOF'
(async () => {
  const $ = (id) => document.getElementById(id), wait = (ms) => new Promise(r => setTimeout(r, ms));
  const until = async (f, ms = 180000) => { const end = Date.now() + ms; while (Date.now() < end) { if (f()) return true; await wait(100); } return false; };
  const cells = (sel) => [...document.querySelectorAll(sel + " tbody tr")].map(r => [...r.querySelectorAll("th, td")].map(c => c.textContent));
  await loadBot(true);
  $("botres-box").open = true;
  await wait(50);
  await loadBotResults();
  $("study-fitness").open = true;
  await until(() => !!$("study-fitness-body").querySelector("svg") || /^Error/.test($("study-fitness-body").textContent));
  return { today: new Date().toISOString().slice(0, 10), fitness: $("fitness").textContent,
    state: ($("fitness").querySelector(".badge") || {}).textContent || null,
    note: $("botres-note").textContent, equity: ($("botres").querySelector(".kv span:nth-child(2)") || {}).textContent || null,
    daily: cells("#botres-daily"), trades: cells("#botres-trades"),
    study: cells("#study-fitness-body"), lines: document.querySelectorAll("#study-fitness-body polyline").length,
    q: studyQuery.toString(), overflow: document.documentElement.scrollWidth - innerWidth };
})()
EOF
)"
check_bot_results_static() {   # check_bot_results_static <label>
  local label="$1" got
  got="$(AGENT_BROWSER_DEFAULT_TIMEOUT=240000 js "$BOTRES_STATIC_LOOK")" || fail "$label bot results without a server: test not run"
  python - "$got" "$SITE/state/status.json" "$SITE/state/equity.csv" "$OUT_DIR/state/data/SPY.csv" <<'PYEOF' || fail "$label bot results without a server different from the local Python: $got"
import json, sys
from pathlib import Path
from urllib.parse import parse_qsl
from web import static_api, studies
g, status = json.loads(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
csv, spy = (Path(x).read_text(encoding="utf-8") for x in sys.argv[3:5])
it = lambda v, d=2: "—" if v is None else f"{v:,.{d}f}".replace("-0.00", "0.00")
capital = (status.get("params") or {}).get("initial_capital", 10000)
f = static_api.bot_fitness(csv, capital, g["today"])
profit, daily = static_api.bot_profit(status, csv), static_api.bot_daily(status, csv, 30, g["today"])
trades, study = static_api.bot_trades(status, 50, 0), studies.fitness_study(dict(parse_qsl(g["q"])), spy)
assert g["state"] == {"suitable": "Suitable", "not suitable": "Not suitable", "insufficient data": "Insufficient data"}[f["state"]], (g["state"], f)
assert "%d paper, %d backtest" % (f["paper_days"], f["backtest_days"]) in g["fitness"], (g["fitness"], f)
assert not g["note"] and g["equity"] == it(profit["equity"]), (g["note"], g["equity"], profit["equity"])
assert [(r[0], r[4]) for r in g["daily"]] == [(r["date"], it(r["end_equity"])) for r in reversed(daily["rows"])], (g["daily"], daily["rows"])
assert [r[3] for r in g["trades"]] == [it(t["entry_price"]) for t in trades["trades"]], (g["trades"], trades["trades"])
blocks = [study[k] for k in ("with_rule", "without_rule", "buy_and_hold")]
assert g["lines"] == 3 and [r[1] for r in g["study"]] == [it(b["final_equity"]) for b in blocks], (g["study"], blocks)
assert g["overflow"] <= 0, g["overflow"]
PYEOF
  ab screenshot '#botres-box' "$OUT_DIR/static-bot-results-$W.png" >/dev/null
  ab eval 'document.getElementById("botres-box").open = false; document.getElementById("study-fitness").open = false' >/dev/null
  ok "$label strategy fitness, bot results and fitness study without a server equal to the local Python"
}

for vp in "1280 800" "390 844"; do
  read -r W H <<<"$vp"
  ab set viewport "$W" "$H" >/dev/null
  ab errors --clear >/dev/null 2>&1 || true
  ab console --clear >/dev/null 2>&1 || true
  ab open "$PAGE_URL/" >/dev/null

  ab wait --text "GitHub Actions" >/dev/null || fail "[$W×$H] the bot state does not arrive from state/status.json"
  # State and logs are two separate requests: when the state is fine the logs may be
  # still on «Loading…». We wait for each section to finish (well or badly).
  ab wait --fn '["status","account","logs"].every(id => ["ok","stale","error"].includes(document.getElementById(id).closest("section").dataset.state))' >/dev/null \
    || fail "[$W×$H] the sections do not finish loading: $(ab get text '#logs' 2>/dev/null)"
  ui="$(js '({ badge: document.getElementById("badge").textContent,
              controls: document.getElementById("controls").offsetParent === null,
              key: document.getElementById("apikey-box").offsetParent === null,
              link: !!document.querySelector("#static-controls a[href*=\"actions\"]"),
              logs: document.getElementById("logs").textContent })')"
  python3 - "$ui" <<'EOF' || fail "[$W×$H] state or controls not as expected: $ui"
import json, sys
u = json.loads(sys.argv[1])
assert u["badge"] == "ACTIVE", u["badge"]
assert u["controls"] and u["key"] and u["link"], u
assert u["logs"] and u["logs"] not in ("No logs", "Loading…"), u["logs"]
lines = u["logs"].splitlines()
assert lines[0][:19] >= lines[-1][:19], "the logs must show the most recent first, as with the VM"
EOF
  ok "[$W×$H] state and logs from the bot's files, controls replaced by the link to GitHub Actions"

  # The first load downloads Pyodide, numpy and pandas: wait up to 3 minutes.
  AGENT_BROWSER_DEFAULT_TIMEOUT=180000 ab wait --fn \
    'document.querySelectorAll("#metrics .metric").length > 0 || /Error|failed/.test(document.getElementById("bt-params").textContent)' >/dev/null \
    || fail "[$W×$H] the backtest in the browser does not show the metrics: $(ab get text '#metrics' 2>/dev/null)"
  [[ "$(js 'document.querySelectorAll("#metrics .metric").length')" -ge 9 ]] \
    || fail "[$W×$H] the backtest in the browser ended in error: $(ab get text '#bt-params' 2>/dev/null)"
  load_local_libs rerun >/dev/null || fail "[$W×$H] local copies of the libraries not loaded"
  if [[ "$(js '!!window.LightweightCharts')" == false ]]; then
    [[ "${ALLOW_NO_LWC:-0}" == 1 ]] || fail "[$W×$H] Lightweight Charts not loaded from the CDN: no price chart (ALLOW_NO_LWC=1 or LWC_FILE=…)"
    echo "! [$W×$H] Lightweight Charts not available (network closed): price chart not verified"
  fi
  # The costs table may be in the closed box (at 390 px): we wait for it to exist, not to be visible.
  AGENT_BROWSER_DEFAULT_TIMEOUT=60000 ab wait --fn '!!document.querySelector("#costs table")' >/dev/null || fail "[$W×$H] the costs table does not appear: $(ab get text '#costs' 2>/dev/null)"

  got="$(js '(() => { const m = Object.fromEntries([...document.querySelectorAll("#metrics .metric")]
      .map(e => [e.querySelector("small").textContent, e.querySelector("b").textContent]));
    const c = window.Chart && Chart.getChart("chart");
    return { m, lib: !!window.Chart, points: c ? c.data.datasets[0].data.length : 0,
             filled: c ? c.data.datasets[0].data.filter(v => Number.isFinite(v)).length : 0,
             cells: document.querySelectorAll("#costs table td").length }; })()')"
  python3 - "$got" "$EXPECTED" "${ALLOW_NO_CHARTJS:-0}" <<'EOF' || fail "[$W×$H] browser results different from the local Python: $got (expected $EXPECTED)"
import json, sys
g, e, allow = json.loads(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3] == "1"
m = g["m"]
assert len(m) >= 9, m
it = lambda s: float(s.replace(",", ""))   # the page numbers are written in English format
assert it(m["Return %"]) == e["ret"], (m["Return %"], e["ret"])
assert int(m["Trades"]) == e["trades"], (m["Trades"], e["trades"])
assert m["Data"].startswith("snapshot as of "), m["Data"]
assert g["cells"] == e["cells"], (g["cells"], e["cells"])
if g["lib"]:
    assert g["points"] == e["points"] == g["filled"], g
elif not allow:
    sys.exit("Chart.js not loaded from the CDN (ALLOW_NO_CHARTJS=1 or CHARTJS_FILE=…)")
EOF
  ok "[$W×$H] backtest and costs in the browser identical to the local Python ($EXPECTED)"
  sent="$(js 'formQuery().toString()' | python3 -c 'import json,sys; print(json.load(sys.stdin))')"
  [[ "$sent" == "symbol=SPY&interval=1d&period=2y&short_window=20&long_window=50&initial_capital=10000&fee_bps=5&slippage_bps=0&execution=next_open&position_size_pct=100" ]] \
    || fail "[$W×$H] backtest request at opening: $sent"
  card="$(js "$BT_LOOK")"
  check_backtest_card "[$W×$H]" "$card" "$OUT_DIR/backtest.json"
  python3 -c 'import json,sys; assert not json.loads(sys.argv[1])["advancedOpen"]' "$card" \
    || fail "[$W×$H] «Advanced options» must be closed when the page opens"
  ok "[$W×$H] backtest card: $(python3 -c 'import json,sys; g=json.loads(sys.argv[1]); print(g["period"], g["execution"], g["summary"], "«small sample»." if g["sample"] else "", "The page does not scroll sideways.")' "$card")"
  # First start in steps: Python is loaded again, and the three texts appear once each, in order.
  js '(() => { window.__steps = []; window.__stepsDone = false;
    const seen = new MutationObserver(list => { for (const r of list) for (const n of r.addedNodes)
      if (n.className === "sk-status") window.__steps.push(n.textContent); });
    seen.observe(document.getElementById("metrics"), { childList: true });
    pyReady = null; pyLoaded = false;
    backtest().then(() => { seen.disconnect(); window.__stepsDone = true; });
    return true; })()' >/dev/null
  AGENT_BROWSER_DEFAULT_TIMEOUT=180000 ab wait --fn 'window.__stepsDone && !!document.querySelector("#costs table")' >/dev/null \
    || fail "[$W×$H] the second load of Python does not finish"
  steps="$(js 'window.__steps')"
  python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == ["1 of 3 Downloading Python", "2 of 3 Loading the packages", "3 of 3 Computing"]' "$steps" \
    || fail "[$W×$H] first-start steps: $steps"
  ok "[$W×$H] first start in steps: $steps"
  check_history "[$W×$H]" "$W" "$([[ "$W" -lt 600 ]] && echo 1 || echo 0)"
  check_same_data "[$W×$H]"
  check_rating_and_sizing_static "[$W×$H]"
  check_strategies_static "[$W×$H]"
  check_relative_and_months_static "[$W×$H]"
  check_bot_results_static "[$W×$H]"
  # Background computations: only with the server; the site without a server never asks for them.
  jobs_req="$(js 'performance.getEntriesByType("resource").filter(e => e.name.includes("/api/jobs")).length')"
  [[ "$jobs_req" == 0 ]] || fail "[$W×$H] the site without a server asked for /api/jobs ($jobs_req times)"
  # Costs and log: open on wide screens, closed below 600 px.
  folds="$(js '[document.getElementById("costs-box").open, document.getElementById("logs-box").open]')"
  if [[ "$W" -ge 600 ]]; then want="[true,true]"; else want="[false,false]"; fi
  [[ "$(tr -d ' \n' <<<"$folds")" == "$want" ]] || fail "[$W×$H] cost and log boxes: $folds (expected $want)"
  ok "[$W×$H] costs and logs $([[ "$want" == "[true,true]" ]] && echo open || echo closed), data fingerprint equal to the local Python"

  errors="$(ab --json errors | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]["errors"]))')"
  [[ "$errors" == 0 ]] || { ab errors; fail "[$W×$H] JavaScript errors on the page: $errors"; }
  console_err="$(ab --json console | python3 -c '
import json, sys
msgs = json.load(sys.stdin)["data"]["messages"]
print(len([m for m in msgs if m.get("type") == "error"]))')"
  [[ "$console_err" == 0 ]] || { ab console; fail "[$W×$H] console errors: $console_err"; }
  if [[ "$(js '!!window.LightweightCharts')" == true ]]; then
    ab scrollintoview "#price-box" >/dev/null
    ab screenshot "$OUT_DIR/static-prices-${W}x${H}.png" >/dev/null
    ok "[$W×$H] price chart in the browser: $(python3 -c 'import json,sys; p=json.loads(sys.argv[1])["price"]; print("%d candles, %d marks (one per order), drawdown down to %.2f%%, TradingView logo" % (p["candles"], p["markers"], p["ddMin"]))' "$card") ($OUT_DIR/static-prices-${W}x${H}.png)"
  fi
  ab screenshot "$OUT_DIR/static-${W}x${H}.png" >/dev/null
  ab screenshot --full "$OUT_DIR/static-${W}x${H}-full.png" >/dev/null   # full page, with «More statistics» open
  ok "[$W×$H] page without errors, screenshot in $OUT_DIR/static-${W}x${H}.png"
done

look() {
  js '(() => { const state = (id) => document.getElementById(id).closest("section").dataset.state;
    const n = document.getElementById("logs-note"), b = n.querySelector("button");
    const t = document.querySelector("#status time.ago[data-prefix^=updated]");
    const banner = document.getElementById("stale-banner");
    return { badge: document.getElementById("badge").textContent,
             state: { status: state("status"), account: state("account"), logs: state("logs") },
             note: n.hidden ? "" : n.textContent, alert: !!n.querySelector("[role=alert]"),
             button: b ? b.tagName + ":" + b.type + ":" + b.textContent : "",
             focus: document.activeElement ? document.activeElement.id || document.activeElement.tagName : "",
             written: t ? t.textContent : "", title: t ? t.title : "",
             stale: banner.hidden ? "" : banner.textContent }; })()'
}
expect() { python3 -c 'import json,sys; u=json.loads(sys.argv[1]); exec(sys.argv[2])' "$2" "$3" || fail "$1: $2"; }

# state/logs.json does not arrive (request aborted by the browser): only the Logs go into error.
# refresh(true): a new load even if the periodic round's one is still running.
ab network route "**/state/logs.json*" --abort >/dev/null
js 'refresh(true).then(() => true)' >/dev/null
got="$(look)"
ab network unroute >/dev/null
expect "logs that cannot be downloaded" "$got" '
assert u["state"] == {"status": "ok", "account": "ok", "logs": "error"}, u["state"]
assert u["alert"] and "unreachable" in u["note"] and u["button"] == "BUTTON:button:Retry", u
assert u["badge"] == "ACTIVE", u["badge"]
'
ok "logs not downloadable: only the Logs section in error with «Retry», status and account updated"
# The periodic round (every minute) would fix the logs by itself even with the button
# broken: in the same step as the click the read of state/logs.json started by the click is counted.
click="$(js '(() => {
  const real = window.fetch; let logs = 0, status = 0;
  window.fetch = (u, o) => { const url = String(u);
    if (url.includes("state/logs.json")) logs++; if (url.includes("state/status.json")) status++;
    return real(u, o); };
  const b = document.querySelector("#logs-note button");
  b.focus(); b.click();
  window.fetch = real;
  return { started: logs, status, label: b.textContent,
           disabled: b.getAttribute("aria-disabled") === "true" || b.disabled, state: sections.logs.state }; })()')"
python3 -c 'import json,sys; u=json.loads(sys.argv[1])
assert u["started"] == 1, "the click on «Retry» did not start the logs read"
assert u["status"] == 0, "the «Retry» of the logs must not reread the status"
assert u["label"] == "Retrying…" and u["disabled"] and u["state"] == "loading", u' "$click" \
  || fail "click on «Retry»: $click"
ab wait --fn 'document.getElementById("logs").closest("section").dataset.state === "ok"' >/dev/null \
  || fail "«Retry» did not reload the logs: $(look)"
expect "after «Retry»" "$(look)" '
assert u["note"] == "", u
assert u["focus"] == "logs", "once the button is gone the focus must go to the logs, it is on: %r" % u["focus"]
'
ok "«Retry»: the read starts from the click, the logs return, the notice disappears and the focus goes to the logs"

# Old state (scheduled runs skipped or suspended): the badge must not say ACTIVE.
age_status() {  # age_status <minutes>: rewrites written_at in the served file
  python3 - "$SITE/state/status.json" "$1" <<'EOF'
import json, sys
from datetime import datetime, timedelta, timezone
p = sys.argv[1]; s = json.load(open(p))
s["written_at"] = (datetime.now(timezone.utc) - timedelta(minutes=int(sys.argv[2]))).isoformat()
json.dump(s, open(p, "w"))
EOF
}
age_status 170   # 2 hours 50 minutes: the normal delays of GitHub's cron are not an alarm
js 'refresh(true).then(() => true)' >/dev/null
expect "state of 2 hours 50 minutes ago" "$(look)" '
assert u["badge"] == "ACTIVE" and u["state"]["status"] == "ok" and not u["stale"], u
assert u["written"] == "updated 2 hours ago", u["written"]
'
ok "state of 2 hours 50 minutes ago: still ACTIVE, «updated 2 hours ago»"
age_status 185   # 3 hours (and 5 minutes)
js 'refresh(true).then(() => true)' >/dev/null
got="$(look)"
expect "state of 3 hours ago" "$got" '
import re
assert u["badge"] == "LATE" and u["state"]["status"] == "stale", u
assert u["written"] == "updated 3 hours ago", u["written"]
assert re.search(r"\b20\d\d\b", u["title"]) and re.search(r"\d{1,2}:\d{2}", u["title"]), "full date in the tooltip: %r" % u["title"]
assert "3 hours" in u["stale"], u["stale"]
assert u["state"]["account"] == "ok" and u["state"]["logs"] == "ok", u["state"]
'
ok "state of 3 hours ago: «updated 3 hours ago» (tooltip: $(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["title"])' "$got")), LATE badge"
ab screenshot "$OUT_DIR/static-late.png" >/dev/null

# Bot_once with the stops on and no signal yet writes last_signal = {"strategy_exit": {...}} without
# other keys. The page holds: state section without errors, «Last signal» empty, exits row as it is.
cp "$SITE/state/status.json" "$OUT_DIR/status-before-reduced-signal.json"
python3 - "$SITE/state/status.json" <<'EOF'
import json, sys
from datetime import datetime, timezone
p = sys.argv[1]; s = json.load(open(p))
s["written_at"] = datetime.now(timezone.utc).isoformat()
s["last_signal"] = {"strategy_exit": {"state": {"version": 1, "trade": None, "stopped": False, "last_exit": None, "prudent_bars": 0},
                                      "fired": None}}
json.dump(s, open(p, "w"))
EOF
js 'refresh(true).then(() => true)' >/dev/null
reduced="$(js '(() => { const rows = [...document.getElementById("status").querySelectorAll("span")], kv = {};
  for (let i = 0; i + 1 < rows.length; i += 2) kv[rows[i].textContent] = rows[i + 1].textContent;
  return { state: sections.status.state, signal: kv["Last signal"] ?? null, fired: kv["Last strategy exit"] ?? null,
           exits: kv["Strategy exits"] ?? null, want: lastStatus && "strategy_exits" in lastStatus ? exitsText(lastStatus.strategy_exits) : null,
           note: document.getElementById("status-note").hidden ? "" : document.getElementById("status-note").textContent }; })()')"
expect "last_signal with only the exits state" "$reduced" '
assert u["state"] == "ok" and u["note"] == "", u
assert u["signal"] == "—" and u["fired"] is None, u
assert u["exits"] and u["exits"] == u["want"], u
'
cp "$OUT_DIR/status-before-reduced-signal.json" "$SITE/state/status.json"
ok "last_signal with only the exits state: no error, «Last signal» empty, exits «$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["exits"])' "$reduced")»"

# Two backtests while Python is still loading (page just reopened): the last one asked counts,
# whoever finishes first, and the card says which parameters it refers to.
ab open "$PAGE_URL/" >/dev/null
both="$(AGENT_BROWSER_DEFAULT_TIMEOUT=180000 js '(async () => {
  const $ = (id) => document.getElementById(id);
  $("bt-period").value = "1y"; const second = backtest();
  const busy = $("bt-run").getAttribute("aria-disabled");
  await second; await new Promise(r => setTimeout(r, 3000));
  return { busy, params: $("bt-params").hidden ? "" : $("bt-params").textContent, metrics: $("metrics").textContent,
           tiles: document.querySelectorAll("#metrics .metric").length, again: $("bt-run").getAttribute("aria-disabled") }; })()')"
expect "two backtests while Python is loading" "$both" '
assert u["busy"] == "true" and u["again"] is None, u
assert "period 1y" in u["params"] and u["tiles"] == 9, u
'
ok "two backtests while Python is loading: the last one asked stays ($(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["params"])' "$both"))"

# ------------------------------------------ Backtest form
# wait_backtest <text expected in the «Results for…» row>: waits for the end of the computation and of the costs.
wait_backtest() {
  AGENT_BROWSER_DEFAULT_TIMEOUT=180000 ab wait --fn "(() => { const t = document.getElementById('bt-params').textContent, c = document.getElementById('costs');
    if (document.getElementById('bt-run').getAttribute('aria-disabled') === 'true' || !t) return false;
    return !t.includes('$1') || !!c.querySelector('table') || /Error|unreachable|failed/.test(c.textContent); })()" >/dev/null \
    || fail "the backtest does not finish: $(ab get text '#bt-params' 2>/dev/null)"
  local row; row="$(ab get text '#bt-params')"
  [[ "$row" == *"$1"* ]] || fail "backtest: expected the row «$1», found: $row"
}
# Weekly candles over 5 years: the snapshot is daily, so the computation uses the mock series
# and says so. The same numbers as the local Python (pandas 2 here, pandas 3 in the browser).
load_local_libs >/dev/null || fail "page reopened: local copies of the libraries not loaded"   # again from the local copies
ab select '#bt-interval' --by value 1wk >/dev/null
ab select '#bt-period' --by value 5y >/dev/null
ab click '#bt-run' >/dev/null
wait_backtest "Results for SPY · 1wk candles · period 5y"
query="$(js 'formQuery().toString()' | python3 -c 'import json,sys; print(json.load(sys.stdin))')"
python - "$query" "$OUT_DIR/state/data/SPY.csv" "$OUT_DIR/backtest-1wk.json" <<'EOF'
import json, sys, urllib.parse as up
from pathlib import Path
from web import static_api
params = dict(up.parse_qsl(sys.argv[1], keep_blank_values=True))
out = static_api.backtest(params, Path(sys.argv[2]).read_text(encoding="utf-8"))
Path(sys.argv[3]).write_text(json.dumps(out), encoding="utf-8")
EOF
js 'document.getElementById("more-stats").open = false' >/dev/null   # BT_LOOK reopens it: the check wants it closed at the start
card="$(js "$BT_LOOK")"
check_backtest_card "[1wk]" "$card" "$OUT_DIR/backtest-1wk.json"
weekly="$(python3 - "$card" "$OUT_DIR/backtest-1wk.json" <<'EOF'
import json, sys
g, body = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
assert body["interval"] == "1wk" and body["data_source"] == "mock", (body["interval"], body["data_source"])
assert "Simulated data, not market data" in g["mock"], g["mock"]
assert g["tiles"]["Data"]["value"] == "mock", "the snapshot date does not concern the mock series: %r" % g["tiles"]["Data"]
assert len(g["rows"]) > 0, "no trade in the table"
print("%s %d trades, Data: %s, simulated data warning" % (g["period"], len(body["round_trips"]), g["tiles"]["Data"]["value"]))
EOF
)" || fail "weekly backtest: $card"
ab screenshot --full "$OUT_DIR/static-1wk-full.png" >/dev/null
ok "1wk backtest in the browser identical to the local Python: $weekly"

set_advanced() {  # set_advanced <capital> <fee> <slippage> <execution> [share stop target trailing]: «Advanced options»
  js "(() => { for (const [id, v] of [['bt-capital', '$1'], ['bt-fee', '$2'], ['bt-slippage', '$3'], ['bt-exec', '$4'],
    ['bt-size', '${5:-100}'], ['bt-stop', '${6:-}'], ['bt-target', '${7:-}'], ['bt-trailing', '${8:-}']]) document.getElementById(id).value = v; return true; })()" >/dev/null
}
# 4) Invested share and stop: daily SPY over 2 years with share 50%, stop loss 1% and
#    take profit 5%, written in «Advanced options» (open, at 390×844). The card is compared with
#    the API with the same parameters: exit reason in the table, «backtest only» note, exits
#    on the entry bar with BUY and SELL on the same bar (one diamond, two rows in the tooltip).
ab fill '#bt-symbol' 'SPY' >/dev/null; ab fill '#bt-short' '20' >/dev/null; ab fill '#bt-long' '50' >/dev/null
ab select '#bt-interval' --by value 1d >/dev/null; ab select '#bt-period' --by value 2y >/dev/null
js '(() => { document.getElementById("bt-advanced").open = true; return true; })()' >/dev/null
set_advanced 10000 5 0 next_open 50 1 5
ab click '#bt-run' >/dev/null
wait_backtest "share invested 50%"
query="$(js 'formQuery().toString()' | python3 -c 'import json,sys; print(json.load(sys.stdin))')"
[[ "$query" == "symbol=SPY&interval=1d&period=2y&short_window=20&long_window=50&initial_capital=10000&fee_bps=5&slippage_bps=0&execution=next_open&position_size_pct=50&stop_loss_pct=1&take_profit_pct=5" ]] \
  || fail "request with share and stop: $query"
STOPS_JSON="$OUT_DIR/backtest-stops.json"
python - "$query" "$OUT_DIR/state/data/SPY.csv" "$STOPS_JSON" <<'PYEOF'
import json, sys, urllib.parse as up
from pathlib import Path
from web import static_api
params = dict(up.parse_qsl(sys.argv[1], keep_blank_values=True))
Path(sys.argv[3]).write_text(json.dumps(static_api.backtest(params, Path(sys.argv[2]).read_text(encoding="utf-8"))), encoding="utf-8")
PYEOF
js 'document.getElementById("more-stats").open = false' >/dev/null   # BT_LOOK reopens it: the check wants it closed at the start
card="$(js "$BT_LOOK")"
check_backtest_card "[share and stops]" "$card" "$STOPS_JSON"
stops="$(python3 - "$card" "$STOPS_JSON" <<'PYEOF'
import json, sys
g, body = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
m = body["metrics"]
assert m["params"]["position_size_pct"] == 50 and m["params"]["stop_loss_pct"] == 1 and m["params"]["take_profit_pct"] == 5, m["params"]
assert g["advancedOpen"] and g["pageOverflow"] <= 0, "with «Advanced options» open the page scrolls sideways by %s px" % g["pageOverflow"]
assert g["stops"] == ("Active stops: stop loss 1% · take profit 5%. In the bot they apply only if set (STOP_LOSS_PCT, TAKE_PROFIT_PCT, "
                      "TRAILING_PCT), from the candle after the purchase."), g["stops"]
reasons = [r["cells"][7] for r in g["rows"]]
assert "stop loss" in reasons, reasons
dates = [t["date"] for t in body["trades"]]
same = sorted(d for d in set(dates) if dates.count(d) > 1)
c = g["chart"]
if c:
    assert c["both"] == len(same), (c["both"], same)
print("%s; reasons in the table: %s; exit_reasons %s; BUY and SELL on the same bar: %s (combined markers: %s)" % (
    g["stops"], ", ".join(sorted(set(reasons))), m["exit_reasons"], ", ".join(same) or "none", c["both"] if c else "chart not checked"))
PYEOF
)" || fail "backtest with share and stops: $card"
ab screenshot "$OUT_DIR/static-stop-390.png" >/dev/null
ab screenshot --full "$OUT_DIR/static-stop-390-full.png" >/dev/null   # 390×844, «Advanced options» open
ok "share 50% and stops: $stops"
ab screenshot '#price-box' "$OUT_DIR/static-price-levels-390.png" >/dev/null
if [[ "$(js '!!(window.Chart && Chart.getChart("chart"))')" == true ]]; then
  # Tooltip of the first bar with BUY and SELL together: two «Trade:» rows and the exit with its reason.
  tip="$(js '(() => { const c = Chart.getChart("chart"), ds = c.config.data.datasets[0], cb = c.config.options.plugins.tooltip.callbacks;
    const i = ds.pointStyle.indexOf("rectRot"); return i < 0 ? null : { date: c.config.data.labels[i], lines: cb.afterBody([{ dataIndex: i }]) }; })()')"
  python3 - "$tip" <<'PYEOF' || fail "tooltip of the bar with BUY and SELL: $tip"
import json, sys
t = json.loads(sys.argv[1])
assert t, "no combined marker in the chart"
assert t["lines"][0].startswith("Position: exit due to ") and "at the open" not in t["lines"][0], t
assert t["lines"][1] == "Trade: BUY" and t["lines"][2].startswith("Trade: SELL ("), t
PYEOF
  ok "bar $(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["date"])' "$tip"): tooltip $(python3 -c 'import json,sys; print(" / ".join(json.loads(sys.argv[1])["lines"]))' "$tip")"
fi
js '(() => { document.getElementById("bt-advanced").open = false; return true; })()' >/dev/null

# Subresource Integrity: the altered copy of Lightweight Charts, with the page's integrity, does not run.
if [[ -n "${LWC_FILE:-}" ]]; then
  rejected="$(js "new Promise(res => { const tag = document.querySelector('script[src*=\"/npm/lightweight-charts@\"]');
    const s = document.createElement('script'); s.integrity = tag.integrity; s.crossOrigin = 'anonymous';
    s.src = 'lwc-altered.js'; s.onload = () => res('executed'); s.onerror = () => res('rejected');
    document.head.appendChild(s); })")"
  [[ "$rejected" == '"rejected"' ]] || fail "SRI: the altered copy of Lightweight Charts was $rejected"
  ok "SRI active: the altered copy of Lightweight Charts is rejected by the browser"
fi

# Event-driven engine in the browser: daily SPY, fixed quantity 3, against static_api in the local Python.
js '(() => { document.getElementById("bt-advanced").open = true; return true; })()' >/dev/null
set_advanced 10000 5 0 next_open 100 1 5      # stop 1% and target 5% with the event-driven engine
ab select '#bt-engine' --by value events >/dev/null
ab fill '#bt-qty' '3' >/dev/null
ab click '#bt-run' >/dev/null
wait_backtest "Results for SPY · 1d candles · period 2y"
AGENT_BROWSER_DEFAULT_TIMEOUT=60000 ab wait --fn '!document.getElementById("bt-engine-used").hidden' >/dev/null || fail "event-driven engine: no engine note"
query="$(js 'readForm().bq.toString()' | python3 -c 'import json,sys; print(json.load(sys.stdin))')"
# With the event-driven engine the page always sends the sizing (fixed with the fixed quantity).
[[ "$query" == *"engine=events&trade_quantity=3&sizer=fixed" ]] || fail "event-driven engine: request $query"
EVENTS_JSON="$OUT_DIR/backtest-events.json"
python - "$query" "$OUT_DIR/state/data/SPY.csv" "$EVENTS_JSON" <<'PYEOF'
import json, sys, urllib.parse as up
from pathlib import Path
from web import static_api
params = dict(up.parse_qsl(sys.argv[1], keep_blank_values=True))
Path(sys.argv[3]).write_text(json.dumps(static_api.backtest(params, Path(sys.argv[2]).read_text(encoding="utf-8"))), encoding="utf-8")
PYEOF
js 'document.getElementById("more-stats").open = false' >/dev/null   # BT_LOOK reopens it: the check wants it closed at the start
card="$(js "$BT_LOOK")"
check_backtest_card "[events]" "$card" "$EVENTS_JSON"
events="$(js '({ note: document.getElementById("bt-engine-used").textContent, ret: [...document.querySelectorAll("#metrics .metric")][0].querySelector("b").textContent,
  sizing: document.querySelector("#bt-assumptions-body [data-field=sizing]").textContent })')"
ab set viewport 1280 800 >/dev/null
ab screenshot '#price-box' "$OUT_DIR/static-price-levels-1280.png" >/dev/null
python3 - "$events" "$EVENTS_JSON" <<'PYEOF' || fail "event-driven engine in the browser different from the local Python: $events"
import json, sys
u, body = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
assert body["assumptions"]["engine"] == "events" and {t["quantity"] for t in body["trades"]} == {3.0}, body["assumptions"]
assert float(u["ret"].replace(",", "")) == body["metrics"]["total_return_pct"], (u["ret"], body["metrics"]["total_return_pct"])
assert u["note"].startswith("Events engine: real PaperBroker orders, fixed quantity 3 at every purchase"), u["note"]
assert u["sizing"] == "fixed quantity 3 on each purchase (TRADE_QUANTITY)", u["sizing"]
m = body["metrics"]
assert (m["params"]["stop_loss_pct"], m["params"]["take_profit_pct"]) == (1, 5) and sum(m["exit_reasons"].values()) > 0, m.get("exit_reasons")
PYEOF
ab screenshot "$OUT_DIR/static-events.png" >/dev/null
ok "event-driven engine in the browser equal to the local Python ($(python3 -c 'import json,sys; u=json.loads(sys.argv[1]); print("return", u["ret"], "-", u["note"])' "$events"))"
ab select '#bt-engine' --by value vectorized >/dev/null
ab fill '#bt-qty' '0' >/dev/null
set_advanced 10000 5 0 next_open
js '(() => { document.getElementById("bt-advanced").open = false; return true; })()' >/dev/null

# Studies in the browser: web/studies.py in Pyodide, against the same module in the local Python.
js '(() => { for (const id of ["study-holdout", "study-mc", "study-signal"]) document.getElementById(id).open = true; return backtest().then(() => true); })()' >/dev/null
AGENT_BROWSER_DEFAULT_TIMEOUT=240000 ab wait --fn '["study-holdout","study-mc","study-signal"].every(id => { const b = document.getElementById(id + "-body"); return document.getElementById(id).getAttribute("aria-busy") !== "true" && (!!b.querySelector("table") || /Error/.test(b.textContent)); })' >/dev/null || fail "studies: the boxes do not finish: $(js "$STUDY_LOOK")"
study="$(js "$STUDY_LOOK")"
python - "$study" "$OUT_DIR/state/data/SPY.csv" "$OUT_DIR" <<'PYEOF'
import json, sys, urllib.parse as up
from pathlib import Path
from web import studies
u, csv, out = json.loads(sys.argv[1]), Path(sys.argv[2]).read_text(encoding="utf-8"), Path(sys.argv[3])
q = dict(up.parse_qsl(u["q"], keep_blank_values=True))
for name, fn, extra in (("holdout", studies.holdout, {}), ("monte-carlo", studies.monte_carlo, {"method": u["method"]}),
                        ("signal-study", studies.signal_study, {"horizons": u["horizons"]})):
    (out / f"study-{name}.json").write_text(json.dumps(fn({**q, **extra}, csv)), encoding="utf-8")
PYEOF
summary="$(python3 - "$study" "$OUT_DIR/study-holdout.json" "$OUT_DIR/study-monte-carlo.json" "$OUT_DIR/study-signal-study.json" <<'PYEOF'
import json, sys
u, ho, mc, sig = (json.loads(sys.argv[1]), *(json.load(open(f)) for f in sys.argv[2:5]))
for name in ("ho", "mc", "sig"):
    assert u[name]["table"] and not u[name]["busy"] and "Error" not in u[name]["text"], (name, u[name])
assert ("chose SMA %d/%d" % (ho["chosen"]["short_window"], ho["chosen"]["long_window"])) in u["ho"]["text"], (u["ho"]["text"][:300], ho["chosen"])
assert ("Candidates: %d;" % ho["candidates_count"]) in u["ho"]["text"]
assert ("%s scenarios" % format(mc["simulations"], ",")) in u["mc"]["text"] and ("on %d closed trades" % mc["trades"]) in u["mc"]["text"]
total = sig.get("events_total", len(sig["events"]))
# Under the returns table each horizon has its own 2×2 table (long and flat signal: 2 rows).
nh = len(sig["horizons"])
assert ("%d signal crossings from 0 to 1" % total) in u["sig"]["text"] and u["sig"]["rows"] == nh * 3, (u["sig"], total)
assert "confusion" in sig and u["sig"]["text"].count("Precision") == nh, (u["sig"]["text"][:300], list(sig))
print("holdout: chose SMA %d/%d out of %d candidates; Monte Carlo: %d scenarios on %d trades; signal: %d passes, %d horizons" % (
    ho["chosen"]["short_window"], ho["chosen"]["long_window"], ho["candidates_count"], mc["simulations"], mc["trades"], total, len(sig["horizons"])))
PYEOF
)" || fail "studies in the browser different from the local Python: $study"
ab scrollintoview "#study-holdout" >/dev/null
ab screenshot "$OUT_DIR/static-studies.png" >/dev/null
ok "studies in the browser equal to the local Python: $summary"

# Training and test with the genetic search in Pyodide, against web/studies.py in the local Python: same
# choice, same combinations evaluated, same intervals. The time is printed (Pyodide freezes the page while computing),
# without thresholds. At the end the menu goes back to the grid without a new computation.
gen="$(AGENT_BROWSER_DEFAULT_TIMEOUT=300000 js '(async () => {
  const m = document.getElementById("ho-method"), body = document.getElementById("study-holdout-body");
  m.value = "genetic"; const t0 = performance.now(); m.dispatchEvent(new Event("change", { bubbles: true }));
  for (let i = 0; i < 1200; i++) {
    await new Promise(r => setTimeout(r, 100));
    if (document.getElementById("study-holdout").getAttribute("aria-busy") !== "true" && /combinations evaluated|Error/.test(body.textContent)) break;
  }
  const out = { ms: Math.round(performance.now() - t0), q: studyQuery.toString(), seed: document.getElementById("ho-seed").value,
                text: body.textContent, rows: body.querySelectorAll("tbody tr").length };
  m.value = "grid"; syncHoldoutSeed();
  return out; })()')" || fail "genetic holdout in the browser: test not run"
python - "$gen" "$OUT_DIR/state/data/SPY.csv" "$OUT_DIR/study-holdout-genetic.json" <<'PYEOF' || fail "genetic holdout in the browser different from the local Python: $gen"
import json, sys, urllib.parse as up
from pathlib import Path
from web import studies
u = json.loads(sys.argv[1])
q = dict(up.parse_qsl(u["q"], keep_blank_values=True))
Path(sys.argv[3]).write_text(json.dumps(studies.holdout({**q, "method": "genetic", "seed": u["seed"]}, Path(sys.argv[2]).read_text(encoding="utf-8"))), encoding="utf-8")
PYEOF
genok="$(python3 - "$gen" "$OUT_DIR/study-holdout-genetic.json" <<'PYEOF'
import json, sys
u, ho = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
g, t = ho["genetic"], u["text"]
assert ho["method"] == "genetic" and "Error" not in t, t[:300]
assert ("seed %d, %d combinations evaluated" % (g["seed"], g["evaluations"])) in t, (t[:300], g)
sp = g["space"]
assert ("short SMAs %d–%d, long %d–%d." % (*sp["short_window"], *sp["long_window"])) in t, (t[:300], sp)
assert ("chose SMA %d/%d" % (ho["chosen"]["short_window"], ho["chosen"]["long_window"])) in t, (t[:300], ho["chosen"])
assert ("Candidates: %d;" % ho["candidates_count"]) in t and "Best combinations evaluated" in t
print("chose SMA %d/%d, seed %d, %d combinations evaluated in %.1f s in the browser (Pyodide)" % (
    ho["chosen"]["short_window"], ho["chosen"]["long_window"], g["seed"], g["evaluations"], u["ms"] / 1000))
PYEOF
)" || fail "genetic holdout in the browser different from the local Python: $gen"
ok "genetic holdout in the browser equal to the local Python: $genok"
js '(() => { for (const id of ["study-holdout", "study-mc", "study-signal"]) document.getElementById(id).open = false; return true; })()' >/dev/null

# «Use the bot configuration»: the form takes symbol and parameters from state/status.json
# and the backtest starts with those (intraday candles: mock series, declared).
FORM='(() => { const v = (id) => document.getElementById(id).value;
  return { symbol: v("bt-symbol"), interval: v("bt-interval"), period: v("bt-period"), short_window: v("bt-short"), long_window: v("bt-long"),
           initial_capital: v("bt-capital"), fee_bps: v("bt-fee"), slippage_bps: v("bt-slippage"), execution: v("bt-exec"),
           position_size_pct: v("bt-size"), stops: [v("bt-stop"), v("bt-target"), v("bt-trailing")] }; })()'
js "(() => { for (const [id, v] of [['bt-capital', '123'], ['bt-fee', '9'], ['bt-slippage', '9'], ['bt-exec', 'close'], ['bt-short', '7'], ['bt-long', '13'],
  ['bt-size', '75'], ['bt-stop', '2'], ['bt-target', '4'], ['bt-trailing', '3']]) document.getElementById(id).value = v; return true; })()" >/dev/null
ab wait --fn 'document.getElementById("bt-bot").getAttribute("aria-disabled") !== "true"' >/dev/null \
  || fail "«Use the bot configuration» stays disabled: $(ab get text '#bt-bot-note' 2>/dev/null)"
ab click '#bt-bot' >/dev/null
bot_symbol="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["symbol"].upper())' "$SITE/state/status.json")"
wait_backtest "Results for $bot_symbol · "
bot="$(js "(() => ({ form: $FORM, note: document.getElementById('bt-bot-note').textContent, row: document.getElementById('bt-params').textContent,
  mock: !document.getElementById('bt-mock').hidden, labels: window.Chart && Chart.getChart('chart') ? Chart.getChart('chart').data.labels.slice(0, 2) : null,
  data: [...document.querySelectorAll('#metrics .metric')].map(e => e.textContent).find(t => t.startsWith('Data')),
  overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth }))()")"
python3 - "$bot" "$SITE/state/status.json" <<'EOF' || fail "«Use the bot configuration»: $bot"
import json, re, sys
u, s = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
p, f = s["params"], u["form"]
assert f["symbol"] == s["symbol"] and f["interval"] == p["interval"] and f["period"] == p["period"], f
for name in ("short_window", "long_window", "initial_capital", "fee_bps", "slippage_bps", "position_size_pct"):
    assert float(f[name].replace(",", ".")) == p[name], (name, f[name], p[name])   # in the form the decimals have the comma
# Bot stops: strategy_exits (or, from an older state, the strategy's fields); on in the form, the
# others empty (they were 2, 4 and 3).
ex = s.get("strategy_exits") if isinstance(s.get("strategy_exits"), dict) else (s.get("strategy_params") or {})
keys = ("stop_loss_pct", "take_profit_pct", "trailing_pct")
bot_stops = {k: ex.get(k) for k in keys if isinstance(ex.get(k), (int, float)) and ex.get(k) > 0}
fmt = lambda v: "%g" % v
assert f["execution"] == "next_open" and f["stops"] == [fmt(bot_stops[k]) if k in bot_stops else "" for k in keys], (f, bot_stops)
assert ("Results for %s · %s candles · period %s · SMA %d/%d" % (s["symbol"].upper(), p["interval"], p["period"], p["short_window"], p["long_window"])) in u["row"], u["row"]
size = ", share invested %s%%" % ("%g" % p["position_size_pct"]) if p["position_size_pct"] != 100 else ""
assert "Bot configuration loaded: %s, %s candles, period %s%s." % (s["symbol"], p["interval"], p["period"], size) in u["note"], u["note"]
names = {"stop_loss_pct": "stop loss", "take_profit_pct": "take profit", "trailing_pct": "trailing stop"}
said = " · ".join("%s %s%%" % (names[k], fmt(v)) for k, v in bot_stops.items())
assert (" Bot stops loaded: %s." % said if bot_stops else " Stops cleared: stops off in the bot.") in u["note"], u["note"]
assert "the backtest 100%" not in u["note"], u["note"]
if p["position_size_pct"] != 100:
    assert u["row"].endswith(" · share invested %s%%." % ("%g" % p["position_size_pct"])), u["row"]
if p["interval"] != "1d":
    assert u["mock"] and u["data"] == "Datamock", "without a snapshot for these candles the data are simulated, and it says so: %r" % u["data"]
if p["interval"] in ("1m", "5m", "15m", "30m", "60m", "1h") and u["labels"]:
    assert all(re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", x) for x in u["labels"]), u["labels"]
assert u["overflow"] <= 0, "the page scrolls sideways by %s px" % u["overflow"]
EOF
ok "«Use the bot configuration»: $(python3 -c 'import json,sys; u=json.loads(sys.argv[1]); print(u["note"], "→", u["row"], "Labels:", u["labels"])' "$bot")"
ab select '#bt-interval' --by value 1d >/dev/null; ab select '#bt-period' --by value 2y >/dev/null
set_advanced 10000 5 0 next_open

# Wrong parameters: the form stops them in the browser with the same sentence as the mode with the
# server (Python is not called); what the form cannot know comes from Python in the
# browser, like the API's 422 (here: a single daily bar is not enough for the long average).
ab fill '#bt-short' '60' >/dev/null
ab fill '#bt-long' '50' >/dev/null
js 'backtest().then(() => document.getElementById("bt-params").textContent)' >"$OUT_DIR/invalid.txt"
grep -q "Error: Short SMA must be smaller than long SMA (now 60 and 50)." "$OUT_DIR/invalid.txt" \
  || fail "short SMA ≥ long was supposed to give the form's error: $(cat "$OUT_DIR/invalid.txt")"
ok "wrong parameters, stopped by the form: $(cat "$OUT_DIR/invalid.txt")"
ab fill '#bt-short' '20' >/dev/null
ab select '#bt-period' --by value 1d >/dev/null
js 'backtest().then(() => document.getElementById("bt-params").textContent)' >"$OUT_DIR/invalid.txt"
grep -q "Error: Insufficient data" "$OUT_DIR/invalid.txt" || fail "one day of daily candles had to give Python's error: $(cat "$OUT_DIR/invalid.txt")"
ok "parameters that only the computation can reject, error from Python in the browser: $(cat "$OUT_DIR/invalid.txt")"
echo "Static dashboard test passed."
