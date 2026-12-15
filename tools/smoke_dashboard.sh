#!/usr/bin/env bash
# tools/smoke_dashboard.sh — test of the dashboard in a real browser (agent-browser).
#
#   bash tools/smoke_dashboard.sh                  # starts uvicorn with mock data and runs the test
#   PAGES=1 bash tools/smoke_dashboard.sh          # like GitHub Pages: page and API on different origins
#   BASE_URL=https://… API_KEY=… bash tools/smoke_dashboard.sh   # tests a dashboard that is already online
#   BASE_URL=https://lorenzomp7.github.io/QuantTradingSystem/ API_URL=https://quant.….sslip.io \
#     API_KEY=… bash tools/smoke_dashboard.sh      # dashboard published on Pages + API on the VM
#
# For two windows (1280×800 and 390×844): opens the dashboard, waits for the backtest,
# checks that the chart has data and that the page has no errors, compares the backtest
# card with the /api/backtest response (evaluated period, execution rule, other
# statistics, small sample, trades table, exit bar in the chart, no
# horizontal scrolling of the page), tries two backtests with out-of-order responses (the
# first one held back 4 seconds must not replace the second), the backtest form (periods not allowed for the chosen candles are not selectable, intraday BTC-USD 5m/5d backtest
# with date and time in the labels and a «simulated data» warning if the source is mock, the «Use the
# bot configuration» button that brings the values of /api/status into the form and runs the backtest,
# wrong values stopped in the browser with the error message, «5,5» read as 5.5), a backtest
# with 50% share invested and stops (exit reason in the table, «backtest
# only» note, BUY and SELL on the same bar with a combined marker, «Advanced options» open at
# 390 px without horizontal scrolling; the local server runs with POSITION_SIZE_PCT=50, STOP_LOSS_PCT=5 and TAKE_PROFIT_PCT=10,
# so «Use the bot configuration» brings into the form a share different from 100 and the bot’s stops),
# then tries Start/Stop without a key (must give 401) and with the key («Stop» asks for confirmation with open
# positions: Cancel stops nothing) and the double tap on «Run a cycle» (double
# click and two taps at 150 and 300 ms, a single request, with Idempotency-Key; Start and Stop stay active). Per window it also checks the backtest assumptions, the comparison with
# Buy & Hold and «Show more metrics», costs and logs open at 1280 and closed at
# 390 px, and at 390 px how much one scrolls from the start of the card to the end of the chart. It saves the screenshots.
# In between it tries the independent sections: /api/logs answering 500
# (only the Logs in error, «Retry» reloads them from the click), browser offline (notice at the top, command
# not sent, reload when the network returns) and a late bot (LATE badge).
# Exits with 0 if everything passes, with 1 at the first failed check.
#
# Price chart with Lightweight Charts (candles, averages, a mark per order, drawdown, click on a
# trade row that takes the chart to that stretch), Subresource Integrity on the two CDN scripts (an
# altered copy is rejected by the browser) and an event-driven backtest equal to /api/backtest?engine=events.
# Backtest history in the browser, per window: two backtests with different SMAs, comparison of two
# runs with table and chart, history still present in the second window, page that does not scroll sideways.
# Studies as background computations (one POST /api/jobs per study, with each one’s outcome; a real «Cancel» on
# a long study at 390 and 1280 px, with /api/status answering and «Run a cycle» going through during the computation; the POST from
# another origin without a preflight), «Redo with the same data» and «Redo» from the history with dataset=… and the same metrics,
# an invented fingerprint with the API’s 404 text, the NYSE/Nasdaq calendar in the candle quality.
# «Technical consensus» box (three badges with text equal to /api/rating, no sideways scrolling at 390 px), 7 lines
# of classic pivots on the price chart and a backtest with fixed risk per trade (sizer=volatility) equal to the API.
# «Strategy» menu equal to /api/strategies (also the CORS of that GET), RSI/MACD backtest equal to
# /api/backtest?strategy=rsi_macd_fuzzy…, training/test and grid blocked with RSI and Monte Carlo answering, 5m lens
# (on the mock server: «Lens» row with the API’s reason), «Strategy exits» row from /api/status, history with one RSI run
# and one with the moving averages compared, 1280 and 390 px without sideways scrolling.
# «Versus Buy & Hold» boxes, risk profile row and table with the thresholds and months chart (bars,
# partial months, average of the whole months) equal to the same /api/backtest response; «Bot months» equal to
# GET /api/bot/equity/monthly after a cycle (on the local server) and a case of the shared fixture with pause and simulated data
# (response replaced in the browser); CORS of the new GET with PAGES=1; 1280 and 390 px without sideways scrolling.
# «Strategy fitness» card, «Bot results» box and fitness study equal to GET /api/status, /api/profit,
# /api/daily, /api/trades and /api/backtest/fitness-study; CORS of those GETs with PAGES=1; 1280 and 390 px.
# Requires agent-browser (npm i -g agent-browser && agent-browser install --with-deps).
# Variables: PORT (10123), API_KEY (smoke-key), OUT_DIR (/tmp/qts-smoke),
# ALLOW_NO_CHARTJS=1 so as not to fail if Chart.js does not arrive from the CDN (closed network),
# or CHARTJS_FILE=…/chart.umd.js to serve it from a local file (npm pack chart.js@4.4.1);
# likewise ALLOW_NO_LWC=1 or LWC_FILE=…/lightweight-charts.standalone.production.js
# (npm pack lightweight-charts@5.3.0). Local copies are loaded with the same integrity as the page’s tags
# page: the browser verifies the hash (see .claude/references/cdn-libraries.md).
# With BASE_URL the script does not start the server and does not change the remote bot’s state: with
# API_KEY it tries Start only if the bot is already on (response "already running"), never
# Stop. ALLOW_CONTROL=1 gives consent to start and stop it (runs a real cycle on the paper
# ledger). Without API_URL the API address is read from BASE_URL/config.js.
# When page and API are on different origins (PAGES=1 or API_URL) it also checks
# config.js, the CORS headers, the preflight of X-API-Key and Idempotency-Key and the rejection of another origin.

set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${PORT:-10123}"
OUT_DIR="${OUT_DIR:-/tmp/qts-smoke}"
SESSION="qts-smoke-$$"
REMOTE=0
PAGES="${PAGES:-0}"
if [[ -n "${BASE_URL:-}" ]]; then
  REMOTE=1
  API_KEY="${API_KEY:-}"
  PAGE_URL="${BASE_URL%/}"
  [[ "$PAGES" == 1 ]] && echo "! PAGES=1 ignored: with BASE_URL the indicated page is tested"
  if [[ -z "${API_URL:-}" ]]; then
    # Like the dashboard: if config.js points to an API (GitHub Pages), that one is tested.
    API_URL="$(curl -fs --max-time 15 "$PAGE_URL/config.js" \
      | sed -n 's/.*window\.QTS_API *= *"\([^"]*\)".*/\1/p' | head -1 || true)"
    API_URL="${API_URL:-$PAGE_URL}"
  fi
else
  API_KEY="${API_KEY:-smoke-key}"
  API_URL="http://127.0.0.1:${PORT}"
  PAGE_URL="$API_URL"
  [[ "$PAGES" == 1 ]] && PAGE_URL="http://127.0.0.1:$((PORT + 2))"
fi
API_URL="${API_URL%/}"
origin_of() { python3 -c 'import sys,urllib.parse as u; p=u.urlsplit(sys.argv[1]); print(f"{p.scheme}://{p.netloc}")' "$1"; }
PAGE_ORIGIN="$(origin_of "$PAGE_URL")"
CROSS_ORIGIN=0
[[ "$PAGE_ORIGIN" != "$(origin_of "$API_URL")" ]] && CROSS_ORIGIN=1
mkdir -p "$OUT_DIR"

command -v agent-browser >/dev/null || { echo "agent-browser not found: npm i -g agent-browser" >&2; exit 1; }

SERVER_PID=""
PAGES_PID=""
CHART_PID=""
cleanup() {
  agent-browser --session "$SESSION" close >/dev/null 2>&1 || true
  agent-browser --session "$SESSION-real" close >/dev/null 2>&1 || true
  for pid in "$SERVER_PID" "$PAGES_PID" "$CHART_PID"; do
    [[ -n "$pid" ]] && kill "$pid" 2>/dev/null || true
  done
  # Wait for the servers to really shut down: a test right after reuses the same ports.
  for pid in "$SERVER_PID" "$PAGES_PID" "$CHART_PID"; do
    [[ -n "$pid" ]] && wait "$pid" 2>/dev/null || true
  done
}
trap cleanup EXIT

fail() { echo "✗ $*" >&2; exit 1; }
ok() { echo "✓ $*"; }
AB_SESSION="$SESSION"
ab() { agent-browser --session "$AB_SESSION" "$@"; }
# JS value as JSON on stdout.
js() { ab --json eval "$1" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps(d["data"]["result"]) if d.get("success") else sys.exit("eval failed: %s" % d.get("error")))'; }
msg_after_click() {  # text of #msg after a click on a button (selector: #ctl-start, #ctl-stop, #ctl-run-once)
  # By id and not by text: «start» is also in the logs' «Bot started», which at 390 px are in the closed box.
  ab eval 'document.getElementById("msg").textContent = ""' >/dev/null
  ab wait --fn "!document.querySelector('$1').getAttribute('aria-disabled')" >/dev/null || true
  ab click "$1" >/dev/null
  for _ in $(seq 1 120); do   # up to 30 s: Start and Stop wait for a whole cycle
    local m; m="$(ab get text '#msg' 2>/dev/null || true)"
    [[ -n "$m" && "$m" != *"…" ]] && { echo "$m"; return; }   # «Start: …» = in progress
    sleep 0.25
  done
  echo ""
}

# ------------------------------------------------------------ Server locale
if [[ "$REMOTE" == 0 ]]; then
  for port in "$PORT" "$((PORT + 1))" "$((PORT + 2))"; do
    ! curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$port/" \
      || fail "port $port is already in use: close the other server or use PORT=…"
  done
  # POSITION_SIZE_PCT=50: «Use the bot configuration» must bring into the form a share different from 100; STOP_LOSS_PCT and
  # TAKE_PROFIT_PCT: the bot’s stops, which the button brings into the form and /api/status reports in strategy_exits.
  DATA_SOURCE=mock CONTROL_API_KEY="$API_KEY" AUTO_START_BOT=false LOG_LEVEL=WARNING POSITION_SIZE_PCT=50 STOP_LOSS_PCT=5 TAKE_PROFIT_PCT=10 \
    CORS_ORIGINS="$PAGE_ORIGIN" \
    python -m uvicorn main:app --host 127.0.0.1 --port "$PORT" >"$OUT_DIR/uvicorn.log" 2>&1 &
  SERVER_PID=$!
  for _ in $(seq 1 40); do
    curl -fs "$API_URL/health" >/dev/null 2>&1 && break
    sleep 0.25
  done
  curl -fs "$API_URL/health" >/dev/null || fail "the server does not respond (log: $OUT_DIR/uvicorn.log)"
  ok "mock server on $API_URL"
  # The first load is checked on a bot that has already run a cycle, the normal case in production (a taller status box).
  curl -fs --max-time 60 -X POST -H "X-API-Key: $API_KEY" "$API_URL/api/bot/run-once" >/dev/null || fail "the first cycle does not run"
  if [[ "$PAGES" == 1 ]]; then
    # Same site that .github/workflows/pages.yml builds: index.html + config.js.
    SITE="$OUT_DIR/site"
    mkdir -p "$SITE"
    cp templates/dashboard.html "$SITE/index.html"
    printf 'window.QTS_API = "%s";\n' "$API_URL" > "$SITE/config.js"
    python -m http.server "$((PORT + 2))" --bind 127.0.0.1 --directory "$SITE" >"$OUT_DIR/pages.log" 2>&1 &
    PAGES_PID=$!
    for _ in $(seq 1 20); do curl -fs -o /dev/null "$PAGE_URL/" && break; sleep 0.25; done
    curl -fs -o /dev/null "$PAGE_URL/" || fail "the page's server does not answer (log: $OUT_DIR/pages.log)"
    ok "page like GitHub Pages on $PAGE_URL (API on $API_URL)"
  fi
fi

# Background computations: on in the server? (404 from an older server, enabled false with JOBS_ENABLED=false)
jobs_on="$(curl -fs --max-time 15 "$API_URL/api/jobs/stats" 2>/dev/null | python3 -c 'import json,sys; print(int(json.load(sys.stdin).get("enabled") is True))' 2>/dev/null || echo 0)"

# --------------------------------------------------------------- CORS
if [[ "$CROSS_ORIGIN" == 1 ]]; then
  header() {  # value of a response header (lowercase), empty if absent
    curl -s --max-time 15 -o /dev/null -D - "${@:2}" | tr -d '\r' | awk -v h="$1" 'tolower($1)==h":" {sub(/^[^:]*: /,""); print}'
  }
  got="$(header access-control-allow-origin -H "Origin: $PAGE_ORIGIN" "$API_URL/api/status")"
  [[ "$got" == "$PAGE_ORIGIN" ]] || fail "CORS: /api/status does not allow $PAGE_ORIGIN (received: '$got')"
  got="$(header access-control-allow-headers -X OPTIONS -H "Origin: $PAGE_ORIGIN" \
    -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: x-api-key" "$API_URL/api/bot/start")"
  [[ "${got,,}" == *x-api-key* ]] || fail "CORS: the preflight of POST with X-API-Key is not authorized ('$got')"
  got="$(header access-control-allow-headers -X OPTIONS -H "Origin: $PAGE_ORIGIN" -H "Access-Control-Request-Method: POST" \
    -H "Access-Control-Request-Headers: x-api-key, idempotency-key" "$API_URL/api/bot/run-once")"
  [[ "${got,,}" == *idempotency-key* ]] || fail "CORS: the preflight of «Run a cycle» with Idempotency-Key is not authorized ('$got')"
  got="$(header access-control-allow-origin -H "Origin: https://example.com" "$API_URL/api/status")"
  [[ -z "$got" ]] || fail "CORS: a foreign origin is authorized too ('$got')"
  # The strategy catalog is read from another origin like the status.
  got="$(header access-control-allow-origin -H "Origin: $PAGE_ORIGIN" "$API_URL/api/strategies")"
  [[ "$got" == "$PAGE_ORIGIN" ]] || fail "CORS: /api/strategies does not allow $PAGE_ORIGIN (received: '$got')"
  # The bot’s months are read from another origin like the trend (simple GET, no preflight).
  got="$(header access-control-allow-origin -H "Origin: $PAGE_ORIGIN" "$API_URL/api/bot/equity/monthly")"
  [[ "$got" == "$PAGE_ORIGIN" ]] || fail "CORS: /api/bot/equity/monthly does not allow $PAGE_ORIGIN (received: '$got')"
  ok "CORS: $PAGE_ORIGIN authorized (also the preflight of X-API-Key and Idempotency-Key, GET /api/strategies and /api/bot/equity/monthly), https://example.com not"
  # Simple GETs, read from another origin like the status.
  for path in /api/trades /api/profit /api/daily "/api/backtest/fitness-study?symbol=SPY&interval=1d&period=2y"; do
    got="$(header access-control-allow-origin -H "Origin: $PAGE_ORIGIN" "$API_URL$path")"
    [[ "$got" == "$PAGE_ORIGIN" ]] || fail "CORS: $path does not allow $PAGE_ORIGIN (received: '$got')"
  done
  ok "CORS: GET /api/trades, /api/profit, /api/daily and /api/backtest/fitness-study"
  if [[ "$jobs_on" == 1 ]]; then
    # The jobs POST from the page is a «simple request» (no headers of its own, no body): no preflight, and the
    # 202 response has the CORS header; with X-API-Key the preflight is authorized. The test job is cancelled right away.
    jbody="$(curl -s --max-time 15 -D "$OUT_DIR/jobs-cors.txt" -X POST -H "Origin: $PAGE_ORIGIN" "$API_URL/api/jobs?kind=holdout&symbol=SPY&interval=1d&period=2y")"
    jcode="$(tr -d '\r' <"$OUT_DIR/jobs-cors.txt" | awk 'NR==1 {print $2}')"
    jallow="$(tr -d '\r' <"$OUT_DIR/jobs-cors.txt" | awk 'tolower($1)=="access-control-allow-origin:" {print $2}')"
    [[ "$jcode" == 202 && "$jallow" == "$PAGE_ORIGIN" ]] || fail "CORS: POST /api/jobs from the page: $jcode, allow-origin '$jallow'"
    jid="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["id"])' "$jbody")"
    curl -s -o /dev/null --max-time 15 -X POST -H "Origin: $PAGE_ORIGIN" "$API_URL/api/jobs/$jid/cancel"
    got="$(header access-control-allow-headers -X OPTIONS -H "Origin: $PAGE_ORIGIN" -H "Access-Control-Request-Method: POST" \
      -H "Access-Control-Request-Headers: x-api-key" "$API_URL/api/jobs?kind=holdout")"
    [[ "${got,,}" == *x-api-key* ]] || fail "CORS: the preflight of POST /api/jobs with X-API-Key is not authorized ('$got')"
    ok "CORS: POST /api/jobs without preflight (202 with allow-origin $PAGE_ORIGIN), preflight with X-API-Key authorized"
  fi
fi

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

# ------------------------------------------------------------- Page and chart
# Local copies of the libraries (closed network): served with CORS, because the page asks for them with crossorigin and
# integrity like its CDN tags; lwc-altered.js is the same library with one extra byte (SRI must reject it).
CHARTJS_URL=""
LWC_URL=""
LIBS="$OUT_DIR/libs"
if [[ -n "${CHARTJS_FILE:-}${LWC_FILE:-}" ]]; then
  mkdir -p "$LIBS"
  LIB_BASE="http://127.0.0.1:$((PORT + 1))"
  if [[ -n "${CHARTJS_FILE:-}" ]]; then
    [[ -f "$CHARTJS_FILE" ]] || fail "CHARTJS_FILE not found: $CHARTJS_FILE"
    cp "$CHARTJS_FILE" "$LIBS/chart.umd.js"
    { cat "$CHARTJS_FILE"; echo "/* altered copy */"; } > "$LIBS/chart-altered.js"
    CHARTJS_URL="$LIB_BASE/chart.umd.js"
  fi
  if [[ -n "${LWC_FILE:-}" ]]; then
    [[ -f "$LWC_FILE" ]] || fail "LWC_FILE not found: $LWC_FILE"
    cp "$LWC_FILE" "$LIBS/lwc.js"
    { cat "$LWC_FILE"; echo "/* altered copy */"; } > "$LIBS/lwc-altered.js"
    LWC_URL="$LIB_BASE/lwc.js"
  fi
  python3 - "$LIBS" "$((PORT + 1))" >"$OUT_DIR/libs-server.log" 2>&1 <<'EOF' &
import functools, http.server, sys
class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()
http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), functools.partial(Handler, directory=sys.argv[1])).serve_forever()
EOF
  CHART_PID=$!
  for _ in $(seq 1 20); do curl -fs -o /dev/null "$LIB_BASE/" && break; sleep 0.25; done
  ok "libraries served locally from $LIB_BASE (Chart.js: ${CHARTJS_URL:-no}, Lightweight Charts: ${LWC_URL:-no})"
fi
STUDY_LOOK='(() => { const look = (id) => { const b = document.getElementById(id + "-body");
    return { table: !!b.querySelector("table"), busy: document.getElementById(id).getAttribute("aria-busy") === "true", text: b.textContent,
             rows: b.querySelectorAll("tbody tr").length }; };
  return { q: studyQuery ? studyQuery.toString() : "", ho: look("study-holdout"), mc: look("study-mc"), sig: look("study-signal"),
           jobs: window.__jobs || null, method: document.getElementById("mc-method").value,
           horizons: document.getElementById("sig-horizons").value }; })()'
# Loads the local copies of the libraries that the CDN did not give, with the page tag’s integrity, and redoes the backtest.
load_local_libs() {
  js "(async () => {
    const want = [['Chart', 'chart.js@', '$CHARTJS_URL'], ['LightweightCharts', 'lightweight-charts@', '$LWC_URL']];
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
    if (loaded.length) await backtest();
    return loaded;
  })()"
}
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
# Technical consensus: three badges with text («15m · buy», not just the color), role listitem, equal to
# GET /api/rating (300 s cache on the server: the same response), and the page not scrolling sideways. Pivots: 7 dashed lines
# on the candles with the prices of /api/rating?symbol=SPY&timeframes=1d and the legend. Fixed risk per trade: «Sizing» →
# «Fixed risk per trade (ATR)» brings in the event-driven engine, the backtest asks for sizer=volatility and gives the same numbers and the same
# assumptions as the API; then the form goes back to the share of the cash and the vectorized engine.
check_rating_and_sizing() {   # check_rating_and_sizing <label>
  local label="$1" rating pivots vol
  ab wait --fn 'document.querySelectorAll("#rating-badges li").length === 3' >/dev/null \
    || fail "$label technical consensus: badges did not appear: $(ab get text '#rating-card' 2>/dev/null)"
  rating="$(js '({ badges: [...document.querySelectorAll("#rating-badges li")].map(li => li.textContent.trim()),
    roles: [...document.querySelectorAll("#rating-badges li")].map(li => li.getAttribute("role")),
    details: document.getElementById("rating-details").textContent, note: document.getElementById("rating-note").textContent,
    overflow: document.documentElement.scrollWidth - innerWidth })')"
  curl -fs --max-time 60 "$API_URL/api/rating" -o "$OUT_DIR/rating.json" || fail "$label $API_URL/api/rating does not respond"
  python3 - "$rating" "$OUT_DIR/rating.json" <<'PYEOF' || fail "$label technical consensus different from /api/rating: $rating"
import json, sys
u, api = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
def badge(tf, f):
    if not f.get("available"):
        return f"{tf} · not available"
    return f"{tf} · " + (f["label_text"] if f.get("label") else "insufficient data")
want = [badge(tf, api["timeframes"][tf]) for tf in ("15m", "1h", "1d")]
assert u["badges"] == want, (u["badges"], want)
assert u["roles"] == ["listitem"] * 3, u["roles"]
assert u["note"] == "", u["note"]
assert u["overflow"] <= 0, "the page scrolls sideways by %d px" % u["overflow"]
print(" · ".join(u["badges"]))
PYEOF
  ok "$label technical consensus: $(python3 -c 'import json,sys; print(" | ".join(json.loads(sys.argv[1])["badges"]))' "$rating"), no sideways scrolling"
  if [[ "$(js '!!window.LightweightCharts')" == true ]]; then
    ab wait --fn '!!(priceChart && priceChart.pivotLines && priceChart.pivotLines.length === 7)' >/dev/null \
      || fail "$label pivot: lines not drawn: $(ab get text '#price-pivots-note' 2>/dev/null)"
    pivots="$(js '({ prices: priceChart.pivotLines.map(l => l.options().price), styles: priceChart.pivotLines.map(l => l.options().lineStyle),
      titles: priceChart.pivotLines.map(l => l.options().title), legend: document.getElementById("price-pivots-note").textContent,
      choice: document.getElementById("price-pivots").value })')"
    curl -fs --max-time 60 "$API_URL/api/rating?symbol=SPY&timeframes=1d" -o "$OUT_DIR/rating-1d.json" || fail "$label /api/rating?timeframes=1d does not respond"
    python3 - "$pivots" "$OUT_DIR/rating-1d.json" "$label" <<'PYEOF' || fail "$label pivots different from /api/rating: $pivots"
import json, sys
u, api, label = json.loads(sys.argv[1]), json.load(open(sys.argv[2])), sys.argv[3]
c = api["pivots"]["classic"]
assert u["choice"] == "classic", u["choice"]
# Lightweight Charts may change the last digit of the line’s price: compared within 1e-12 relative.
want = [c[k] for k in ("R3", "R2", "R1", "P", "S1", "S2", "S3")]
assert len(u["prices"]) == 7 and all(abs(a - b) <= 1e-12 * max(1.0, abs(b)) for a, b in zip(u["prices"], want)), (u["prices"], c)
assert set(u["styles"]) == {2}, "dashed lines (LineStyle.Dashed)"
narrow = "390" in label
assert u["titles"] == ([""] * 7 if narrow else ["R3", "R2", "R1", "P", "S1", "S2", "S3"]), u["titles"]
assert u["legend"].startswith("Classic pivots from the daily candle of "), u["legend"]
PYEOF
    ok "$label classic pivots: 7 dashed lines with the prices of /api/rating ($(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["legend"])' "$pivots"))"
  fi
  vol="$(js '(async () => {
    const set = (id, v) => { const e = document.getElementById(id); e.value = v; e.dispatchEvent(new Event("change", { bubbles: true })); };
    document.getElementById("bt-advanced").open = true;
    set("bt-size", "100"); set("bt-qty", "0"); set("bt-sizer", "volatility");
    const engine = document.getElementById("bt-engine").value, fields = !document.getElementById("bt-vol-fields").hidden;
    set("bt-risk-pct", "1"); set("bt-atr-mult", "2"); set("bt-atr-window", "14");
    await backtest(true);
    const out = { engine, fields, query: lastBq ? lastBq.toString() : "", sizing: (document.querySelector("#bt-assumptions-body [data-field=sizing]") || {}).textContent,
      used: document.getElementById("bt-engine-used").textContent, ret: lastMetricsBody ? lastMetricsBody.metrics.total_return_pct : null,
      overflow: document.documentElement.scrollWidth - innerWidth };
    set("bt-sizer", "percent"); set("bt-engine", "vectorized"); document.getElementById("bt-advanced").open = false;
    await backtest(true);
    return out; })()')"
  local vq; vq="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["query"])' "$vol")"
  curl -fs --max-time 60 "$API_URL/api/backtest?$vq" -o "$OUT_DIR/backtest-volatility.json" || fail "$label /api/backtest?$vq does not respond"
  python3 - "$vol" "$OUT_DIR/backtest-volatility.json" <<'PYEOF' || fail "$label fixed risk per trade different from /api/backtest: $vol"
import json, sys
u, api = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
assert u["engine"] == "events" and u["fields"], u
for part in ("engine=events", "sizer=volatility", "risk_pct=1", "atr_mult=2", "atr_window=14", "trade_quantity=0"):
    assert part in u["query"].split("&"), (part, u["query"])
assert u["sizing"] == "risk 1% of cash per trade, theoretical stop at 2 × ATR(14) of the signal candle, at most 100% of cash", u["sizing"]
assert api["assumptions"]["sizing"]["sizer"] == "volatility", api["assumptions"]["sizing"]
assert u["ret"] == api["metrics"]["total_return_pct"], (u["ret"], api["metrics"]["total_return_pct"])
assert "fixed risk per trade" in u["used"], u["used"]
assert u["overflow"] <= 0, u["overflow"]
PYEOF
  ok "$label fixed risk per trade: event-driven engine, assumption «$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["sizing"])' "$vol")», return equal to /api/backtest"
}

# «Strategy» menu equal to GET /api/strategies; RSI/MACD choice: fields of the
# catalog (5 in view, the others in «More strategy parameters»), the SMAs hidden, request with strategy and without SMA, and
# metrics equal to /api/backtest with the same request; training/test and grid blocked (no request), Monte Carlo
# answering; 5m lens with take profit and stop: on the mock server the assumptions' «Lens» row gives the API’s reason; the
# «Strategy exits» row of the status equal to exitsText(/api/status); history with one RSI run and one with the moving averages
# compared; no sideways scrolling. At the end the form goes back to the moving averages, without stops or lens.
STRATEGIES_LOOK="$(cat <<'EOF'
(async () => {
  const $ = (id) => document.getElementById(id);
  const set = (id, v, ev = "change") => { const e = $(id); e.value = v; e.dispatchEvent(new Event(ev, { bubbles: true })); };
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const sent = [], realFetch = window.fetch;
  window.fetch = (u, o) => { sent.push(String(u)); return realFetch(u, o); };
  const out = {};
  try {
    for (let i = 0; i < 100 && strategyState === "loading"; i++) await sleep(100);
    out.state = strategyState;
    out.menu = [...$("bt-strategy").options].map(o => [o.value, o.textContent]);
    set("bt-strategy", "rsi_macd_fuzzy");
    $("bt-strategy-more").open = true;
    out.fields = { main: $("bt-strategy-main").querySelectorAll("input").length, more: $("bt-strategy-more-fields").querySelectorAll("input").length,
      labels: [...$("bt-strategy-main").querySelectorAll("label")].map(l => [l.htmlFor, l.textContent.trim()]),
      sma: $("bt-short-box").hidden && $("bt-long-box").hidden, overflow: document.documentElement.scrollWidth - innerWidth };
    await backtest(true);
    const m = lastMetricsBody ? lastMetricsBody.metrics : {};
    out.rsi = { q: lastBq ? lastBq.toString() : "", params: $("bt-params").textContent, ret: m.total_return_pct, sharpe: m.sharpe_ratio,
      trades: m.num_trades, strategy: m.strategy };
    out.locks = Object.fromEntries(["holdout", "grid", "mc"].map(s => [s, { disabled: $(`study-${s}-summary`).getAttribute("aria-disabled"),
      lock: $(`study-${s}-lock`).hidden ? "" : $(`study-${s}-lock`).textContent }]));
    $("study-holdout").open = true; $("study-grid").open = true; $("study-mc").open = true;
    await sleep(300);
    for (let i = 0; i < 900 && !($("study-mc").getAttribute("aria-busy") !== "true" && ($("study-mc-body").querySelector("table") || /Error/.test($("study-mc-body").textContent))); i++) await sleep(200);
    out.mc = { table: !!$("study-mc-body").querySelector("table"), text: $("study-mc-body").textContent.slice(0, 200),
               holdout: $("study-holdout-body").textContent, grid: $("study-grid-body").textContent };
    for (const id of ["study-holdout", "study-grid", "study-mc"]) $(id).open = false;
    $("bt-advanced").open = true;
    set("bt-target", "10", "input"); set("bt-stop", "5", "input");
    set("bt-lens", "5m");
    out.lensOn = !$("bt-lens").disabled;
    await backtest(true);
    out.lens = { q: lastBq ? lastBq.toString() : "", row: ($("bt-assumptions-body").querySelector("[data-field=lens]") || {}).textContent || null,
                 more: ($("more-stats-body").querySelector("[data-field=lens]") || {}).textContent || null };
    const rows = [...$("status").querySelectorAll("span")], kv = {};
    for (let i = 0; i + 1 < rows.length; i += 2) kv[rows[i].textContent] = rows[i + 1].textContent;
    out.status = { strategy: kv["Strategy"] ?? null, exits: kv["Strategy exits"] ?? null,
                   want: lastStatus && "strategy_exits" in lastStatus ? exitsText(lastStatus.strategy_exits) : null };
    const rsiE = historyList.find(e => e.strategy === "rsi_macd_fuzzy"), maE = historyList.find(e => !e.strategy);
    if (rsiE && maE) {
      $("history-box").open = true; historyPicked = [rsiE.id, maE.id]; drawHistory();
      await sleep(200);
      out.history = { text: $("history-cmp").textContent, overflow: document.documentElement.scrollWidth - innerWidth };
      historyPicked = []; drawHistory(); $("history-box").open = false;
    } else out.history = null;
    out.overflow = Math.max(out.fields.overflow, document.documentElement.scrollWidth - innerWidth);
    out.sent = sent.filter(u => /\/api\/(backtest\/holdout|backtest\/grid)|kind=(holdout|grid)/.test(u));
  } finally {
    window.fetch = realFetch;
    set("bt-strategy", "moving_average_crossover"); $("bt-strategy-more").open = false;
    set("bt-target", "", "input"); set("bt-stop", "", "input"); set("bt-lens", "off"); $("bt-advanced").open = false;
    await backtest();
  }
  return out;
})()
EOF
)"
check_strategies() {   # check_strategies <label>
  local label="$1" got rq lq
  curl -fs --max-time 30 "$API_URL/api/strategies" -o "$OUT_DIR/strategies.json" || fail "$label $API_URL/api/strategies does not respond"
  curl -fs --max-time 30 "$API_URL/api/status" -o "$OUT_DIR/status-strategies.json" || fail "$label $API_URL/api/status does not respond"
  got="$(AGENT_BROWSER_DEFAULT_TIMEOUT=240000 js "$STRATEGIES_LOOK")" || fail "$label strategies: test not run"
  rq="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["rsi"]["q"])' "$got")"
  lq="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["lens"]["q"])' "$got")"
  curl -fs --max-time 120 "$API_URL/api/backtest?$rq" -o "$OUT_DIR/backtest-rsi.json" || fail "$label /api/backtest?$rq does not respond"
  curl -fs --max-time 120 "$API_URL/api/backtest?$lq" -o "$OUT_DIR/backtest-lens.json" || fail "$label /api/backtest?$lq does not respond"
  python3 - "$got" "$OUT_DIR/strategies.json" "$OUT_DIR/backtest-rsi.json" "$OUT_DIR/backtest-lens.json" "$OUT_DIR/status-strategies.json" "$REMOTE" <<'PYEOF' \
    || fail "$label strategies: $got"
import json, sys, urllib.parse as up
g, cat, rsi, lens, st, remote = (json.loads(sys.argv[1]), *(json.load(open(f)) for f in sys.argv[2:6]), sys.argv[6] == "1")
assert g["state"] == "ok" and g["menu"] == [[s["name"], s["label"]] for s in cat["strategies"]], (g["menu"], cat)
spec = next(s for s in cat["strategies"] if s["name"] == "rsi_macd_fuzzy")
n = len(spec["params"])
assert g["fields"]["main"] == min(5, n) and g["fields"]["more"] == max(0, n - 5) and g["fields"]["sma"], g["fields"]
assert [l[1] for l in g["fields"]["labels"]] == [p["label"] for p in spec["params"][:5]], g["fields"]["labels"]
q = dict(up.parse_qsl(g["rsi"]["q"]))
assert q["strategy"] == "rsi_macd_fuzzy" and "short_window" not in q and "long_window" not in q, q
assert set(q) >= {p["name"] for p in spec["params"]}, q
m = rsi["metrics"]
assert m["strategy"] == g["rsi"]["strategy"] == "rsi_macd_fuzzy", (m["strategy"], g["rsi"]["strategy"])
assert (g["rsi"]["ret"], g["rsi"]["sharpe"], g["rsi"]["trades"]) == (m["total_return_pct"], m["sharpe_ratio"], m["num_trades"]), (g["rsi"], m)
assert ("strategy " + spec["label"] + " (RSI ") in g["rsi"]["params"], g["rsi"]["params"]
lock = "Only for “Moving-average crossover”: it searches pairs of averages."
assert g["locks"]["holdout"] == g["locks"]["grid"] == {"disabled": "true", "lock": lock}, g["locks"]
assert g["locks"]["mc"] == {"disabled": None, "lock": ""}, g["locks"]
assert g["sent"] == [], "blocked studies that sent requests: %s" % g["sent"]
assert g["mc"]["table"] and "Error" not in g["mc"]["text"], g["mc"]
assert g["mc"]["holdout"] == lock and g["mc"]["grid"] == lock, g["mc"]
assert g["lensOn"] and "lens=5m" in g["lens"]["q"].split("&"), g["lens"]
api_lens = lens["assumptions"]["lens"]
if api_lens["used"]:
    assert g["lens"]["row"].startswith("5 minutes, ") and g["lens"]["more"], g["lens"]
else:
    assert g["lens"]["row"] == api_lens["reason"], (g["lens"]["row"], api_lens)
if not remote:
    assert not api_lens["used"] and api_lens["reason"].startswith("Lens not used: the 5m candles are not market data"), api_lens
if "strategy_exits" in st:
    assert g["status"]["exits"] == g["status"]["want"] and g["status"]["exits"], g["status"]
if not remote:
    assert g["status"]["exits"].startswith("stop 5% · target 10% · trailing off"), g["status"]
    assert g["status"]["strategy"] == "Moving-average crossover (SMA) · SMA %s / %s" % (st["params"]["short_window"], st["params"]["long_window"]), g["status"]
h = g["history"]
assert h and spec["label"] in h["text"] and "Moving-average crossover (SMA)" in h["text"] and "Strategy parameters" in h["text"], h
assert g["overflow"] <= 0 and h["overflow"] <= 0, "the page scrolls sideways: %s" % g
PYEOF
  ok "$label strategies: $(python3 -c 'import json,sys; g=json.loads(sys.argv[1]); print("strategies %d · RSI %s%% · lens «%s» · exits «%s»" % (len(g["menu"]), g["rsi"]["ret"], g["lens"]["row"], g["status"]["exits"]))' "$got"); MA studies locked with RSI, Monte Carlo responds, RSI and SMA history compared"
}

# Backtest card: «Versus Buy & Hold» boxes equal to
# relative_metrics of the same response (with the comma), #bt-risk row and profile table with the classes of risk_profile and
# the text of the thresholds (rules); months chart with one bar per month and series, the partial months of monthly_summary
# dashed and the label of the average of the whole months. Bot box: «Bot months» equal to GET /api/bot/equity/monthly
# (on the local server after a cycle: 1 month, partial and simulated, DATA_SOURCE=mock), then the response replaced with a case of the
# shared fixture (tests/fixtures/bot_months.json) with a month after a pause and a simulated one. 390 px without sideways scrolling.
RELATIVE_LOOK="$(cat <<'EOF'
(async () => {
  const $ = (id) => document.getElementById(id), wait = (ms) => new Promise(r => setTimeout(r, ms));
  const until = async (f, ms = 30000) => { const end = Date.now() + ms; while (Date.now() < end) { if (f()) return true; await wait(100); } return false; };
  await backtest();
  $("more-stats").open = true;
  const out = { q: formQuery().toString(), relHidden: $("more-stats-relative").hidden, riskHidden: $("more-stats-risk").hidden,
    tiles: Object.fromEntries([...document.querySelectorAll("#more-stats-relative-body [data-field]")].map(e => [e.dataset.field, e.querySelector("b").textContent])),
    btRisk: $("bt-risk").hidden ? null : $("bt-risk").textContent,
    riskWords: [...document.querySelectorAll("#bt-risk .risk-word")].map(e => [e.className, e.textContent]),
    riskRows: Object.fromEntries([...document.querySelectorAll("#more-stats-risk-body tr[data-field]")].map(r => [r.dataset.field, [...r.querySelectorAll("td")].map(c => c.textContent)])),
    rules: $("more-stats-risk-rules").textContent,
    chart: { hidden: $("monthly-chart").hidden, bars: document.querySelectorAll("#monthly-chart .mb-bar").length,
      partial: [...new Set([...document.querySelectorAll('#monthly-chart .mb-bar[data-partial="1"]')].map(e => e.dataset.month))],
      months: [...new Set([...document.querySelectorAll("#monthly-chart .mb-bar")].map(e => e.dataset.month))],
      mean: ($("monthly-chart").querySelector('.mb-mean-label[data-series="s"]') || {}).textContent || null,
      scroll: $("monthly-chart").scrollWidth - $("monthly-chart").clientWidth },
    overflow: document.documentElement.scrollWidth - innerWidth };
  $("more-stats").open = false;
  // Bot box: trend, then the months.
  const box = $("boteq-box");
  if (!box.open) { box.open = true; await wait(50); }
  delete $("boteq-months-body").dataset.loaded;
  loadBotEquity();
  await until(() => !botMonthsPending && !boteqPending && ($("boteq-months-body").dataset.loaded === "1" || /Months not available/.test($("boteq-months-note").textContent)));
  await until(() => !botMonthsPending, 5000);
  const bot = () => ({ loaded: $("boteq-months-body").dataset.loaded === "1", note: $("boteq-months-note").textContent,
    body: $("boteq-months-body").textContent, sim: !!document.querySelector("#boteq-months-body .badge.danger"),
    rows: [...document.querySelectorAll("#boteq-months-table tbody tr")].map(r => [...r.querySelectorAll("th, td")].map(c => c.textContent)),
    bars: document.querySelectorAll("#boteq-months-chart .mb-bar").length,
    partial: document.querySelectorAll('#boteq-months-chart .mb-bar[data-partial="1"]').length,
    simulated: document.querySelectorAll('#boteq-months-chart .mb-bar[data-simulated="1"]').length,
    mean: ($("boteq-months-chart") && $("boteq-months-chart").querySelector('.mb-mean-label[data-series="s"]') || {}).textContent || null,
    overflow: document.documentElement.scrollWidth - innerWidth });
  out.bot = bot();
  // Order markers on the bot's curve: those of the rows the API gives.
  const equity = await apiGet("/api/bot/equity", new URLSearchParams({ limit: 1000 })), view = equityView(equity.body.rows);
  out.marks = { shown: [...document.querySelectorAll("#boteq .boteq-mark")].map(e => [Number(e.dataset.i), e.dataset.side]),
                want: view ? view.marks.map(m => [m.i, m.side]) : [] };
  return out;
})()
EOF
)"
RELATIVE_MOCKED="$(cat <<'EOF'
(async () => {
  const $ = (id) => document.getElementById(id), wait = (ms) => new Promise(r => setTimeout(r, ms));
  await loadBotMonths();
  await wait(100);
  return { note: $("boteq-months-note").textContent, sim: !!document.querySelector("#boteq-months-body .badge.danger"),
    rows: [...document.querySelectorAll("#boteq-months-table tbody tr")].map(r => [...r.querySelectorAll("th, td")].map(c => c.textContent)),
    bars: document.querySelectorAll("#boteq-months-chart .mb-bar").length,
    partial: [...document.querySelectorAll('#boteq-months-chart .mb-bar[data-partial="1"]')].map(e => e.dataset.month),
    simulated: [...document.querySelectorAll('#boteq-months-chart .mb-bar[data-simulated="1"]')].map(e => e.dataset.month),
    mean: ($("boteq-months-chart").querySelector('.mb-mean-label[data-series="s"]') || {}).textContent || null,
    scroll: $("boteq-months-chart").scrollWidth - $("boteq-months-chart").clientWidth,
    overflow: document.documentElement.scrollWidth - innerWidth };
})()
EOF
)"
# Numbers as the page writes them (num() and signed() with fixed decimals), for the Python checks.
RELATIVE_FORMAT='
def it(v, d=2, sign=False):
    if v is None:
        return "—"
    r = float(f"{v:.{d}f}")
    s = f"{abs(r):,.{d}f}"
    return ("+" if sign and r > 0 else "-" if r < 0 else "") + s
'
check_relative_and_months() {   # check_relative_and_months <label>
  local label="$1" got q mocked case_body
  if [[ "$REMOTE" == 0 ]]; then   # one bot cycle on the local server (paper ledger, mock data): the bot's first month
    curl -fs --max-time 60 -o /dev/null -X POST -H "X-API-Key: $API_KEY" "$API_URL/api/bot/run-once" || fail "$label run-once failed"
  fi
  got="$(AGENT_BROWSER_DEFAULT_TIMEOUT=240000 js "$RELATIVE_LOOK")" || fail "$label relative metrics and months: test not run"
  python3 -c 'import json,sys; m=json.loads(sys.argv[1])["marks"]; assert m["shown"] == m["want"], m' "$got" \
    || fail "$label order markers on the bot equity different from the rows"
  q="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["q"])' "$got")"
  curl -fs --max-time 120 "$API_URL/api/backtest?$q" -o "$OUT_DIR/backtest-relative.json" || fail "$label /api/backtest?$q does not respond"
  months_code="$(curl -s --max-time 60 -o "$OUT_DIR/bot-months.json" -w '%{http_code}' "$API_URL/api/bot/equity/monthly")"
  python3 - "$got" "$OUT_DIR/backtest-relative.json" "$OUT_DIR/bot-months.json" "$months_code" "$REMOTE" <<PYEOF || fail "$label relative metrics and months: $got"
import json, sys
$RELATIVE_FORMAT
g, body, code, remote = json.loads(sys.argv[1]), json.load(open(sys.argv[2])), sys.argv[4], sys.argv[5] == "1"
rel, risk, summ, rows = body["relative_metrics"], body["risk_profile"], body["monthly_summary"], body["monthly_returns"]
assert not g["relHidden"] and not g["riskHidden"], g
assert g["tiles"] == {"beta": it(rel["beta"], 4), "alpha_annual_pct": it(rel["alpha_annual_pct"], 2, True),
                      "correlation": it(rel["correlation"], 4), "tracking_error_pct": it(rel["tracking_error_pct"], 2),
                      "information_ratio": it(rel["information_ratio"], 3, True)}, (g["tiles"], rel)
word = lambda p: p["level"] or "unclassified"
assert g["btRisk"] == "Risk profile: %s · Buy & Hold: %s · recovery from the worst drawdown: %s" % (
    word(risk["strategy"]), word(risk["benchmark"]), risk["strategy"]["recovery"] or "unclassified"), (g["btRisk"], risk)
assert all(cls == "risk-word risk-" + w for cls, w in g["riskWords"]), g["riskWords"]
assert g["riskRows"]["level"] == [risk["strategy"]["level_text"], risk["benchmark"]["level_text"]], g["riskRows"]
assert g["riskRows"]["recovery_factor"] == [it(risk["strategy"]["recovery_factor"], 3), it(risk["benchmark"]["recovery_factor"], 3)]
assert g["rules"] == risk["rules"] and g["rules"].startswith("Our own thresholds"), g["rules"]
c = g["chart"]
assert not c["hidden"] and c["months"] == [r["month"] for r in rows], c
assert c["bars"] == sum((r["return_pct"] is not None) + (r["benchmark_pct"] is not None) for r in rows) == 2 * len(rows), (c["bars"], len(rows))
assert c["partial"] == summ["partial_months"], (c["partial"], summ["partial_months"])
assert c["mean"] == ("whole-month average " + it(summ["mean_full_pct"], 2, True) + "%" if summ["mean_full_pct"] is not None else None), (c["mean"], summ)
assert g["overflow"] <= 0, "the page scrolls sideways: %s" % g["overflow"]
b = g["bot"]
if code == "404":
    assert remote and b["note"].startswith("Months not available: the server does not have /api/bot/equity/monthly yet."), b
else:
    api = json.load(open(sys.argv[3]))
    assert code == "200" and b["loaded"], (code, b)
    assert b["note"].startswith(api["rule"]) and ("Reserve account (Render)" in b["note"]) == bool(api["reserve"]), b["note"]
    def tags(m):
        t = ["partial: after a pause" if m["gap_before"] else "partial" if m["partial"] else "",
             ("simulated data (%s %s)" % (it(m["mock_cycles"], 0), "cycle" if m["mock_cycles"] == 1 else "cycles")) if m["simulated"] else ""]
        return " · ".join(x for x in t if x) or "whole"
    want = [[m["month"], it(m["return_pct"], 2, True), it(m["buy_hold_pct"], 2, True), it(m["cycles"], 0), tags(m)] for m in api["months"]]
    assert b["rows"] == want, (b["rows"], want)
    assert b["sim"] == (api["summary"]["simulated_months"] > 0) and b["partial"] == sum((m["return_pct"] is not None) + (m["buy_hold_pct"] is not None)
                                                                         for m in api["months"] if m["partial"]), b
    if not remote:   # after «Run a cycle» on mock data: at least one month, the last one partial and simulated
        assert api["months"] and api["months"][-1]["partial"] and api["months"][-1]["simulated"] and b["sim"], api
    if not api["months"]:
        assert b["body"].startswith("No cycle recorded"), b["body"]
assert b["overflow"] <= 0, "the page scrolls sideways with the bot box open: %s" % b["overflow"]
PYEOF
  # A case of the shared fixture in place of the server’s response: months after a pause and simulated ones, in words and in the chart.
  case_body="$(python3 - <<'PYEOF'
import json
from core.bot_months import BOT_MONTHS_RULE
cases = json.load(open("tests/fixtures/bot_months.json"))
c = next(c for c in cases if any(m["gap_before"] for m in c["expected"]["months"]) and any(m["simulated"] for m in c["expected"]["months"]))
print(json.dumps({"symbol": "SPY", "initial_capital": 10000.0, "source": "state_db", "reserve": False, "rule": BOT_MONTHS_RULE,
                  **c["expected"], "notes": []}))
PYEOF
)" || fail "$label relative metrics and months: fixture tests/fixtures/bot_months.json without a case with pause and simulated data"
  if [[ "$CROSS_ORIGIN" == 1 ]]; then
    ab network route "**/api/bot/equity/monthly*" --body "$case_body" --allow-origin "$PAGE_ORIGIN" >/dev/null
  else
    ab network route "**/api/bot/equity/monthly*" --body "$case_body" >/dev/null
  fi
  mocked="$(js "$RELATIVE_MOCKED")" || { ab network unroute >/dev/null; fail "$label relative metrics and months: fixture months not shown"; }
  ab network unroute >/dev/null
  python3 - "$mocked" "$case_body" <<PYEOF || fail "$label relative metrics and months: fixture months: $mocked"
import json, sys
$RELATIVE_FORMAT
g, api = json.loads(sys.argv[1]), json.loads(sys.argv[2])
ms, s = api["months"], api["summary"]
assert [r[0] for r in g["rows"]] == [m["month"] for m in ms], g["rows"]
assert g["bars"] == sum((m["return_pct"] is not None) + (m["buy_hold_pct"] is not None) for m in ms), g["bars"]
assert sorted(set(g["simulated"])) == [m["month"] for m in ms if m["simulated"]] and g["sim"], g
assert sorted(set(g["partial"])) == [m["month"] for m in ms if m["partial"]], g
assert any("after a pause" in r[4] for r in g["rows"]) and any("simulated data" in r[4] for r in g["rows"]), g["rows"]
assert g["mean"] == ("whole-month average " + it(s["mean_full_pct"], 2, True) + "%" if s["mean_full_pct"] is not None else None), (g["mean"], s)
assert g["overflow"] <= 0, "the page scrolls sideways: %s" % g["overflow"]
PYEOF
  js 'loadBotMonths().then(() => true)' >/dev/null   # the server's real months again
  ok "$label relative metrics and months: $(python3 -c 'import json,sys; g=json.loads(sys.argv[1]); print("beta %s, IR %s · «%s» · months chart %d bars (partial %s, %s) · bot months %d" % (g["tiles"]["beta"], g["tiles"]["information_ratio"], g["btRisk"], g["chart"]["bars"], ", ".join(g["chart"]["partial"]), g["chart"]["mean"], len(g["bot"]["rows"])))' "$got"); fixture with pause and simulated data shown in words and in the chart"
}

# Loading skeletons: the backtest of the page is redone, with the answers 1 s late and then at once. The
# skeletons stay at least 300 ms, have the height of the content they stand for and nothing moves when the data arrive.
# Strategy fitness and «Bot results»: the card, the box and the study show the same numbers as
# GET /api/status, /api/profit, /api/daily, /api/trades and /api/backtest/fitness-study; no sideways scrolling.
BOTRES_LOOK="$(cat <<'EOF'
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
  return { fitness: $("fitness").textContent, state: ($("fitness").querySelector(".badge") || {}).textContent || null,
    note: $("botres-note").textContent, equity: ($("botres").querySelector(".kv span:nth-child(2)") || {}).textContent || null,
    daily: cells("#botres-daily"), trades: cells("#botres-trades"), pager: ($("botres").querySelector(".botres-pager span") || {}).textContent || null,
    study: cells("#study-fitness-body"), lines: document.querySelectorAll("#study-fitness-body polyline").length,
    q: studyQuery.toString(), overflow: document.documentElement.scrollWidth - innerWidth };
})()
EOF
)"
check_bot_results() {   # check_bot_results <label>
  local label="$1" got q path name
  got="$(AGENT_BROWSER_DEFAULT_TIMEOUT=240000 js "$BOTRES_LOOK")" || fail "$label bot results: test not run"
  if ! curl -fs --max-time 60 -o "$OUT_DIR/br-profit.json" "$API_URL/api/profit"; then
    [[ "$REMOTE" == 1 ]] || fail "$label /api/profit does not respond"
    echo "! $label the server does not have /api/profit yet: fitness and bot results not verified"; return
  fi
  for path in "status status" "daily daily?days=30" "trades trades?limit=50&offset=0"; do
    read -r name path <<<"$path"
    curl -fs --max-time 60 -o "$OUT_DIR/br-$name.json" "$API_URL/api/$path" || fail "$label /api/$path does not respond"
  done
  q="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["q"])' "$got")"
  curl -fs --max-time 180 -o "$OUT_DIR/br-study.json" "$API_URL/api/backtest/fitness-study?$q" || fail "$label /api/backtest/fitness-study?$q does not respond"
  python3 - "$got" "$OUT_DIR" <<PYEOF || fail "$label fitness and bot results different from the API: $got"
import json, sys
$RELATIVE_FORMAT
g, out = json.loads(sys.argv[1]), sys.argv[2]
status, profit, daily, trades, study = [json.load(open(f"{out}/br-{n}.json")) for n in ("status", "profit", "daily", "trades", "study")]
f = status["fitness"]
assert g["state"] == {"suitable": "Suitable", "not suitable": "Not suitable", "insufficient data": "Insufficient data"}[f["state"]], (g["state"], f)
assert "%d paper, %d backtest" % (f["paper_days"], f["backtest_days"]) in g["fitness"], (g["fitness"], f)
assert not g["note"] and g["equity"] == it(profit["equity"]), (g["note"], g["equity"], profit["equity"])
assert [(r[0], r[4]) for r in g["daily"]] == [(r["date"], it(r["end_equity"])) for r in reversed(daily["rows"])], (g["daily"], daily["rows"])
assert [r[3] for r in g["trades"]] == [it(t["entry_price"]) for t in trades["trades"]], (g["trades"], trades["trades"])
assert g["pager"].endswith(" of %s" % it(trades["total"], 0)), (g["pager"], trades["total"])
blocks = [study[k] for k in ("with_rule", "without_rule", "buy_and_hold")]
assert g["lines"] == 3 and [r[1] for r in g["study"]] == [it(b["final_equity"]) for b in blocks], (g["study"], blocks)
assert g["overflow"] <= 0, g["overflow"]
PYEOF
  ab screenshot '#fitness' "$OUT_DIR/fitness-$W.png" >/dev/null
  ab screenshot '#botres-box' "$OUT_DIR/bot-results-$W.png" >/dev/null
  ab screenshot '#study-fitness' "$OUT_DIR/fitness-study-$W.png" >/dev/null
  ab eval 'document.getElementById("botres-box").open = false; document.getElementById("study-fitness").open = false' >/dev/null
  ok "$label strategy fitness, bot results and fitness study equal to the API, no sideways scrolling"
}

check_skeletons() {
  local got
  got="$(js 'new Promise(async (res) => {
    const $ = (id) => document.getElementById(id), sleep = (ms) => new Promise(r => setTimeout(r, ms));
    const size = () => ["metrics", "chart-box", "price-box"].map(id => $(id).offsetHeight);
    const real = window.fetch, out = [];
    $("metrics").closest("section").scrollIntoView(); await sleep(500);
    for (const delay of [1000, 0]) {
      let shift = 0, on = null, off = null;
      const layout = new PerformanceObserver(l => { for (const e of l.getEntries()) if (!e.hadRecentInput) shift += e.value; });
      layout.observe({ type: "layout-shift" });
      const seen = new MutationObserver(() => { const sk = !!$("metrics").querySelector(".sk-tile");
        if (sk && on === null) on = performance.now(); if (!sk && on !== null && off === null) off = performance.now(); });
      seen.observe($("metrics"), { childList: true });
      if (delay) window.fetch = (...a) => sleep(delay).then(() => real(...a));
      const before = size(), done = backtest(), during = size();
      await done;
      for (let i = 0; i < 200 && !document.querySelector("#costs table"); i++) await sleep(50);
      await sleep(500);
      window.fetch = real; layout.disconnect(); seen.disconnect();
      out.push({ delay, shift, shown: off - on, before, during, after: size() });
    }
    res(out);
  })')"
  python3 - "$got" <<'PYEOF' || fail "$1 loading skeletons: $got"
import json, sys
for u in json.loads(sys.argv[1]):
    assert u["shift"] < 0.01 and u["shown"] >= 300, u
    assert u["before"] == u["during"] == u["after"], u
PYEOF
  ok "$1 skeletons: shown at least 300 ms, same heights as the content, no layout shift"
}

# Layout shift of the first load of the open page, under 0.1; on failure the sources are printed.
first_load_shift() {
  local shift W H
  read -r W H <<<"$vp"
  shift="$(js 'new Promise(res => { const out = { total: 0, sources: [] };
    const name = (n) => { const e = n && (n.nodeType === 1 ? n : n.parentElement); if (!e) return "(removed)";
      const at = e.closest("[id]"); return e.id || e.tagName.toLowerCase() + "." + e.className + (at ? " in #" + at.id : ""); };
    const box = (r) => [r.x, r.y, r.width, r.height].map(Math.round).join(",");
    new PerformanceObserver(l => { for (const e of l.getEntries()) if (!e.hadRecentInput) { out.total += e.value;
      out.sources.push({ value: e.value, at: Math.round(e.startTime), nodes: e.sources.map(s => ({ node: name(s.node), previousRect: box(s.previousRect), currentRect: box(s.currentRect) })) }); } })
    .observe({ type: "layout-shift", buffered: true }); setTimeout(() => res(out), 200); })')"
  python3 - "$shift" <<'PYEOF' || fail "$1 layout shift at the first load"
import json, sys
got = json.loads(sys.argv[1])
if got["total"] >= 0.1:
    for entry in got["sources"]:
        print(f"  shift {entry['value']:.4f} at {entry['at']} ms", file=sys.stderr)
        for n in entry["nodes"]:
            print(f"    {n['node']}: previousRect {n['previousRect']} -> currentRect {n['currentRect']}", file=sys.stderr)
    sys.exit(f"total {got['total']}")
PYEOF
  shift="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["total"])' "$shift")"
  ok "$1 layout shift at the first load: $shift"
}

cat > "$OUT_DIR/market-data.js" <<'JSEOF'
const real = window.fetch;
window.fetch = async (...a) => {
  const r = await real(...a);
  if (!/\/api\/backtest\?/.test(String(a[0])) || !r.ok) return r;
  const body = await r.json();
  body.data_source = body.assumptions.data_source = "yahoo";
  body.assumptions.data_warning = false;
  return new Response(JSON.stringify(body), { status: r.status, headers: r.headers });
};
JSEOF

for vp in "1280 800" "390 844"; do
  read -r W H <<<"$vp"
  ab set viewport "$W" "$H" >/dev/null
  ab errors --clear >/dev/null 2>&1 || true
  ab console --clear >/dev/null 2>&1 || true
  ab open "$PAGE_URL/" >/dev/null
  ab wait --fn '!!document.querySelector("#metrics .metric")' >/dev/null || fail "[$W×$H] the backtest does not show the metrics"
  # CDN unreachable: the local copies, with the same integrity, and the backtest redrawn.
  [[ -n "$CHARTJS_URL$LWC_URL" ]] && { load_local_libs >/dev/null || fail "[$W×$H] local copies of the libraries not loaded"; }
  sri="$(js '[...document.querySelectorAll("script[src]")].filter(s => /^https?:/.test(s.getAttribute("src")))
    .map(s => [s.getAttribute("src"), /^sha384-/.test(s.integrity), s.crossOrigin])')"
  python3 -c 'import json,sys; t=json.loads(sys.argv[1]); assert sum("cdn.jsdelivr.net/npm/" in u for u, _, _ in t) == 2 and all(i and c == "anonymous" for _, i, c in t), t' "$sri" \
    || fail "[$W×$H] CDN script without integrity or crossorigin: $sri"

  metrics="$(js 'document.querySelectorAll("#metrics .metric").length')"
  # The costs table may be in the closed box (at 390 px): we wait for it to exist, not to be visible.
  ab wait --fn '!!document.querySelector("#costs table")' >/dev/null || fail "[$W×$H] the costs table does not appear: $(ab get text '#costs' 2>/dev/null)"
  api="$(js '(window.QTS_API || "").replace(/\/$/, "")')"
  if [[ "$CROSS_ORIGIN" == 1 || "$api" != '""' ]]; then
    [[ "$api" == "\"$API_URL\"" ]] || fail "[$W×$H] config.js: window.QTS_API = $api, expected \"$API_URL\""
  fi
  [[ "$metrics" -ge 9 ]] || fail "[$W×$H] metrics shown: $metrics (expected 9)"
  # First load: the skeletons keep the places, so little moves when the data arrive.
  first_load_shift "[$W×$H]"
  # The reserved heights are those of market data (production), where the red «simulated data» warning is not there: the
  # same first load in a second browser whose backtest answer is not labelled as mock (rewritten in the page, no network).
  AB_SESSION="$SESSION-real"
  AGENT_BROWSER_INIT_SCRIPTS="$OUT_DIR/market-data.js" ab set viewport "$W" "$H" >/dev/null
  ab open "$PAGE_URL/" >/dev/null
  ab wait --fn '!!document.querySelector("#metrics .metric") && !!document.querySelector("#costs table")' >/dev/null \
    || fail "[$W×$H] market data: the backtest does not show the metrics"
  [[ "$(js 'document.getElementById("bt-mock").hidden')" == true ]] || fail "[$W×$H] market data: the «simulated data» warning is shown"
  first_load_shift "[$W×$H] market data,"
  ab close >/dev/null 2>&1 || true
  AB_SESSION="$SESSION"
  # The state word arrives after the title is on the page: whatever the font, it must not change the header's height.
  header="$(js '(() => { const h = document.querySelector("header"), b = document.getElementById("badge"), was = b.textContent, out = [];
    for (const font of ["", "DejaVu Sans, sans-serif", "DejaVu Serif, serif", "DejaVu Sans Mono, monospace"]) {
      document.body.style.fontFamily = font;
      out.push([font, ["—", "STOPPED", "RUNNING", "WAITING"].map(t => { b.textContent = t; return h.offsetHeight; })]);
    }
    document.body.style.fontFamily = ""; b.textContent = was; return out; })()')"
  python3 -c 'import json,sys; t=json.loads(sys.argv[1]); assert all(len(set(h)) == 1 for _, h in t), t' "$header" \
    || fail "[$W×$H] the state badge changes the header height: $header"
  ok "[$W×$H] header: same height with every state word, in four fonts"

  chart="$(js '(() => { const c = window.Chart && Chart.getChart("chart");
    return { lib: !!window.Chart, points: c ? c.data.datasets[0].data.length : 0,
             filled: c ? c.data.datasets[0].data.filter(v => Number.isFinite(v)).length : 0 }; })()')"
  read -r lib points filled < <(python3 -c 'import json,sys; c=json.loads(sys.argv[1]); print(int(c["lib"]), c["points"], c["filled"])' "$chart")
  if [[ "$lib" == 0 ]]; then
    [[ "${ALLOW_NO_CHARTJS:-0}" == 1 ]] || fail "[$W×$H] Chart.js not loaded from the CDN: the chart stays empty (ALLOW_NO_CHARTJS=1 to ignore)"
    echo "! [$W×$H] Chart.js not available (network closed): chart not verified"
  else
    [[ "$points" -gt 0 && "$filled" == "$points" ]] || fail "[$W×$H] chart empty or with non-numeric values ($filled/$points)"
    ok "[$W×$H] chart with $points points"
  fi
  if [[ "$(js '!!window.LightweightCharts')" == false ]]; then
    [[ "${ALLOW_NO_LWC:-0}" == 1 ]] || fail "[$W×$H] Lightweight Charts not loaded from the CDN: no price chart (ALLOW_NO_LWC=1 to ignore, or LWC_FILE=…)"
    echo "! [$W×$H] Lightweight Charts not available (closed network): price chart not verified"
  fi

  # The backtest card against the API’s response to the same parameters as the page. It is
  # a second call, made with curl after the page’s: with BASE_URL on a
  # dashboard with live data a new bar arriving between the two gives a false error (retry).
  query="$(js 'formQuery().toString()' | python3 -c 'import json,sys; print(json.load(sys.stdin))')"
  # On opening the backtest is SPY, daily candles, 2 years, with explicit interval and period.
  [[ "$query" == "symbol=SPY&interval=1d&period=2y&short_window=20&long_window=50&initial_capital=10000&fee_bps=5&slippage_bps=0&execution=next_open&position_size_pct=100" ]] \
    || fail "[$W×$H] backtest request at opening: $query"
  curl -fs --max-time 60 "$API_URL/api/backtest?$query" -o "$OUT_DIR/backtest.json" || fail "[$W×$H] $API_URL/api/backtest?$query does not respond"
  card="$(js "$BT_LOOK")"
  check_backtest_card "[$W×$H]" "$card" "$OUT_DIR/backtest.json"
  python3 -c 'import json,sys; assert not json.loads(sys.argv[1])["advancedOpen"]' "$card" \
    || fail "[$W×$H] «Advanced options» must be closed when the page opens"
  if [[ "$(js '!!window.LightweightCharts')" == true ]]; then
    # Real click on the first row of the table (the most recent trade): the price chart goes to that stretch.
    ab scrollintoview "#trades tbody tr[data-trip]" >/dev/null
    ab click "#trades tbody tr[data-trip]" >/dev/null
    sleep 0.5
    trip="$(js '(() => { const r = priceChart.chart.timeScale().getVisibleRange(), i = Number(document.querySelector("#trades tbody tr[data-trip]").dataset.trip);
      return { range: r, want: tripWindow(lastTrips[i], priceChart.times), trip: lastTrips[i] }; })()')"
    python3 -c 'import json,sys; u=json.loads(sys.argv[1]); assert u["want"] and u["range"] == u["want"], u' "$trip" \
      || fail "[$W×$H] click on the trade row: the price chart does not show that stretch: $trip"
    ab screenshot "$OUT_DIR/prices-${W}x${H}.png" >/dev/null
    ok "[$W×$H] price chart: $(python3 -c 'import json,sys; p=json.loads(sys.argv[1])["price"]; print("%d candles, %d marks (one per order), drawdown down to %.2f%%, TradingView logo;" % (p["candles"], p["markers"], p["ddMin"]))' "$card") click on the row → the trade's stretch ($OUT_DIR/prices-${W}x${H}.png)"
  fi
  ok "[$W×$H] backtest: $(python3 -c 'import json,sys; g=json.loads(sys.argv[1]); print(g["period"], g["execution"], g["summary"], "«small sample»." if g["sample"] else "", "Trades table: %d px beyond its box; the page does not scroll sideways." % g["tradesOverflow"])' "$card")"

  check_skeletons "[$W×$H]"
  check_history "[$W×$H]" "$W" "$([[ "$W" -lt 600 ]] && echo 1 || echo 0)"
  # Console errors before the repeatable data: afterwards, the invented fingerprint deliberately leaves a 404 in the console.
  console_err="$(ab --json console | python3 -c '
import json, sys
msgs = json.load(sys.stdin)["data"]["messages"]
print(len([m for m in msgs if m.get("type") == "error" and "401" not in m.get("text", "")]))')"
  [[ "$console_err" == 0 ]] || { ab console; fail "[$W×$H] console errors: $console_err"; }
  check_same_data "[$W×$H]"
  ab console --clear >/dev/null 2>&1 || true
  # The 404 of an invented fingerprint is the API’s, word for word.
  zeros="$(printf '0%.0s' $(seq 1 64))"
  gone_code="$(curl -s --max-time 60 -o "$OUT_DIR/dataset-gone.json" -w '%{http_code}' "$API_URL/api/backtest?$query&dataset=$zeros")"
  python3 - "$SAME_DATA_GOT" "$OUT_DIR/dataset-gone.json" "$gone_code" <<'PYEOF' || fail "[$W×$H] 404 of the invented fingerprint different from the API ($gone_code)"
import json, sys
g, api, code = json.loads(sys.argv[1]), json.load(open(sys.argv[2])), sys.argv[3]
assert code == "404" and g["gone"]["text"] == "Error: " + api["detail"], (code, g["gone"]["text"], api)
PYEOF
  check_rating_and_sizing "[$W×$H]"
  check_strategies "[$W×$H]"
  check_relative_and_months "[$W×$H]"
  check_bot_results "[$W×$H]"

  # First the essentials: costs and logs open on wide screens, closed under 600 px; at 390 px
  # from the start of the backtest card to the end of the chart one scrolls at most two screens.
  # «More statistics» (opened by BT_LOOK) is closed for the measurement, as when the page opens.
  folds="$(js '(() => { const r = (id) => document.getElementById(id).getBoundingClientRect();
    const stats = document.getElementById("more-stats"), was = stats.open; stats.open = false;
    try { return { costs: document.getElementById("costs-box").open, logs: document.getElementById("logs-box").open,
             toChart: Math.round(r("chart").bottom - document.getElementById("metrics").closest("section").getBoundingClientRect().top), screen: innerHeight }; } finally { stats.open = was; } })()')"
  python3 - "$folds" "$W" <<'PYEOF' || fail "[$W×$H] cost and log boxes or chart position: $folds"
import json, sys
u, wide = json.loads(sys.argv[1]), int(sys.argv[2]) >= 600
assert u["costs"] == wide and u["logs"] == wide, u
if not wide:
    assert u["toChart"] <= 2 * u["screen"], "from the start of the card to the end of the chart more than two screens: %s" % u
print("costs and logs %s; end of the chart at %d px from the start of the card (screen %d px)"
      % ("open" if wide else "closed", u["toChart"], u["screen"]))
PYEOF
  errors="$(ab --json errors | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]["errors"]))')"
  [[ "$errors" == 0 ]] || { ab errors; fail "[$W×$H] JavaScript errors on the page: $errors"; }
  console_err="$(ab --json console | python3 -c '
import json, sys
msgs = json.load(sys.stdin)["data"]["messages"]
bad = [m for m in msgs if m.get("type") == "error" and "401" not in m.get("text", "")]
print(len(bad))')"
  [[ "$console_err" == 0 ]] || { ab console; fail "[$W×$H] console errors: $console_err"; }
  ab screenshot "$OUT_DIR/dashboard-${W}x${H}.png" >/dev/null
  ab screenshot --full "$OUT_DIR/dashboard-${W}x${H}-full.png" >/dev/null   # whole page, with «More statistics» open
  ok "[$W×$H] page without errors, screenshot in $OUT_DIR/dashboard-${W}x${H}.png (full page: …-full.png)"
done

# ------------------------------------------- Subresource Integrity
# An altered copy of Lightweight Charts with the page’s integrity: the browser does not run it.
if [[ -n "$LWC_URL" ]]; then
  rejected="$(js "new Promise(res => { const tag = document.querySelector('script[src*=\"/npm/lightweight-charts@\"]');
    const s = document.createElement('script'); s.integrity = tag.integrity; s.crossOrigin = 'anonymous';
    s.src = '${LWC_URL%/lwc.js}/lwc-altered.js'; s.onload = () => res('executed'); s.onerror = () => res('rejected');
    document.head.appendChild(s); })")"
  [[ "$rejected" == '"rejected"' ]] || fail "SRI: the altered copy of Lightweight Charts was $rejected"
  ab console --clear >/dev/null 2>&1 || true   # the rejection leaves a console error: intended
  ok "SRI active: the altered copy of Lightweight Charts (one extra comment) is rejected by the browser, the npm package's is not"
fi
# Altered Chart.js: rejected, and the page says the equity chart is missing; then the good copy redraws it.
if [[ -n "$CHARTJS_URL" ]]; then
  refused="$(js "(async () => { const real = window.Chart; window.Chart = undefined;
    const tag = document.querySelector('script[src*=\"/npm/chart.js@\"]');
    const loaded = await new Promise(res => { const s = document.createElement('script'); s.integrity = tag.integrity;
      s.crossOrigin = 'anonymous'; s.src = '${CHARTJS_URL%/chart.umd.js}/chart-altered.js';
      s.onload = () => res('executed'); s.onerror = () => res('rejected'); document.head.appendChild(s); });
    await backtest();
    const note = document.getElementById('chart-note'), seen = { loaded, note: note.hidden ? '' : note.textContent };
    window.Chart = real; await backtest();
    return { ...seen, after: document.getElementById('chart-note').hidden, chart: !!Chart.getChart('chart') }; })()")"
  python3 -c 'import json,sys; u=json.loads(sys.argv[1]); assert u["loaded"] == "rejected" and u["note"].startswith("Equity chart not available: the Chart.js library did not load") and u["after"] and u["chart"], u' "$refused" \
    || fail "Chart.js SRI: $refused"
  ab console --clear >/dev/null 2>&1 || true
  ok "SRI active for Chart.js too: altered copy rejected, the page says «$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["note"])' "$refused")»"
fi

# ------------------------------------------- Event-driven engine
# «Advanced options»: event-driven engine with fixed quantity 3; the card must say exactly what
# /api/backtest gives with the same parameters, and the costs table stays the vectorized engine’s.
ab set viewport 1280 800 >/dev/null
js '(() => { document.getElementById("bt-advanced").open = true; return true; })()' >/dev/null
ab select "#bt-engine" "events" >/dev/null
ab fill "#bt-qty" "3" >/dev/null
ab fill "#bt-stop" "1" >/dev/null      # stop with the event-driven engine: exit reasons on the page
ab fill "#bt-target" "5" >/dev/null
ab click "#bt-run" >/dev/null
ab wait --fn '!document.getElementById("bt-engine-used").hidden && !!document.querySelector("#costs table")' >/dev/null \
  || fail "event-driven engine: the card does not arrive: $(ab get text '#bt-params' 2>/dev/null)"
query="$(js 'readForm().bq.toString()' | python3 -c 'import json,sys; print(json.load(sys.stdin))')"
# With the event-driven engine the page always sends the sizing (fixed with the fixed quantity).
[[ "$query" == *"engine=events&trade_quantity=3&sizer=fixed" ]] || fail "event-driven engine: request $query"
costs_q="$(js 'readForm().q.toString()' | python3 -c 'import json,sys; print(json.load(sys.stdin))')"
[[ "$costs_q" != *engine* ]] || fail "the costs must not receive the engine: $costs_q"
curl -fs --max-time 60 "$API_URL/api/backtest?$query" -o "$OUT_DIR/backtest-events.json" || fail "$API_URL/api/backtest?$query does not respond"
js 'document.getElementById("more-stats").open = false' >/dev/null   # BT_LOOK reopens it: the check wants it closed at the start
card="$(js "$BT_LOOK")"
check_backtest_card "[events]" "$card" "$OUT_DIR/backtest-events.json"
events="$(js '({ note: document.getElementById("bt-engine-used").textContent,
  engine: document.querySelector("#bt-assumptions-body [data-field=engine]").textContent,
  sizing: document.querySelector("#bt-assumptions-body [data-field=sizing]").textContent })')"
ab set viewport 1280 800 >/dev/null
ab screenshot '#price-box' "$OUT_DIR/price-levels-1280.png" >/dev/null
python3 - "$events" "$OUT_DIR/backtest-events.json" <<'EOF' || fail "event-driven engine: notes differ from the response: $events"
import json, sys
u, body = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
assert body["assumptions"]["engine"] == "events" and body["metrics"]["trade_quantity"] == 3.0, body["assumptions"]
assert {t["quantity"] for t in body["trades"]} == {3.0} and all("order_id" not in t for t in body["trades"])
assert u["note"].startswith("Events engine: real PaperBroker orders, fixed quantity 3 at every purchase; orders rejected %d, skipped %d."
                            % (body["rejected_total"], body["skipped_total"])), u["note"]
m = body["metrics"]
assert (m["params"]["stop_loss_pct"], m["params"]["take_profit_pct"]) == (1, 5) and sum(m["exit_reasons"].values()) > 0, m.get("exit_reasons")
assert u["engine"].startswith("event-driven backtest") and u["sizing"] == "fixed quantity 3 on each purchase (TRADE_QUANTITY)", u
EOF
ab screenshot "$OUT_DIR/events-1280x800.png" >/dev/null
ok "event-driven engine with stop 1% and target 5%: card equal to /api/backtest?…&engine=events&trade_quantity=3, exit reasons $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["metrics"]["exit_reasons"])' "$OUT_DIR/backtest-events.json") ($(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["note"])' "$events")); costs without engine"
# Back to the default engine for the later tests.
ab select "#bt-engine" "vectorized" >/dev/null
ab fill "#bt-qty" "0" >/dev/null
ab fill "#bt-stop" "" >/dev/null
ab fill "#bt-target" "" >/dev/null
js '(() => { document.getElementById("bt-advanced").open = false; return backtest().then(() => true); })()' >/dev/null

# ------------------------------------------- Studies via the background computations
# A heavy study requested directly from the API (GET) keeps the studies' slot busy; meanwhile the three boxes are opened and
# a new backtest is launched. With jobs on (/api/jobs/stats) the page sends one job per study (POST /api/jobs),
# one at a time: the first waits for the slot («Waiting for another study to finish…», waiting phase) and meanwhile the heavy GETs
# get 503 (fairness to those waiting). The POSTs and each job’s outcome are counted. Without jobs (older server or
# JOBS_ENABLED=false) the page uses the GETs and no POST is sent. At the end each box has its table, equal to the API’s GET
# with the same parameters.
js '(() => { window.__jobs = { posts: 0, accepted: 0, final: [], phases: [] }; const real = window.fetch;
  window.fetch = async (u, o) => { const r = await real(u, o), url = String(u);
    if (/\/api\/jobs\?/.test(url) && o && o.method === "POST") { window.__jobs.posts++; if (r.status === 202) window.__jobs.accepted++; }
    else if (/\/api\/jobs\/[A-Za-z0-9_-]+$/.test(url) && r.ok) r.clone().json().then(b => { window.__jobs.phases.push(b.phase);
      if (["done", "failed", "cancelled"].includes(b.status)) window.__jobs.final.push(b.status); }).catch(() => {});
    return r; };
  return true; })()' >/dev/null
HEAVY="$API_URL/api/backtest/monte-carlo?symbol=BTC-USD&interval=5m&period=60d&n=2000&method=bootstrap&short_window=2&long_window=3"
BUSY_STOP="$OUT_DIR/busy.stop"
rm -f "$BUSY_STOP"
busy_loop() { local end=$((SECONDS + 30)); while (( SECONDS < end )) && [[ ! -e "$BUSY_STOP" ]]; do curl -s -o /dev/null --max-time 60 "$HEAVY"; sleep 0.2; done; }
busy_loop & HEAVY_PID=$!
sleep 0.1; busy_loop & HEAVY_PID2=$!
sleep 0.4
js '(() => { for (const id of ["study-holdout", "study-mc", "study-signal"]) document.getElementById(id).open = true; backtest(); return true; })()' >/dev/null
busy_end=$((SECONDS + 30))
while (( SECONDS < busy_end )); do
  [[ "$(js '(window.__jobs.phases.includes("waiting") || (window.__jobs.posts === 0 && document.getElementById("study-holdout-body").querySelector("table"))) ? 1 : 0')" == 1 ]] && break
  sleep 0.25
done
touch "$BUSY_STOP"
AGENT_BROWSER_DEFAULT_TIMEOUT=240000 ab wait --fn '["study-holdout","study-mc","study-signal"].every(id => { const b = document.getElementById(id + "-body"); return document.getElementById(id).getAttribute("aria-busy") !== "true" && (!!b.querySelector("table") || /Error/.test(b.textContent)); })' >/dev/null || fail "studies: the boxes do not finish: $(js "$STUDY_LOOK")"
wait "$HEAVY_PID" "$HEAVY_PID2" 2>/dev/null || true
study="$(js "$STUDY_LOOK")"
sq="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["q"])' "$study")"
# Same options as the page: «shuffle» method and horizons 1,5,20 (the form’s defaults).
curl -fs --max-time 120 "$API_URL/api/backtest/holdout?$sq" -o "$OUT_DIR/study-holdout.json" || fail "holdout from the API does not respond"
curl -fs --max-time 120 "$API_URL/api/backtest/monte-carlo?$sq&method=shuffle" -o "$OUT_DIR/study-monte-carlo.json" || fail "Monte Carlo from the API does not respond"
curl -fs --max-time 120 "$API_URL/api/backtest/signal-study?$sq&horizons=1,5,20" -o "$OUT_DIR/study-signal-study.json" || fail "the signal study does not answer from the API"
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
)" || fail "studies different from the API: $study"
jobs_seen="$(python3 - "$study" "$jobs_on" <<'PYEOF'
import json, sys
j, on = json.loads(sys.argv[1])["jobs"], sys.argv[2] == "1"
if on:
    assert j["posts"] >= 3 and j["accepted"] == j["posts"], "one accepted POST /api/jobs (202) per study: %s" % j
    assert j["final"].count("done") >= 3 and "failed" not in j["final"], "every job finished well: %s" % j
    print("%d jobs (POST /api/jobs), all finished; wait for the slot %s" % (j["posts"], "seen" if "waiting" in j["phases"] else "not seen (GET study already finished)"))
else:
    assert j["posts"] == 0, "jobs off: the page had to use the GETs: %s" % j
    print("jobs off on the server: studies with GETs")
PYEOF
)" || fail "studies: unexpected background jobs: $study"
ab scrollintoview "#study-holdout" >/dev/null
ab screenshot --full "$OUT_DIR/studies-1280x800-full.png" >/dev/null
ok "studies: $jobs_seen; $summary"
js '(() => { for (const id of ["study-holdout", "study-mc", "study-signal"]) document.getElementById(id).open = false; return true; })()' >/dev/null

# ------------------------------------------- «Cancel» of a long computation, bot that keeps going
# Slow grid (share 50%: every cell is a backtest; 40 cells) on BTC-USD 5m 60 days as a background job; if it finishes
# before it can be cancelled, holdout with the genetic search. While it computes, at 390 and 1280 px: the page does not scroll sideways,
# «Cancel» is visible (full width on the phone), /api/status answers in under 2 s and, on the local server with the key,
# «Run a cycle» (POST /api/bot/run-once) gives 200: the bot continues. Then the real click on «Cancel»: «Computation cancelled.» and
# /api/jobs/stats with no computations running within 5 s (the child process is really stopped).
if [[ "$jobs_on" == 1 ]]; then
  js '(async () => { const set = (id, v) => { document.getElementById(id).value = v; };
    set("bt-symbol", "BTC-USD"); set("bt-interval", "5m"); syncPeriods(); set("bt-period", "60d"); set("bt-size", "50");
    await backtest(true); return true; })()' >/dev/null || fail "cancel: BTC-USD 5m backtest not run"
  for vp in "390 844" "1280 800"; do
    read -r W H <<<"$vp"
    ab set viewport "$W" "$H" >/dev/null
    cancelled=""
    for study in grid holdout; do
      box="study-$study"
      js "(() => { if ('$study' === 'grid') { document.getElementById('grid-short').value = '2,3,4,5,6,7,8,9';
          document.getElementById('grid-long').value = '10,20,30,40,50'; }
        else { document.getElementById('ho-method').value = 'genetic'; syncHoldoutSeed(); }
        const b = document.getElementById('$box'); b.open = false; b.open = true; queueStudy('$study'); return true; })()" >/dev/null
      AGENT_BROWSER_DEFAULT_TIMEOUT=60000 ab wait --fn "!!document.querySelector('#$box-body .job-cancel') || !!document.querySelector('#$box-body table') || /Error/.test(document.getElementById('$box-body').textContent)" >/dev/null \
        || fail "[$W×$H] cancel: the job of study $study does not start"
      during="$(js "(() => { const c = document.querySelector('#$box-body .job-cancel'); if (!c) return null; c.scrollIntoView({ block: 'center' });
        const r = c.getBoundingClientRect(), body = document.getElementById('$box-body').getBoundingClientRect();
        return { width: Math.round(r.width), body: Math.round(body.width), visible: r.width > 0 && r.height > 0,
                 text: document.getElementById('$box-body').textContent, scrollWidth: document.documentElement.scrollWidth, innerWidth }; })()")"
      [[ "$during" == null ]] && { echo "! [$W×$H] study $study finished before it could be cancelled: trying the next one"; continue; }
      status_time="$(curl -s -o /dev/null --max-time 10 -w '%{time_total}' "$API_URL/api/status")"
      run_once=""
      if [[ -n "$API_KEY" && ( "$REMOTE" == 0 || "${ALLOW_CONTROL:-0}" == 1 ) ]]; then
        run_once="$(curl -s -o /dev/null --max-time 30 -w '%{http_code}' -X POST -H "X-API-Key: $API_KEY" "$API_URL/api/bot/run-once")"
      fi
      ab screenshot "$OUT_DIR/cancel-${W}x${H}.png" >/dev/null
      ab click "#$box-body .job-cancel" >/dev/null
      AGENT_BROWSER_DEFAULT_TIMEOUT=30000 ab wait --fn "document.getElementById('$box-body').textContent.includes('Computation cancelled.') || !!document.querySelector('#$box-body table')" >/dev/null \
        || fail "[$W×$H] cancel: study $study does not finish: $(js "document.getElementById('$box-body').textContent")"
      after="$(js "document.getElementById('$box-body').textContent")"
      if [[ "$after" != *"Computation cancelled."* ]]; then echo "! [$W×$H] study $study finished before the cancellation: trying the next one"; continue; fi
      idle=0
      for _ in $(seq 1 20); do
        [[ "$(curl -fs --max-time 5 "$API_URL/api/jobs/stats" | python3 -c 'import json,sys; print(int(json.load(sys.stdin)["running"] is False))')" == 1 ]] && { idle=1; break; }
        sleep 0.25
      done
      [[ "$idle" == 1 ]] || fail "[$W×$H] cancel: /api/jobs/stats still says a computation is running after 5 s"
      python3 - "$during" "$status_time" "$run_once" "$W" <<'PYEOF' || fail "[$W×$H] cancel: $during, /api/status ${status_time}s, run-once $run_once"
import json, sys
d, t, run_once, w = json.loads(sys.argv[1]), float(sys.argv[2]), sys.argv[3], int(sys.argv[4])
assert d["visible"] and d["scrollWidth"] <= d["innerWidth"], "«Cancel» visible and page without sideways scrolling: %s" % d
assert w > 480 or d["width"] >= d["body"] - 2, "on the phone «Cancel» at full width: %s" % d
assert t < 2, "/api/status during the computation: %.2f s" % t
assert run_once in ("", "200"), "«Run a cycle» during the computation: %s" % run_once
PYEOF
      cancelled="$study"
      ok "[$W×$H] «Cancel» on study $study: «Computation cancelled.», no computation running; during the computation /api/status in ${status_time}s$([[ -n "$run_once" ]] && echo ", «Run a cycle» $run_once"); page without sideways scrolling"
      break
    done
    [[ -n "$cancelled" ]] || fail "[$W×$H] cancel: no study lasted long enough to be cancelled"
    js '(() => { for (const id of ["study-grid", "study-holdout"]) document.getElementById(id).open = false;
      document.getElementById("ho-method").value = "grid"; syncHoldoutSeed(); return true; })()' >/dev/null
  done
  js '(async () => { const set = (id, v) => { document.getElementById(id).value = v; };
    set("bt-symbol", "SPY"); set("bt-interval", "1d"); syncPeriods(); set("bt-period", "2y"); set("bt-size", "100");
    document.getElementById("grid-short").value = document.getElementById("grid-short").defaultValue;
    document.getElementById("grid-long").value = document.getElementById("grid-long").defaultValue;
    await backtest(); return true; })()' >/dev/null
  ab set viewport 1280 800 >/dev/null
else
  echo "! background jobs off on the server: «Cancel» not tested"
fi

# ------------------------------------------- Backtest: out-of-order responses
# Two backtests one after the other, with the first one’s response (period 2y) held back 4 seconds:
# it arrives after the second’s (1y) and must not replace it, neither in the numbers nor in the costs.
# During the computation the button is busy and a click does not start another backtest.
stale="$(js "$(cat <<'EOF'
(async () => {
  const $ = (id) => document.getElementById(id), real = window.fetch, wait = (ms) => new Promise(r => setTimeout(r, ms));
  let first = true, sent = 0;
  window.fetch = async (u, o) => {
    const url = String(u), slow = url.includes("/api/backtest?") && first;
    if (url.includes("/api/backtest?")) { first = false; sent++; }
    const r = await real(u, o);
    if (slow) await wait(4000);
    return r;
  };
  const look = () => ({ params: $("bt-params").hidden ? "" : $("bt-params").textContent, metrics: $("metrics").textContent,
    costs: $("costs").textContent, period: $("bt-period-note").textContent,
    chart: window.Chart ? !!Chart.getChart("chart") : null });
  const period = $("bt-period"), was = period.value;
  period.value = "2y"; const a = backtest();
  const busy = { disabled: $("bt-run").getAttribute("aria-disabled"), label: $("bt-run").textContent };
  $("bt-run").click();                                   // click during the computation: ignored
  const clicks = sent;
  period.value = "1y"; await backtest();
  await wait(1000);                                      // the second one's costs
  const early = look();
  await a; await wait(500);                              // meanwhile the held-back response (4 s) has arrived
  const late = look();
  window.fetch = real;
  period.value = was; await backtest();
  return { busy, clicks, sent, early, late, after: { disabled: $("bt-run").getAttribute("aria-disabled"), label: $("bt-run").textContent } };
})()
EOF
)")"
python3 - "$stale" <<'EOF' || fail "backtest with out-of-order responses: $stale"
import json, sys
u = json.loads(sys.argv[1])
assert u["busy"] == {"disabled": "true", "label": "Computing…"}, u["busy"]
assert u["clicks"] == 1 and u["sent"] == 2, "a click during the computation must not start another backtest: %s" % u
assert "period 1y" in u["early"]["params"], u["early"]
assert u["late"] == u["early"], "the slow response of the first backtest changed the card"
assert u["early"]["costs"] not in ("", "—") and "Error" not in u["early"]["costs"] and "Computing" not in u["early"]["costs"], u["early"]["costs"]
assert u["early"]["chart"] in (True, None)
assert u["after"] == {"disabled": None, "label": "Run backtest"}, u["after"]
EOF
ok "backtest: the first one's response, arrived 4 s after the second's, does not replace it ($(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["late"]["params"])' "$stale")); button busy during the computation"

# ------------------------------------------ Backtest form
# wait_backtest <text expected in the «Results for…» row>: waits for the end of the computation and of the costs.
wait_backtest() {
  ab wait --fn "(() => { const t = document.getElementById('bt-params').textContent, c = document.getElementById('costs');
    if (document.getElementById('bt-run').getAttribute('aria-disabled') === 'true' || !t) return false;
    return !t.includes('$1') || !!c.querySelector('table') || /Error|unreachable|failed/.test(c.textContent); })()" >/dev/null \
    || fail "the backtest does not finish: $(ab get text '#bt-params' 2>/dev/null)"
  local row; row="$(ab get text '#bt-params')"
  [[ "$row" == *"$1"* ]] || fail "backtest: expected the row «$1», found: $row"
}
FORM='(() => { const v = (id) => document.getElementById(id).value;
  return { symbol: v("bt-symbol"), interval: v("bt-interval"), period: v("bt-period"), short_window: v("bt-short"), long_window: v("bt-long"),
           initial_capital: v("bt-capital"), fee_bps: v("bt-fee"), slippage_bps: v("bt-slippage"), execution: v("bt-exec"),
           position_size_pct: v("bt-size"), stop_loss_pct: v("bt-stop"), take_profit_pct: v("bt-target"), trailing_pct: v("bt-trailing"),
           off: [...document.getElementById("bt-period").options].filter(o => o.disabled).map(o => o.value) }; })()'
set_advanced() {  # set_advanced <capital> <fee> <slippage> <execution> [share stop target trailing]: «Advanced options»
  js "(() => { for (const [id, v] of [['bt-capital', '$1'], ['bt-fee', '$2'], ['bt-slippage', '$3'], ['bt-exec', '$4'],
    ['bt-size', '${5:-100}'], ['bt-stop', '${6:-}'], ['bt-target', '${7:-}'], ['bt-trailing', '${8:-}']]) document.getElementById(id).value = v; return true; })()" >/dev/null
}

# 1) With the 5-minute candles chosen, the periods that the API would reject cannot be chosen
#    and the period (2 years) moves to the longest allowed; the same with 1 minute and 1 hour.
ab select '#bt-interval' --by value 5m >/dev/null
five="$(js "$FORM")"
moved="$(ab get text '#bt-period-auto')"
[[ "$moved" == "Period raised to 60 days: it is the maximum with 5 minutes candles." ]] \
  || fail "the automatic period change is not stated on the page: '$moved'"
# A disabled period cannot be chosen: the browser rejects the command and the form stays as it is.
ab select '#bt-period' --by value 1y >/dev/null 2>&1 || true
tried="$(js "$FORM")"
ab select '#bt-interval' --by value 1m >/dev/null; one="$(js "$FORM")"
ab select '#bt-interval' --by value 1h >/dev/null; hour="$(js "$FORM")"
ab select '#bt-interval' --by value 1d >/dev/null; day="$(js "$FORM")"
python3 - "$five" "$tried" "$one" "$hour" "$day" <<'EOF' || fail "periods not allowed for the chosen candles: 5m=$five after the attempt=$tried 1m=$one 1h=$hour 1d=$day"
import json, sys
five, tried, one, hour, day = (json.loads(a) for a in sys.argv[1:6])
assert five["off"] == ["3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"] and five["period"] == "60d", five
assert tried["period"] == "60d", "a disabled period was chosen anyway: %s" % tried
assert one["off"] == ["1mo", "60d", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"] and one["period"] == "7d", one
assert hour["off"] == ["5y", "10y", "max"] and hour["period"] == "7d", hour
assert day["off"] == [] and day["period"] == "7d", day
EOF
ok "form: with 5m candles periods beyond 60 days cannot be chosen (2y → 60d), with 1m beyond 7 days, with 1h beyond 2 years"

# 2) Intraday backtest from the form: BTC-USD at 5 minutes over 5 days. The card is compared with
#    the API with the same parameters: dates with the time (readable) in the note, chart and trades table.
ab fill '#bt-symbol' 'BTC-USD' >/dev/null
ab select '#bt-interval' --by value 5m >/dev/null
ab select '#bt-period' --by value 5d >/dev/null
ab click '#bt-run' >/dev/null
INTRADAY_ROW="Results for BTC-USD · 5m candles · period 5d"
wait_backtest "$INTRADAY_ROW"
query="$(js 'formQuery().toString()' | python3 -c 'import json,sys; print(json.load(sys.stdin))')"
curl -fs --max-time 60 "$API_URL/api/backtest?$query" -o "$OUT_DIR/backtest-intraday.json" || fail "$API_URL/api/backtest?$query does not respond"
js 'document.getElementById("more-stats").open = false' >/dev/null   # BT_LOOK reopens it: the check wants it closed at the start
card="$(js "$BT_LOOK")"
check_backtest_card "[intraday]" "$card" "$OUT_DIR/backtest-intraday.json"
intraday="$(python3 - "$card" "$OUT_DIR/backtest-intraday.json" <<'EOF'
import json, re, sys
g, body = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
assert body["interval"] == "5m" and body["period"] == "5d" and "T" in body["metrics"]["end"], "the response is not intraday"
stamp = r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"
c = g["chart"]
if c:
    assert re.match(stamp, c["first"]) and re.match(stamp, c["last"]), (c["first"], c["last"])
    assert c["distinct"] == c["points"] > 100, c
assert g["rows"] and all(re.match(stamp, r["cells"][0]) for r in g["rows"]), g["rows"][:2]
assert bool(g["mock"]) == (body["data_source"] == "mock"), (g["mock"], body["data_source"])
print("%s chart from %s to %s (%s labels, all different); %d trade rows with the time; %s" % (
    g["period"], c["first"] if c else "?", c["last"] if c else "?", c["points"] if c else "?", len(g["rows"]),
    "warning «%s»" % g["mock"].replace("simulated data", "", 1) if g["mock"] else "data %s, no simulated-data warning" % body["data_source"]))
EOF
)" || fail "backtest intraday: $card"
ab screenshot "$OUT_DIR/dashboard-intraday.png" >/dev/null
ab screenshot --full "$OUT_DIR/dashboard-intraday-full.png" >/dev/null
ok "backtest intraday BTC-USD 5m/5d: $intraday"

# 3) Form values checked in the browser before asking for the computation: «5,5» is five and
#    a half (5.5 goes to the API); an ambiguous capital, a short SMA not smaller than the long one and an
#    empty symbol are not sent and the error is shown with the field names.
js '(() => { window.__btSent = []; window.__btFetch = window.fetch;
  window.fetch = (u, o) => { if (String(u).includes("/api/backtest")) window.__btSent.push(String(u)); return window.__btFetch(u, o); };
  document.getElementById("bt-advanced").open = true; return true; })()' >/dev/null
ab fill '#bt-fee' '5,5' >/dev/null
ab click '#bt-run' >/dev/null
wait_backtest "commission 5.5 bps"
ab fill '#bt-capital' '10.000' >/dev/null; ab fill '#bt-short' '60' >/dev/null; ab fill '#bt-symbol' '' >/dev/null
ab click '#bt-run' >/dev/null
ab wait --fn 'document.getElementById("bt-params").textContent.startsWith("Error")' >/dev/null || fail "the wrong form does not give an error: $(ab get text '#bt-params')"
ab screenshot --full "$OUT_DIR/dashboard-form-error-full.png" >/dev/null   # 390×844, «Advanced options» open
checked="$(js '(() => { window.fetch = window.__btFetch; const $ = (id) => document.getElementById(id);
  return { sent: window.__btSent, error: $("bt-params").textContent, busy: $("bt-run").getAttribute("aria-disabled"),
           invalid: ["bt-symbol", "bt-short", "bt-long", "bt-capital", "bt-fee", "bt-slippage"].filter(id => $(id).getAttribute("aria-invalid") === "true"),
           focus: document.activeElement.id, tiles: document.querySelectorAll("#metrics .metric").length,
           overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth }; })()')"
python3 - "$checked" <<'EOF' || fail "form check in the browser: $checked"
import json, sys, urllib.parse as up
u = json.loads(sys.argv[1])
assert len(u["sent"]) == 2, "only the two backtest requests with «5,5» expected (backtest and costs): %s" % u["sent"]
for url in u["sent"]:
    assert dict(up.parse_qsl(up.urlsplit(url).query))["fee_bps"] == "5.5", url
assert u["error"] == ("Error: Symbol: enter a symbol, for example SPY or BTC-USD. Short SMA must be smaller than long SMA (now 60 and 50). "
    "Initial capital: “10.000” is ambiguous. Write 10000 without a thousands separator, or 10 if you mean a decimal."), u["error"]
assert u["invalid"] == ["bt-symbol", "bt-short", "bt-capital"] and u["focus"] == "bt-symbol", (u["invalid"], u["focus"])
assert u["busy"] is None and u["tiles"] == 0, "after the error the button is free and the earlier numbers do not remain"
assert u["overflow"] <= 0, "with «Advanced options» open the page scrolls sideways by %s px" % u["overflow"]
EOF
ok "form checked in the browser: «5,5» is sent as fee_bps=5.5; wrong values are not sent ($(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["error"][:70])' "$checked")…)"
js '(() => { document.getElementById("bt-advanced").open = false; return true; })()' >/dev/null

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
curl -fs --max-time 60 "$API_URL/api/backtest?$query" -o "$STOPS_JSON" || fail "$API_URL/api/backtest?$query does not respond"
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
ab screenshot "$OUT_DIR/dashboard-stop-390.png" >/dev/null
ab screenshot --full "$OUT_DIR/dashboard-stop-390-full.png" >/dev/null   # 390×844, «Advanced options» open
ok "share 50% and stops: $stops"
ab screenshot '#price-box' "$OUT_DIR/price-levels-390.png" >/dev/null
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

# 5) «Use the bot configuration»: the form (first set to different values) takes
#    symbol and parameters from /api/status and the backtest starts with those, toward backtest and costs.
curl -fs --max-time 30 "$API_URL/api/status" -o "$OUT_DIR/status.json" || fail "$API_URL/api/status does not respond"
ab fill '#bt-symbol' 'SPY' >/dev/null; ab fill '#bt-short' '7' >/dev/null; ab fill '#bt-long' '13' >/dev/null
ab select '#bt-interval' --by value 1d >/dev/null; ab select '#bt-period' --by value 1y >/dev/null
set_advanced 123 9 9 close 75 2 4 3
js '(() => { window.__btSent = []; window.__btFetch = window.fetch;
  window.fetch = (u, o) => { if (String(u).includes("/api/backtest")) window.__btSent.push(String(u)); return window.__btFetch(u, o); };
  return true; })()' >/dev/null
ab wait --fn 'document.getElementById("bt-bot").getAttribute("aria-disabled") !== "true"' >/dev/null \
  || fail "«Use the bot configuration» stays disabled: $(ab get text '#bt-bot-note' 2>/dev/null)"
ab click '#bt-bot' >/dev/null
bot_symbol="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["symbol"].upper())' "$OUT_DIR/status.json")"
wait_backtest "Results for $bot_symbol · "
bot="$(js "(() => { const f = $FORM; window.fetch = window.__btFetch;
  return { form: f, sent: window.__btSent, note: document.getElementById('bt-bot-note').textContent, row: document.getElementById('bt-params').textContent }; })()")"
python3 - "$bot" "$OUT_DIR/status.json" $([[ "$REMOTE" == 1 ]] && echo REMOTE) <<'EOF' || fail "«Use the bot configuration»: $bot (status in $OUT_DIR/status.json)"
import json, sys, urllib.parse as up
u, s = json.loads(sys.argv[1]), json.load(open(sys.argv[2]))
p, f = s["params"], u["form"]
assert f["symbol"] == s["symbol"] and f["interval"] == p["interval"] and f["period"] == p["period"], f
for name in ("short_window", "long_window", "initial_capital", "fee_bps", "slippage_bps", "position_size_pct"):
    assert float(f[name].replace(",", ".")) == p[name], (name, f[name], p[name])   # in the form the decimals have the comma
assert f["execution"] == "next_open", f
# Bot stops (strategy_exits, or from an older state the strategy’s fields): the click brings the ones that are on
# and empties the others (they were 2, 4 and 3); the local server has them at 5 and 10.
ex = s.get("strategy_exits") if isinstance(s.get("strategy_exits"), dict) else (s.get("strategy_params") or {})
bot_stops = {k: ex.get(k) for k in ("stop_loss_pct", "take_profit_pct", "trailing_pct") if isinstance(ex.get(k), (int, float)) and ex.get(k) > 0}
fmt = lambda v: "%g" % v
assert [f[k] for k in ("stop_loss_pct", "take_profit_pct", "trailing_pct")] == [fmt(bot_stops[k]) if k in bot_stops else ""
                                                                                for k in ("stop_loss_pct", "take_profit_pct", "trailing_pct")], (f, bot_stops)
if "REMOTE" not in sys.argv[3:]:
    assert bot_stops == {"stop_loss_pct": 5, "take_profit_pct": 10}, bot_stops
# The two requests sent by the click (backtest and costs) carry the form’s values, the bot’s share included.
assert len(u["sent"]) == 2 and "/api/backtest/costs?" in u["sent"][1], u["sent"]
# In the form a decimal comma is accepted (12,5), in the request it is a dot (12.5).
want = {k: f[k] if k in ("symbol", "interval", "period", "execution") else str(float(f[k].replace(",", "."))).removesuffix(".0")
        for k in ("symbol", "interval", "period", "short_window", "long_window", "initial_capital", "fee_bps", "slippage_bps",
                  "execution", "position_size_pct")}
want.update({k: str(v).removesuffix(".0") for k, v in bot_stops.items()})
for url in u["sent"]:
    assert dict(up.parse_qsl(up.urlsplit(url).query, keep_blank_values=True)) == want, (url, want)
size = ", share invested %s%%" % ("%g" % p["position_size_pct"]) if p["position_size_pct"] != 100 else ""
assert "Bot configuration loaded: %s, %s candles, period %s%s." % (s["symbol"], p["interval"], p["period"], size) in u["note"], u["note"]
names = {"stop_loss_pct": "stop loss", "take_profit_pct": "take profit", "trailing_pct": "trailing stop"}
stops_said = " · ".join("%s %s%%" % (names[k], fmt(v)) for k, v in bot_stops.items())
assert (" Bot stops loaded: %s." % stops_said if bot_stops else " Stops cleared: stops off in the bot.") in u["note"], u["note"]
assert "the backtest 100%" not in u["note"], u["note"]
assert ("The bot buys a fixed quantity" in u["note"]) == (p.get("trade_quantity", 0) > 0), u["note"]
if p["position_size_pct"] != 100:
    assert u["row"].endswith(" · share invested %s%%." % ("%g" % p["position_size_pct"])), u["row"]
assert ("%s candles · period %s" % (p["interval"], p["period"])) in u["row"], u["row"]
EOF
ok "«Use the bot configuration»: $(python3 -c 'import json,sys; u=json.loads(sys.argv[1]); print(u["note"], "→", u["row"])' "$bot")"
# The form goes back to how it was at opening.
ab fill '#bt-symbol' 'SPY' >/dev/null; ab fill '#bt-short' '20' >/dev/null; ab fill '#bt-long' '50' >/dev/null
ab select '#bt-interval' --by value 1d >/dev/null; ab select '#bt-period' --by value 2y >/dev/null
set_advanced 10000 5 0 next_open
js 'backtest().then(() => true)' >/dev/null

# ------------------------------------- Independent sections, offline, delay
# Fake faults inside the page: the server cannot be broken on command, and so the test
# also works for a dashboard that is already online. window.__fault chooses the fault:
#   "logs500"            /api/logs answers 500
#   { late, loop }       real /api/status, but with the bot on, last cycle `late` seconds ago
#                        and a cycle interval of `loop` seconds
js "$(cat <<'EOF'
(() => {
  window.__realFetch = window.fetch;
  window.__logsCalls = 0;   // requests to /api/logs sent by the page
  window.fetch = async (u, o) => {
    const url = String(u), f = window.__fault;
    if (url.includes("/api/logs")) window.__logsCalls++;
    const json = (body, status) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    if (f === "logs500" && url.includes("/api/logs")) return json({ detail: "test fault" }, 500);
    const r = await window.__realFetch(u, o);
    if (f && f.late && url.includes("/api/status")) {
      const t = new Date(Date.now() - f.late * 1000).toISOString();
      return json({ ...(await r.json()), running: true, started_at: t, last_run_at: t, loop_interval_seconds: f.loop }, 200);
    }
    return r;
  };
  window.__look = () => {
    const state = (id) => document.getElementById(id).closest("section").dataset.state;
    const note = (id) => { const n = document.getElementById(id + "-note"); const b = n.querySelector("button"); const t = n.querySelector("time.ago");
      return { hidden: n.hidden, text: n.textContent, alert: !!n.querySelector("[role=alert]"),
               button: b ? b.tagName + ":" + b.type + ":" + b.textContent : "", ago: t ? t.textContent : "", title: t ? t.title : "" }; };
    const banner = (id) => { const b = document.getElementById(id); return b.hidden ? "" : b.textContent; };
    return { badge: document.getElementById("badge").textContent, online: navigator.onLine,
             state: { status: state("status"), account: state("account"), logs: state("logs") },
             note: { status: note("status"), account: note("account"), logs: note("logs") },
             at: { status: sections.status.at, account: sections.account.at, logs: sections.logs.at },
             offline: banner("offline-banner"), stale: banner("stale-banner"),
             focus: document.activeElement ? document.activeElement.id || document.activeElement.tagName : "",
             logs: document.getElementById("logs").textContent.length };
  };
  return true;
})()
EOF
)" >/dev/null
expect() {  # expect <what> <JSON of __look()> <Python assertions on `u`>
  python3 -c 'import json,sys; u=json.loads(sys.argv[1]); exec(sys.argv[2])' "$2" "$3" || fail "$1: $2"
}
all_ok='["status","account","logs"].every(id => document.getElementById(id).closest("section").dataset.state === "ok")'

# 1) /api/logs answers 500: only the Logs in error, status and account updated.
# refresh(true): a new load even if the periodic round’s one is still running
# (refresh() without arguments would return that one, started before the fault).
# First any logs load of the periodic round is awaited, then, in the same step, the snapshot of
# before and the fault: a round finishing after the snapshot would change the «before» logs (unstable test).
both="$(js '(async () => { if (sections.logs.pending) await sections.logs.pending;
  const before = __look(); window.__fault = "logs500";
  await new Promise(r => setTimeout(r, 20)); await refresh(true); return { before, look: __look() }; })()')"
before="$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1])["before"]))' "$both")"
look="$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1])["look"]))' "$both")"
expect "/api/logs in error 500" "$look" '
assert u["state"] == {"status": "ok", "account": "ok", "logs": "error"}, u["state"]
n = u["note"]["logs"]
assert not n["hidden"] and n["alert"] and "error 500" in n["text"] and "Log" in n["text"], n
assert n["button"] == "BUTTON:button:Retry", n["button"]
assert n["ago"].startswith("Data shown: updated ") and n["title"], n
assert u["note"]["status"]["hidden"] and u["note"]["account"]["hidden"], u["note"]
'
python3 - "$before" "$look" <<'EOF' || fail "with /api/logs in error status and account had to update anyway: $look"
import json, sys
b, u = json.loads(sys.argv[1]), json.loads(sys.argv[2])
assert u["at"]["status"] > b["at"]["status"] and u["at"]["account"] > b["at"]["account"], (b["at"], u["at"])
assert u["at"]["logs"] == b["at"]["logs"] and u["logs"] == b["logs"], "the logs loaded before must stay visible"
EOF
ok "/api/logs 500: only the Logs section in error with «Retry», status and account updated"
# Fault over and click on «Retry» in the same step. The periodic round would fix
# the logs by itself within 10 seconds, even with the button broken: for this reason one counts, inside the
# same step, the request to /api/logs sent by the click (the page sends it right away).
click="$(js '(() => { window.__fault = null;
  const b = document.querySelector("#logs-note button"), n = window.__logsCalls, s = sections.status.seq;
  b.focus(); b.click();
  return { started: window.__logsCalls - n, status: sections.status.seq - s, label: b.textContent,
           disabled: b.getAttribute("aria-disabled") === "true" || b.disabled, state: sections.logs.state }; })()')"
python3 -c 'import json,sys; u=json.loads(sys.argv[1])
assert u["started"] == 1, "the click on «Retry» did not send the logs request"
assert u["status"] == 0, "the «Retry» of the logs must not reload the status"
assert u["label"] == "Retrying…" and u["disabled"] and u["state"] == "loading", u' "$click" \
  || fail "click on «Retry»: $click"
ab wait --fn "$all_ok" >/dev/null || fail "«Retry» did not reload the logs: $(js '__look()')"
look="$(js '__look()')"
expect "after «Retry»" "$look" '
assert u["note"]["logs"]["hidden"] and u["at"]["logs"], u
assert u["focus"] == "logs", "once the button is gone the focus must go to the logs, it is on: %r" % u["focus"]
'
ok "«Retry»: the request is sent by the click, the logs return, the notice disappears and the focus goes to the logs"

# 2) Offline: notice at the top, Start says the command was not sent, then everything returns by itself.
ab fill '#apikey' '' >/dev/null     # if the emulation did not work, Start would only give a 401
ab set offline on >/dev/null
ab wait --fn '!document.getElementById("offline-banner").hidden' >/dev/null \
  || { ab set offline off >/dev/null; fail "offline: the notice at the top does not appear"; }
m="$(msg_after_click "#ctl-start")"
look="$(js 'refresh().then(() => __look())')"
# The periodic update calls the original refresh(): this counter sees only the
# call made by the "online" event.
js 'window.__onlineRefresh = 0; window.__refresh = window.refresh;
    window.refresh = function () { window.__onlineRefresh++; return window.__refresh.apply(this, arguments); }; true' >/dev/null
ab set offline off >/dev/null
[[ "$m" == *"Command not sent"* ]] || fail "Start offline had to say the command was not sent, it said: '$m'"
expect "offline" "$look" '
assert u["online"] is False and "offline" in u["offline"].lower(), u
assert u["state"] == {"status": "error", "account": "error", "logs": "error"}, u["state"]
assert all("you are offline" in u["note"][k]["text"] for k in u["note"]), u["note"]
assert u["badge"] == "—", u["badge"]
'
ok "offline: notice at the top, sections with «Retry», Start: $m"
ab wait --fn "document.getElementById('offline-banner').hidden && $all_ok" >/dev/null \
  || fail "with the network back the notice had to disappear and the data reload: $(js '__look()')"
[[ "$(js 'window.refresh = window.__refresh; window.__onlineRefresh')" -ge 1 ]] \
  || fail "with the network back the page did not reload at once (it waited for the periodic update)"
ok "network back: notice gone and sections reloaded at once"

# 3) Late bot: last cycle 10 minutes ago with 60 s cycles (threshold 3 minutes: two cycles plus the margin).
look="$(js '(async () => { window.__fault = { late: 600, loop: 60 }; await refresh(true); return __look(); })()')"
expect "late bot" "$look" '
assert u["badge"] == "LATE" and u["state"]["status"] == "stale", u
assert "3 minutes" in u["stale"], u["stale"]
n = u["note"]["status"]
assert "10 minutes ago" in n["ago"] and n["title"] and not n["alert"], n
assert u["state"]["account"] == "ok" and u["state"]["logs"] == "ok", u["state"]
'
ok "last cycle 10 minutes ago, 60 s cycles: LATE badge ($(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["stale"])' "$look"))"
# The same delay with one-hour cycles (threshold 2.5 hours) is not a delay.
look="$(js '(async () => { window.__fault = { late: 600, loop: 3600 }; await refresh(true); return __look(); })()')"
expect "one-hour cycle" "$look" 'assert u["badge"] == "RUNNING" and u["state"]["status"] == "ok" and not u["stale"], u'
js 'window.__fault = null; window.fetch = window.__realFetch; refresh(true).then(() => true)' >/dev/null
ok "the same delay with one-hour cycles: RUNNING, no notice"
errors="$(ab --json errors | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]["errors"]))')"
[[ "$errors" == 0 ]] || { ab errors; fail "JavaScript errors during the sections tests: $errors"; }

# ------------------------------------------------------------ Start / Stop
ab fill '#apikey' '' >/dev/null
m="$(msg_after_click "#ctl-start")"
[[ "$m" == "Start: Error 401"* ]] || fail "Start without a key had to give 401, it gave: '$m'"
ok "Start without a key: $m"

bot_running() {
  local body
  body="$(curl -fs --max-time 15 "$API_URL/health")" || fail "$API_URL/health does not respond (is API_URL right?)"
  python3 -c 'import json,sys; print(json.loads(sys.argv[1])["bot_running"])' "$body" 2>/dev/null \
    || fail "$API_URL/health is not the API's response: ${body:0:80}"
}

if [[ -n "$API_KEY" ]]; then
  was_running="$(bot_running)"
  if [[ "$REMOTE" == 1 && "$was_running" != True && "${ALLOW_CONTROL:-0}" != 1 ]]; then
    echo "! the remote bot is stopped: Start not tested (it would run a real cycle); ALLOW_CONTROL=1 to test it"
  else
    ab fill '#apikey' "$API_KEY" >/dev/null
    m="$(msg_after_click "#ctl-start")"
    [[ "$m" == *"started"* || "$m" == *"already running"* ]] || fail "Start with a key: '$m'"
    ok "Start with a key: $m"
    [[ "$(bot_running)" == True ]] || fail "after Start /health says the bot is stopped"
    if [[ "$was_running" == True ]]; then
      echo "! the bot was already on: Stop not tested, so as not to stop it"
    else
      # «Stop» asks for confirmation with the open positions of the last state: Cancel sends nothing.
      ab eval 'document.getElementById("msg").textContent = ""' >/dev/null
      ab click '#ctl-stop' >/dev/null
      dialog="$(ab --json dialog status | python3 -c 'import json,sys; d=json.load(sys.stdin)["data"]; print(d.get("type", ""), d.get("message", ""), sep="|")')"
      [[ "$dialog" == "confirm|Stop the bot?"* ]] || fail "«Stop» should have asked for confirmation, dialog: '$dialog'"
      ab dialog dismiss >/dev/null
      sleep 1
      [[ "$(bot_running)" == True && -z "$(ab get text '#msg' 2>/dev/null)" ]] || fail "after Cancel the bot had to stay on, with no command sent"
      ok "«Stop» asks for confirmation: ${dialog#confirm|} — Cancel: the bot stays on"
      ab click '#ctl-stop' >/dev/null
      ab dialog accept >/dev/null
      m=""
      for _ in $(seq 1 120); do
        m="$(ab get text '#msg' 2>/dev/null || true)"
        [[ -n "$m" && "$m" != *"…" ]] && break
        sleep 0.25
      done
      [[ "$m" == "Stop: "*"stopped"* ]] || fail "Stop with a key: '$m'"
      ok "Stop with a key: $m (bot stopped again as at the start)"
    fi
  fi
else
  echo "! API_KEY not set: Start/Stop with a key not tested"
fi

# ------------------------------------------------ «Run a cycle»: double tap
# Two clicks at the same instant (from the page’s script, to read the buttons' state), a real double
# click and two «human» taps at 150 and 300 ms: each time a single request, with an Idempotency-Key
# that the API accepts. A mock cycle lasts a few milliseconds: the second tap arrives when the response has already
# been received, and it is stopped by the button that stays disabled for at least 800 ms. During the command only the
# pressed button is disabled: «Stop» stays pressable. It runs a real cycle: only on the local server
# or with ALLOW_CONTROL=1.
if [[ -n "$API_KEY" && ( "$REMOTE" == 0 || "${ALLOW_CONTROL:-0}" == 1 ) ]]; then
  ab fill '#apikey' "$API_KEY" >/dev/null
  # The previous command (Stop) keeps its button disabled for at least 800 ms: we start with the buttons free.
  ab wait --fn '!["ctl-start", "ctl-stop", "ctl-run-once"].some(id => document.getElementById(id).getAttribute("aria-disabled"))' >/dev/null \
    || fail "the command buttons stay disabled"
  js '(() => { window.__runOnce = []; window.__ctlFetch = window.fetch;
    window.fetch = (u, o) => { if (String(u).includes("/api/bot/run-once")) window.__runOnce.push((o && o.headers && o.headers["Idempotency-Key"]) || null);
      return window.__ctlFetch(u, o); };
    document.getElementById("msg").textContent = ""; return true; })()' >/dev/null
  released='(() => { const m = document.getElementById("msg").textContent; return m && !m.endsWith("…") && !document.getElementById("ctl-run-once").getAttribute("aria-disabled"); })()'
  busy="$(js '(() => { const b = document.getElementById("ctl-run-once"); b.click(); b.click();
    return { sent: window.__runOnce.length, text: b.textContent,
             disabled: ["ctl-start", "ctl-stop", "ctl-run-once"].map(id => document.getElementById(id).getAttribute("aria-disabled")) }; })()')"
  ab wait --fn "$released" >/dev/null || fail "«Run a cycle» did not answer: $(ab get text '#msg' 2>/dev/null)"
  first="$(ab get text '#msg')"
  js 'document.getElementById("msg").textContent = ""; true' >/dev/null
  ab dblclick '#ctl-run-once' >/dev/null
  ab wait --fn "$released" >/dev/null || fail "double click on «Run a cycle»: no response ($(ab get text '#msg' 2>/dev/null))"
  human="$(js '(async () => {
    const b = document.getElementById("ctl-run-once"), wait = (ms) => new Promise(r => setTimeout(r, ms)), out = [];
    for (const gap of [150, 300]) {
      document.getElementById("msg").textContent = "";
      const before = window.__runOnce.length;
      b.click(); await wait(gap);
      const answered = document.getElementById("msg").textContent, disabled = b.getAttribute("aria-disabled");
      b.click();
      for (let i = 0; i < 100 && (b.getAttribute("aria-disabled") || !document.getElementById("msg").textContent); i++) await wait(50);
      out.push({ gap, sent: window.__runOnce.length - before, answeredBeforeSecondTap: !!answered && !answered.endsWith("…"), disabled });
    }
    return out; })()')"
  sent="$(js '(() => { window.fetch = window.__ctlFetch; return { keys: window.__runOnce, msg: document.getElementById("msg").textContent,
    labels: ["ctl-start", "ctl-stop", "ctl-run-once"].map(id => document.getElementById(id).textContent) }; })()')"
  python3 - "$busy" "$sent" "$first" "$human" <<'PYEOF' || fail "double tap on «Run a cycle»: $busy $sent $human"
import json, re, sys
busy, sent, first, human = json.loads(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3], json.loads(sys.argv[4])
assert busy["sent"] == 1 and busy["text"] == "Cycle running…", busy
assert busy["disabled"] == [None, None, "true"], "only the pressed button is disabled: %s" % busy["disabled"]
for h in human:
    assert h["sent"] == 1 and h["disabled"] == "true", "two taps %d ms apart: %s" % (h["gap"], h)
assert len(sent["keys"]) == 4, "four double taps had to send four requests in total: %s" % sent["keys"]
assert all(k and re.fullmatch(r"[A-Za-z0-9-]{1,64}", k) for k in sent["keys"]) and len(set(sent["keys"])) == 4, sent["keys"]
# The row says the command’s name (two commands may be in progress together).
assert re.match(r"Run a cycle: (BUY|SELL|HOLD) @ ", first) and re.match(r"Run a cycle: (BUY|SELL|HOLD) @ ", sent["msg"]), (first, sent["msg"])
assert sent["labels"] == ["▶ Start", "■ Stop", "⟳ Run a cycle"], sent["labels"]
print("; ".join("taps at %d ms: 1 request (response %s at the second tap)" % (h["gap"], "arrived earlier" if h["answeredBeforeSecondTap"] else "not yet arrived at that moment")
                for h in human))
PYEOF
  ok "double tap on «Run a cycle»: one request per double click and per two taps at 150 and 300 ms, with Idempotency-Key; Start and Stop stay active ($first)"
else
  echo "! «Run a cycle» not tried (remote dashboard: ALLOW_CONTROL=1 to run a real cycle)"
fi

echo "Dashboard smoke test passed."
