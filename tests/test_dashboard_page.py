"""Dashboard (templates/dashboard.html): each section loads on its own.

Static checks on the page and, if node is available (otherwise skipped): the pure functions (relative
dates, the «late» threshold, error texts) and the page's real script run against a fake DOM and a
fetch driven by the test (per-section errors, «Retry», out-of-order answers, slow server, timeout).
The backtest card is tested the same way
evaluated period, execution rule, pending order,
per-trade statistics, small-sample warning, trade table; and the backtest form
allowed candles and period, advanced options, «Use the bot configuration», dates
with the time in intraday, simulated-data warning, maximum time. The real browser is tested by
tools/smoke_dashboard.sh and tools/smoke_static.sh.
"""

import html
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parent.parent / "templates" / "dashboard.html").read_text(encoding="utf-8")
# The page's script (the last one: the other two are Chart.js and config.js, without a body).
SCRIPT = re.findall(r"<script>(.*?)</script>", HTML, re.S)[-1]


def function_body(name: str) -> str:
    """Body of `function name(...) { ... }` in the script, counting the braces."""
    m = re.search(rf"(?:async\s+)?function {re.escape(name)}\([^)]*\)\s*\{{", SCRIPT)
    assert m, f"function {name} not found"
    depth, i = 1, m.end()
    while depth:
        depth += {"{": 1, "}": -1}.get(SCRIPT[i], 0)
        i += 1
    return SCRIPT[m.end():i - 1]


# ------------------------------------------------------------ Sections
def test_load_section_has_the_five_states():
    code = function_body("loadSection") + function_body("setState")
    for state in ("idle", "loading", "ok", "error", "stale"):
        assert f'"{state}"' in code, f"status {state} missing"
    # An error must not leave loadSection: it would stop the other sections.
    assert "catch" in function_body("loadSection")


def test_status_account_and_logs_are_separate_sections():
    for section in ("status", "account", "logs"):
        assert f'loadSection("{section}"' in SCRIPT, f"section {section} does not go through loadSection"
        assert f'id="{section}-note"' in HTML, f"missing space for the notice of section {section}"
    # refresh() no longer downloads or draws anything by itself, all inside a single try.
    refresh = function_body("refresh")
    assert "try" not in refresh and "apiGet" not in refresh and "innerHTML" not in refresh
    assert "Refresh error" not in HTML
    # The two requests live in different functions: if one fails the other does not notice.
    assert '"/api/status"' in function_body("loadBot") and '"/api/logs"' not in function_body("loadBot")
    assert '"/api/logs"' in function_body("loadLogs") and '"/api/status"' not in function_body("loadLogs")


def test_refresh_is_global_and_returns_a_promise():
    # tools/smoke_static.sh does `refresh().then(...)`.
    assert re.search(r"^function refresh\(", SCRIPT, re.M)
    assert "return Promise.all(" in function_body("refresh")
    assert re.search(r"setInterval\(refresh,", SCRIPT)


def test_failed_section_shows_an_alert_and_a_real_retry_button():
    code = function_body("setState")
    assert 'createElement("button")' in code and 'type = "button"' in code and '"Retry"' in code
    assert '"role", "alert"' in code
    assert "retry(id)" in code and "RETRY[id]" in function_body("retry")
    for section in ("status", "account", "logs"):
        assert re.search(rf"RETRY\.{section}\s*=", SCRIPT), f"«Retry» does not know what to reload for {section}"


# ------------------------------------------------------------ Offline
def test_offline_banner_and_listeners():
    assert re.search(r'<div id="offline-banner"[^>]*role="alert"[^>]*hidden', HTML)
    assert re.search(r'addEventListener\("offline",', SCRIPT)
    online = re.search(r'addEventListener\("online",(.*?)\);\n', SCRIPT, re.S)
    assert online and "refresh(true)" in online.group(1), "when the network returns the page must reload"
    assert "navigator.onLine === false" in function_body("showOffline")
    assert "offline" in function_body("showOffline").lower()


# --------------------------------------------------------- Start / Stop
def test_control_handles_network_errors():
    body = function_body("control")
    assert "try {" in body and "catch" in body
    assert body.index("try {") < body.index("fetch("), "the request must be inside the try"
    assert body.index("fetch(") < body.index("catch"), "the request must be inside the try"
    assert "Command not sent" in body
    assert "refresh(true)" in body
    assert re.search(r'<div id="msg"[^>]*(role="status"|aria-live)', HTML)


# ------------------------------------------------- Things not to break
@pytest.mark.parametrize("element_id", [
    "badge", "status", "account", "logs", "msg", "metrics", "costs", "controls",
    "apikey-box", "static-controls", "chart",
])
def test_ids_used_by_the_smoke_tests_are_still_there(element_id):
    assert HTML.count(f'id="{element_id}"') == 1


def test_month_names_of_the_monthly_table_are_in_english():
    names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    assert f"const MONTHS = {json.dumps(names)};" in HTML


def test_badge_texts_and_metric_labels_are_unchanged():
    for text in ('"ACTIVE"', '"LATE"', '"Return %"', '"Trades"', '"Data"'):
        assert text in SCRIPT, text
    assert 'class="metric"' in SCRIPT


def test_dates_are_relative_with_the_full_date_in_the_tooltip():
    assert 'title="${esc(fullDate(iso))}"' in function_body("ago")
    # The title alone is only visible with the mouse: the date also opens with focus (keyboard, touch).
    assert 'tabindex="0"' in function_body("ago")
    assert re.search(r"time\.ago:focus::after\s*\{[^}]*attr\(title\)", HTML)
    assert 'ago(s.written_at, "updated ")' in function_body("drawStatus")
    assert '"State written": s.written_at' not in SCRIPT


# ------------------------------------------------------ Pure functions
PURE = re.search(r"// --- pure functions: start.*?\n(.*?)// --- pure functions: end ---", SCRIPT, re.S)
NOW = "2026-11-28T12:00:00Z"


def run_js(expression: str):
    assert PURE, "block of pure functions not found"
    code = PURE.group(1) + f"""
const NOW = Date.parse("{NOW}");
const back = (seconds) => new Date(NOW - seconds * 1000).toISOString();
console.log(JSON.stringify({expression}));
"""
    # From a file and not with «node -e»: the block of pure functions exceeds the 128 KB that a single argument can have.
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as f:
        f.write(code)
    try:
        out = subprocess.run(["node", f.name], capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(f.name)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


@needs_node
@pytest.mark.parametrize("seconds, expected", [
    (0, "a few seconds ago"), (59, "a few seconds ago"),
    (60, "1 minute ago"), (12 * 60, "12 minutes ago"), (3599, "59 minutes ago"),
    (3600, "1 hour ago"), (3 * 3600 + 300, "3 hours ago"), (24 * 3600 - 1, "23 hours ago"),
    (24 * 3600, "1 day ago"), (3 * 24 * 3600, "3 days ago"),
    (-300, "a few seconds ago"),   # server clock ahead: not «in 5 minutes»
])
def test_time_ago(seconds, expected):
    assert run_js(f"timeAgo(back({seconds}), NOW)") == expected


@needs_node
def test_time_ago_of_something_that_is_not_a_date():
    assert run_js('[timeAgo(null, NOW), timeAgo("", NOW), timeAgo("bogus", NOW), timeAgo(undefined, NOW)]') == [None] * 4


@needs_node
def test_stale_limit():
    hour = 3600 * 1000
    assert run_js("""[
      staleLimitMs({ mode: "github-actions", loop_interval_seconds: 60 }),
      staleLimitMs({ loop_interval_seconds: 60 }),
      staleLimitMs({ loop_interval_seconds: 10 }),
      staleLimitMs({ loop_interval_seconds: 3600 }),
      staleLimitMs({}),
    ]""") == [3 * hour, 180_000, 120_000, 2.5 * hour, 120_000]
    # The threshold is stated by default: «for more than 12 minutes» stays true even for 12 and a half.
    assert run_js("[duration(3 * 3600e3), duration(120000), duration(7200e3), duration(5400e3), duration(750e3)]") == \
        ["3 hours", "2 minutes", "2 hours", "90 minutes", "12 minutes"]


@needs_node
def test_stale_without_a_server_is_three_hours_from_the_state_file():
    actions = '{ mode: "github-actions", running: true, last_run_at: back(60), written_at: back(%d) }'
    assert run_js(f"staleSince({actions % (3 * 3600 - 60)}, NOW)") is None
    late = run_js(f"staleSince({actions % (3 * 3600 + 1)}, NOW)")
    assert late["limitMs"] == 3 * 3600 * 1000 and late["at"] == run_js(f"back({3 * 3600 + 1})")
    # Bot off (BOT_ENABLED=false): a stale status is normal.
    assert run_js('staleSince({ mode: "github-actions", running: false, written_at: back(99999) }, NOW)') is None
    assert run_js("[staleSince(null, NOW), staleSince({ running: true }, NOW)]") == [None, None]


@needs_node
def test_stale_with_the_server_is_two_cycles_since_the_last_one():
    server = "{ running: true, loop_interval_seconds: %d, last_run_at: %s, started_at: %s }"
    # Two intervals plus a margin: a cycle that lasts as long as the interval (signs of life every
    # 2 × 60 s) must not make the badge flash.
    assert run_js(f"staleSince({server % (60, 'back(119)', 'back(9000)')}, NOW)") is None
    assert run_js(f"staleSince({server % (60, 'back(135)', 'back(9000)')}, NOW)") is None
    late = run_js(f"staleSince({server % (60, 'back(600)', 'back(9000)')}, NOW)")
    assert late["limitMs"] == 180_000 and late["at"] == run_js("back(600)")
    assert run_js(f"staleSince({server % (3600, 'back(600)', 'back(9000)')}, NOW)") is None
    # Just restarted: the last cycle is stale, but the first of the new run must still finish.
    assert run_js(f"staleSince({server % (60, 'back(9000)', 'back(30)')}, NOW)") is None
    assert run_js(f"staleSince({server % (60, 'null', 'back(30)')}, NOW)") is None
    assert run_js(f"staleSince({server % (60, 'null', 'back(600)')}, NOW)")["at"] == run_js("back(600)")
    assert run_js("staleSince({ running: false, loop_interval_seconds: 60, last_run_at: back(9000) }, NOW)") is None


@needs_node
def test_error_text():
    assert run_js("""[
      errorText({ kind: "network", message: "network or server unreachable" }),
      errorText({ kind: "network", message: "network or server unreachable" }, false),
      errorText({ kind: "timeout", message: "no response within 15 seconds" }),
      errorText({ kind: "timeout", message: "no response within 15 seconds" }, false),
      errorText({ kind: "http", message: "error 500: failure" }),
      errorText({ kind: "http", message: "error 500" }, false),   // offline does not hide a 500
      errorText(new TypeError("Cannot read properties of undefined (reading 'short_window')")),
      errorText("bogus"),
    ]""") == ["network or server unreachable", "you are offline", "no response within 15 seconds", "you are offline",
              "error 500: failure", "error 500", "invalid response", "invalid response"]


@needs_node
def test_page_script_is_valid_javascript(tmp_path):
    f = tmp_path / "dashboard.js"
    f.write_text(SCRIPT, encoding="utf-8")
    out = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr


# ------------------------------------------- The real page, with a fake DOM
# The page's script runs in node inside a context with a minimal DOM, a fetch whose
# answers arrive when the test decides, and fake timers (the periodic round is tick(),
# timeouts fire with fireTimers()). Each test is an async function that returns JSON.
HARNESS = r"""
const vm = require("vm");
const SCRIPT = require("fs").readFileSync(process.argv[2], "utf-8");
// Values and attributes written in the page's HTML (the fields' value, the canvas aria-label).
const DEFAULTS = JSON.parse(require("fs").readFileSync(require("path").join(require("path").dirname(process.argv[2]), "defaults.json"), "utf-8"));

function makePage({ online = true, staticSite = false, chartLib = true, lwcLib = true, wide = true, saved = {}, confirmAnswer = true, crypto = undefined, apis = null,
                   local = "empty", localSaved = {}, quotaChars = Infinity, jobs = "off", skeleton = "auto" } = {}) {
  const els = {}, calls = [], timers = [], winListeners = {};
  let interval = null, now = Date.now(), timerId = 0;
  const net = { online, confirm: confirmAnswer };
  class El {
    constructor(tag, id = "") { Object.assign(this, { tagName: tag.toUpperCase(), id, children: [], _text: "", _html: "",
      attrs: {}, dataset: {}, hidden: false, className: "", value: "", style: {}, listeners: {}, type: "", disabled: false }); }
    get options() { return this.children; }   // <select>: the options are the children added with append()
    get textContent() { return this.children.length ? this.children.map(c => c.textContent).join("") : this._html ? this._html.replace(/<[^>]*>/g, "") : this._text; }
    set textContent(v) { this.children = []; this._html = ""; this._text = String(v);
      if ([...(this.times || []), ...(this.inner || [])].includes(doc.activeElement)) doc.activeElement = null;
      this.times = []; this.inner = []; }
    get innerHTML() { return this._html; }
    set innerHTML(v) { this.children = []; this._text = ""; this._html = String(v); this.writes = (this.writes || 0) + 1;
      // the element with focus is gone
      if ([...(this.times || []), ...(this.inner || [])].includes(doc.activeElement)) doc.activeElement = null;
      // The dates (<time class="ago">) of the markup become real elements: they are needed for focus.
      this.times = [...this._html.matchAll(/<time class="ago"[^>]*datetime="([^"]*)"/g)].map(m => {
        const t = new El("time"); t.attrs.datetime = m[1]; return t; });
      // Also the markup elements that have an id (new on every write, scrollLeft 0): they serve scrolling and focus.
      this.inner = [...this._html.matchAll(/<(\w+)\b([^>]*)>/g)].filter(m => /\sid="[^"]*"/.test(m[2])).map(m => {
        const e = new El(m[1], m[2].match(/\sid="([^"]*)"/)[1]), cls = m[2].match(/\sclass="([^"]*)"/);
        e.className = cls ? cls[1] : ""; e.scrollLeft = 0; return e; }); }
    append(...kids) { this.children.push(...kids); }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(type, f) { (this.listeners[type] = this.listeners[type] || []).push(f); }
    click() { (this.listeners.click || []).forEach(f => f({})); }
    focus() { doc.activeElement = this; }
    closest() { return this.section || (this.section = new El("section")); }
    contains(other) { return other === this || this.children.some(c => c.contains(other)) || (this.times || []).includes(other)
      || (this.inner || []).includes(other); }
    querySelector(sel) {
      const hit = (e) => sel === "button" ? e.tagName === "BUTTON" : sel === "[role=alert]" ? e.attrs.role === "alert" : false;
      for (const c of this.children) { if (hit(c)) return c; const deep = c.querySelector(sel); if (deep) return deep; }
      return null;
    }
    querySelectorAll(sel) { return sel === "time.ago" ? this.times || [] : sel === "[id]" ? this.inner || []
      : sel === ".scroll[id]" ? (this.inner || []).filter(e => /(^|\s)scroll(\s|$)/.test(e.className)) : []; }
  }
  const doc = { baseURI: "http://page.test/", activeElement: null, head: new El("head"), hidden: false, addEventListener() {},
    getElementById: (id) => els[id] || (els[id] = new El("div", id)),
    querySelectorAll: () => [], createElement: (tag) => new El(tag) };
  // real sessionStorage (a map) holding `saved`; localStorage stays empty. window.confirm()
  // answers `confirmAnswer` and remembers the questions; matchMedia says whether the screen is wide (≥ 600 px).
  const memory = new Map(Object.entries(saved));
  const store = { getItem: (k) => (memory.has(k) ? memory.get(k) : null), setItem: (k, v) => memory.set(k, String(v)), removeItem: (k) => memory.delete(k) };
  const empty = { getItem: () => null, setItem() {}, removeItem() {} };
  // localStorage (backtest history): `local` "empty" (nothing is kept), "real" (a map holding
  // `localSaved`; beyond `quota.chars` characters setItem throws QuotaExceededError like a full browser) or
  // "denied" (reading window.localStorage throws SecurityError, as with blocked cookies).
  const localMap = new Map(Object.entries(localSaved)), quota = { chars: quotaChars };
  const realLocal = { getItem: (k) => (localMap.has(k) ? localMap.get(k) : null), removeItem: (k) => localMap.delete(k),
    setItem: (k, v) => { v = String(v); if (v.length > quota.chars) { const e = new Error("quota"); e.name = "QuotaExceededError"; e.code = 22; throw e; }
      localMap.set(k, v); } };
  const asked = [];
  // Fake Chart.js: keeps the configuration it receives, so the tests read the markers,
  // segment colors and tooltip texts that the real chart would draw.
  const charts = [];
  class FakeChart { constructor(canvas, config) { this.canvas = canvas; this.config = config; this.destroyed = false; charts.push(this); }
    destroy() { this.destroyed = true; } }
  // Fake Lightweight Charts: checks what the real library would reject (non-increasing times, out-of-order markers
  // or a marker on a time without a candle) and keeps series, panes, markers and visible range for the tests.
  const lwcCharts = [];
  // Horizontal lines (pivots): createPriceLine / removePriceLine like the real library.
  const FakeLWC = { CandlestickSeries: "Candlestick", LineSeries: "Line", AreaSeries: "Area", LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
    createChart(el, opts) {
      const c = { el, opts, series: [], removed: false, range: null, fitted: 0, factors: [],
        addSeries(type, o = {}, pane = 0) {
          const s = { type, opts: o, pane, data: [], markers: null, priceLines: [], primitives: [],
            attachPrimitive(p) { this.primitives.push(p); }, priceToCoordinate: (v) => 1000 - v, setData(d) {
            d.forEach((x, i) => { if (!Number.isInteger(x.time) || (i && x.time <= d[i - 1].time)) throw new Error("times not strictly increasing"); });
            this.data = d; },
            createPriceLine(o) { if (!Number.isFinite(o.price)) throw new Error("invalid price"); const l = { opts: o }; this.priceLines.push(l); return l; },
            removePriceLine(l) { const i = this.priceLines.indexOf(l); if (i < 0) throw new Error("unknown line"); this.priceLines.splice(i, 1); } };
          c.series.push(s); return s; },
        panes() { const n = Math.max(0, ...c.series.map(s => s.pane)) + 1;
          return Array.from({ length: n }, (_, i) => ({ setStretchFactor: (f) => { c.factors[i] = f; } })); },
        timeScale() { return { fitContent: () => { c.fitted++; }, setVisibleRange: (r) => { c.range = r; },
          logicalToCoordinate: (i) => i * 10 + 5 }; },
        remove() { c.removed = true; } };
      lwcCharts.push(c); return c; },
    createSeriesMarkers(series, markers) {
      const times = new Set(series.data.map(x => x.time));
      markers.forEach((m, i) => { if (!times.has(m.time)) throw new Error("marker without a candle");
        if (i && m.time < markers[i - 1].time) throw new Error("marker out of order"); });
      series.markers = markers;
      return { markers: () => markers, setMarkers: (m) => { series.markers = m; } }; } };
  const ctx = { ...(chartLib ? { Chart: FakeChart } : {}), ...(lwcLib ? { LightweightCharts: FakeLWC } : {}), document: doc, navigator: { get onLine() { return net.online; } }, localStorage: empty, sessionStorage: store,
    confirm: (text) => { asked.push(text); return net.confirm; }, crypto,
    matchMedia: (q) => ({ matches: q === "(min-width: 600px)" ? wide : false }),
    console, URL, URLSearchParams, AbortController,
    addEventListener: (type, f) => { (winListeners[type] = winListeners[type] || []).push(f); },
    setInterval: (f, ms) => { interval = { f, ms }; return 1; },
    // The skeletons' minimum (300 ms) and the paint pause before Python computes (50 ms) pass by themselves, unless
    // `skeleton` is "manual" (the test fires them): otherwise every scenario would stop on them.
    setTimeout: (f, ms) => { if (skeleton !== "manual" && (ms === 300 || ms === 50)) { setImmediate(f); return ++timerId; }
      timers.push({ f, ms, id: ++timerId }); return timerId; },
    clearTimeout: (id) => { const i = timers.findIndex(t => t.id === id); if (i >= 0) timers.splice(i, 1); },
    fetch: (url, opts = {}) => new Promise((resolve, reject) => {
      const call = { url: String(url), opts, resolve, reject, done: false };
      calls.push(call);
      // Background jobs: with `jobs` "off" (default) /api/jobs/stats answers 404 at once, like an older
      // server, and the studies stay on GET; with "manual" the test gives the answer.
      if (jobs === "off" && call.url.includes("/api/jobs/stats")) {
        call.done = true; resolve({ ok: false, status: 404, json: async () => ({ detail: "Not Found" }) }); return; }
      if (opts.signal) opts.signal.addEventListener("abort", () => {
        if (call.done) return;
        call.done = true; const e = new Error("aborted"); e.name = "AbortError"; reject(e); });
    }),
    __now: () => now };
  if (local === "real") ctx.localStorage = realLocal;
  if (local === "denied") Object.defineProperty(ctx, "localStorage", { get() { const e = new Error("access denied"); e.name = "SecurityError"; throw e; } });
  ctx.window = ctx;
  if (staticSite) ctx.QTS_STATIC = { pyodide: "http://page.test/pyodide/", actions_url: "" };
  if (apis) ctx.QTS_APIS = apis;   // more than one server (config.js in VM mode): the VM first, then Render
  for (const [id, value] of Object.entries(DEFAULTS.values)) doc.getElementById(id).value = value;
  for (const [id, attrs] of Object.entries(DEFAULTS.attrs)) Object.assign(doc.getElementById(id).attrs, attrs);
  for (const id of DEFAULTS.hidden) doc.getElementById(id).hidden = true;
  vm.createContext(ctx);
  vm.runInContext("Date.now = () => __now();", ctx);
  vm.runInContext(SCRIPT, ctx);

  const settle = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r)); };
  const open = (part) => calls.filter(c => !c.done && c.url.includes(part));
  // Answers the oldest open request to `part` (or the one at index `nth`).
  const respond = async (part, status, body, { json = true, nth = 0 } = {}) => {
    const call = open(part)[nth];
    if (!call) throw new Error("no open request to " + part);
    call.done = true;
    call.resolve({ ok: status >= 200 && status < 300, status, json: async () => { if (!json) throw new SyntaxError("Unexpected token <"); return body; } });
    await settle();
  };
  const fail = async (part) => {
    const call = open(part)[0];
    if (!call) throw new Error("no open request to " + part);
    call.done = true; call.reject(new TypeError("Failed to fetch")); await settle();
  };
  const el = (id) => doc.getElementById(id);
  const note = (id) => { const n = el(id + "-note"), b = n.querySelector("button");
    return { hidden: n.hidden, text: n.textContent, alert: (n.querySelector("[role=alert]") || {}).textContent || "",
             button: b ? b.textContent : null, disabled: b ? b.getAttribute("aria-disabled") === "true" || !!b.disabled : null }; };
  const look = () => ({
    state: Object.fromEntries(["status", "account", "logs"].map(id => [id, vm.runInContext(`sections.${id} ? sections.${id}.state : "idle"`, ctx)])),
    shown: Object.fromEntries(["status", "account", "logs"].map(id => [id, el(id).closest().dataset.state])),
    note: Object.fromEntries(["status", "account", "logs"].map(id => [id, note(id)])),
    badge: el("badge").textContent, badgeClass: el("badge").className,
    stale: el("stale-banner").hidden ? "" : el("stale-banner").textContent,
    offline: el("offline-banner").hidden ? "" : el("offline-banner").textContent,
    status: el("status").textContent, statusHtml: el("status").innerHTML, account: el("account").textContent,
    logs: el("logs").textContent, msg: el("msg").textContent,
    focus: doc.activeElement ? doc.activeElement.id : null,
    focusTime: doc.activeElement && doc.activeElement.tagName === "TIME" ? doc.activeElement.getAttribute("datetime") : null,
    writes: Object.fromEntries(["status", "account"].map(id => [id, el(id).writes || 0])),
    sent: Object.fromEntries(["/api/status", "/api/logs", "state/status.json", "state/logs.json"].map(p => [p, calls.filter(c => c.url.includes(p)).length])),
    open: Object.fromEntries(["/api/status", "/api/logs"].map(p => [p, open(p).length])),
    markup: [...Object.values(els), ...Object.values(els).flatMap(e => e.children)].map(e => e.innerHTML).join("\n"),
  });
  // The backtest card: text, markup and visibility of each of its pieces.
  const BT_IDS = ["metrics", "bt-params", "bt-period-note", "bt-execution", "bt-stops", "bt-pending", "bt-sample", "more-stats-body",
                  "trades", "trades-summary", "trades-more", "costs", "bt-run", "bt-mock", "bt-bot", "bt-bot-note", "bt-period-auto",
                  "metrics-more", "bt-bench-note", "bt-assumptions", "bt-assumptions-body", "bt-engine-used", "price-note", "price-wrap",
                  "trades-hint"];
  const bt = () => ({ ...Object.fromEntries(BT_IDS.map(id => [id, { text: el(id).textContent, html: el(id).innerHTML, hidden: !!el(id).hidden,
    busy: el(id).getAttribute("aria-disabled") === "true", expanded: el(id).getAttribute("aria-expanded"), cls: el(id).className }])),
    cardBusy: el("metrics").closest().getAttribute("aria-busy") });
  // The backtest form: value of each field and periods that cannot be selected.
  const FORM = { symbol: "bt-symbol", interval: "bt-interval", period: "bt-period", short_window: "bt-short", long_window: "bt-long",
                 initial_capital: "bt-capital", fee_bps: "bt-fee", slippage_bps: "bt-slippage", execution: "bt-exec",
                 position_size_pct: "bt-size", stop_loss_pct: "bt-stop", take_profit_pct: "bt-target", trailing_pct: "bt-trailing",
                 engine: "bt-engine", trade_quantity: "bt-qty" };
  const form = () => ({ ...Object.fromEntries(Object.entries(FORM).map(([k, id]) => [k, el(id).value])),
    disabled: el("bt-period").options.filter(o => o.disabled).map(o => o.value),
    options: Object.fromEntries(["bt-interval", "bt-period", "bt-exec"].map(id => [id, el(id).options.map(o => [o.value, o.textContent])])) });
  // Parameters of request number `nth` (among all, closed ones too) to `part`.
  const query = (part, nth = -1) => { const c = calls.filter(c => c.url.includes(part)).at(nth);
    return c ? Object.fromEntries(new URL(c.url, "http://api.test").searchParams.entries()) : null; };
  const change = (id, value) => { el(id).value = value; (el(id).listeners.change || []).forEach(f => f({})); };
  const input = (id, value) => { el(id).value = value; (el(id).listeners.input || []).forEach(f => f({})); };
  // Form fields marked as wrong (aria-invalid).
  const invalid = () => Object.entries(FORM).filter(([, id]) => el(id).getAttribute("aria-invalid") === "true").map(([k]) => k);
  // The chart on the page (the last one not destroyed), read from the configuration given to Chart.
  const chart = () => {
    const mine = charts.filter(c => c.canvas === el("chart")), live = mine.filter(c => !c.destroyed);
    if (!live.length) return { live: 0, made: mine.length };
    const c = live[live.length - 1].config, d = c.data.datasets[0], o = c.options, n = d.data.length;
    const each = (f) => Array.from({ length: n }, (_, i) => f(i));
    return { live: live.length, made: charts.length, labels: c.data.labels, equity: d.data, benchmark: c.data.datasets[1].data,
      radius: d.pointRadius, style: d.pointStyle, rotation: d.pointRotation, fill: d.pointBackgroundColor, border: d.pointBorderColor,
      line: each(i => i === 0 ? null : d.segment.borderColor({ p1DataIndex: i }) ?? "blue"),
      dash: each(i => i === 0 ? null : !!d.segment.borderDash({ p1DataIndex: i })),
      tips: each(i => o.plugins.tooltip.callbacks.afterBody([{ dataIndex: i }])),
      title: o.plugins.tooltip.callbacks.title ? o.plugins.tooltip.callbacks.title([{ label: c.data.labels[0] }]) : null,
      xTitle: o.scales.x.title || null,
      label: o.plugins.tooltip.callbacks.label({ dataset: { label: "Strategy SPY" }, parsed: { y: 9589.57 } }),
      tick: o.scales.y.ticks.callback(13000), aria: el("chart").getAttribute("aria-label") };
  };
  // Answers the backtest started when the page opened (or the one just requested) and the costs.
  const backtested = async (body, status = 200) => {
    await respond("/api/backtest", status, body);
    if (status === 200 && open("/api/backtest/costs").length) await respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] });
    return bt();
  };
  // The price chart on the page (the last one not removed), from the configuration given to the fake Lightweight Charts.
  const lwc = () => {
    const live = lwcCharts.filter(c => !c.removed);
    if (!live.length) return { live: 0, made: lwcCharts.length };
    const c = live[live.length - 1], by = (t) => c.series.filter(s => s.type === t);
    const candles = by("Candlestick")[0];
    return { live: live.length, made: lwcCharts.length, opts: c.opts, range: c.range, fitted: c.fitted, factors: c.factors,
      candles: candles ? candles.data : [], markers: candles ? candles.markers : null,
      priceLines: candles ? candles.priceLines.map(l => l.opts) : [],
      lines: by("Line").map(s => ({ title: s.opts.title, pane: s.pane, data: s.data })),
      area: by("Area").map(s => ({ title: s.opts.title, pane: s.pane, data: s.data, tick: s.opts.priceFormat.formatter(-12.345) })),
      aria: el("price-box").getAttribute("aria-label"), primitives: candles ? candles.primitives.length : 0,
      autoscale: !!candles && candles.primitives.some(p => "autoscaleInfo" in p),
      legend: !el("price-levels-legend").hidden };
  };
  // Draws the levels primitive of the chart on the page on a fake canvas `width` pixels wide.
  const drawLevels = (width = 1000) => {
    const candles = lwcCharts.filter(c => !c.removed).at(-1).series.find(s => s.type === "Candlestick");
    const primitive = candles.primitives[0], paths = [];
    let path = [];
    const context = { save() {}, restore() {}, beginPath() { path = []; }, moveTo: (x, y) => path.push(["M", x, y]),
      lineTo: (x, y) => path.push(["L", x, y]), stroke() { paths.push({ color: this.strokeStyle, width: this.lineWidth, path }); } };
    primitive.paneViews()[0].renderer().draw({ useMediaCoordinateSpace: (f) => f({ context, mediaSize: { width, height: 400 } }) });
    return { paths, painted: primitive.painted };
  };
  // The comparison chart in the history (canvas#history-chart): the datasets as Chart.js receives them.
  const historyChart = () => {
    const mine = charts.filter(c => c.canvas === el("history-chart")), live = mine.filter(c => !c.destroyed);
    if (!live.length) return { live: 0, made: mine.length };
    const c = live[live.length - 1].config;
    return { live: live.length, made: mine.length, type: c.type, labels: c.data.labels,
      datasets: c.data.datasets.map(d => ({ label: d.label, data: d.data, color: d.borderColor, dash: d.borderDash, spanGaps: d.spanGaps, radius: d.pointRadius })),
      aria: el("history-chart").getAttribute("aria-label"), tick: c.options.scales.y.ticks.callback(-1.5),
      tip: c.options.plugins.tooltip.callbacks.label({ dataset: { label: "Run 1" }, parsed: { y: 2.346 } }) };
  };
  return { ctx, el, look, respond, fail, settle, open, net, bt, backtested, chart, lwc, drawLevels, form, query, change, input, invalid, memory, asked, calls,
    localMap, quota, historyChart,
    // Pivot lines left on every price chart made so far (removed ones too).
    pivotLinesLeft: () => lwcCharts.map(c => { const k = c.series.find(x => x.type === "Candlestick"); return k ? k.priceLines.length : 0; }),
    sentTo: (part) => calls.filter(c => c.url.includes(part)).length,
    timers: () => timers.map(t => t.ms),
    run: (code) => vm.runInContext(code, ctx),
    // Backtest requested by the user («Run backtest» button), with its answer and the costs.
    userRun: async (body, status = 200) => { el("bt-run").click(); await settle(); return backtested(body, status); },
    tick: async () => { interval.f(); await settle(); },
    intervalMs: () => interval.ms,
    fireTimers: async () => { for (const t of timers.splice(0)) t.f(); await settle(); },
    // Only the timers of `ms` milliseconds (for example the per-attempt time, not the overall limit).
    fireTimersOf: async (ms) => { const due = timers.filter(t => t.ms === ms);
      for (const t of due) timers.splice(timers.indexOf(t), 1);
      for (const t of due) t.f(); await settle(); },
    advance: (seconds) => { now += seconds * 1000; },
    isoAgo: (seconds) => new Date(now - seconds * 1000).toISOString(),
    click: async (id) => { el(id + "-note").querySelector("button").click(); await settle(); },
    emit: async (type, ev = {}) => { (winListeners[type] || []).forEach(f => f(ev)); await settle(); } };
}

const STATUS = (extra = {}) => ({ running: false, symbol: "SPY", strategy: "moving_average_crossover",
  params: { short_window: 20, long_window: 50, fee_bps: 5 }, data_source: "mock", data_interval: "1d", data_period: "2y",
  last_data_source_used: "mock", data: {}, loop_interval_seconds: 60, started_at: null, last_run_at: null, cycles: 3,
  last_signal: null, last_error: null, account: { broker: "paper", cash: 10000, equity: 10000, positions: {}, orders: [] }, ...extra });
const LOGS = (message = "first") => [{ timestamp: "2026-11-28T10:00:00+00:00", level: "INFO", message }];
// Response of /api/backtest with the real shape (taken from the API with mock data), shortened.
const TRIP = (extra = {}) => ({ entry_time: "2025-05-21", exit_time: "2025-06-16", entry_price: 86.6046, exit_price: 83.1577,
  bars: 18, gross_pct: -3.98, net_pct: -4.076, pnl: -407.6, fees: 9.8, quantity: 115.409617, mae_pct: -7.844, mfe_pct: 0.4934,
  status: "closed", exit_reason: "signal", ...extra });
const BT = (metrics = {}, extra = {}) => ({
  metrics: { start: "2025-03-03", end: "2026-11-27", bars: 455, bars_per_year: 252, initial_capital: 10000.0,
    final_equity: 10106.37, total_return_pct: 1.06, cagr_pct: 0.59, annual_volatility_pct: 13.87, sharpe_ratio: 0.112,
    sortino_ratio: 0.161, max_drawdown_pct: -14.48, max_drawdown_duration_bars: 185, calmar_ratio: 0.041, exposure_pct: 49.01,
    buy_and_hold_return_pct: 13.96, num_trades: 9, round_trips: 4, sample_warning: true, open_trades: 1, win_rate_pct: 25.0,
    avg_win_pct: 5.49, avg_loss_pct: -3.11, avg_trade_pct: -0.96, profit_loss_ratio: 1.7622, profit_factor: 0.5874,
    max_consecutive_losses: 2, max_consecutive_wins: 1, expectancy_pct: -0.9639, accuracy_magnitude_pct: 37.0,
    accuracy_frequency_pct: 25.0, best_trade_pct: 5.49, worst_trade_pct: -4.2, fragility_ratio: 0.0, avg_holding_bars: 38.5,
    warmup_bars: 49, data_start: "2024-12-24", pending_order: null, open_missing_bars: 0, strategy: "moving_average_crossover",
    params: { short_window: 20, long_window: 50, initial_capital: 10000.0, fee_bps: 5.0, risk_free_rate: 0.0,
              execution: "next_open", slippage_bps: 0.0 },
    expectancy_ci95_pct: [-4.1361, 3.0976], win_rate_ci95_pct: [0.0, 75.0], ...metrics },
  equity_curve: [{ date: "2025-03-03", equity: 10000.0, benchmark: 10000.0, in_market: 0 },
                 { date: "2025-03-04", equity: 9882.91, benchmark: 9999.46, in_market: 1 },
                 { date: "2025-03-05", equity: 9892.4, benchmark: 9990.0, in_market: 0 },
                 { date: "2025-03-06", equity: 9892.4, benchmark: 9995.0, in_market: 0 }],
  trades: [{ date: "2025-03-04", side: "BUY", price: 86.6046 }, { date: "2025-03-05", side: "SELL", price: 83.1577 }],
  round_trips: [TRIP(), TRIP({ entry_time: "2025-11-18", exit_time: "2026-03-06", bars: 74, net_pct: 5.4905, pnl: 520.86 }),
                TRIP({ entry_time: "2026-08-25", exit_time: "2026-11-27", bars: 68, net_pct: 5.3806, pnl: 516.02, status: "open", exit_reason: null })],
  symbol: "SPY", interval: "1d", period: "2y", data_source: "mock", ...extra });

// Chart bars for a response: one per point of the curve, with OHLC and averages.
const BARS = (curve, base = 100) => curve.map((p, i) => ({ date: p.date, open: base + i, high: base + i + 2, low: base + i - 2,
  close: base + i + 1, sma_short: base + i, sma_long: base + i - 1 }));

// Strategy catalog in the shape of GET /api/strategies (web/report.strategies_response).
const SPEC = (name, label, type, min, max, def, extra = {}) => ({ name, label, type, min, max, min_open: false, max_open: false, default: def, ...extra });
const CATALOG = () => ({ default: "moving_average_crossover", strategies: [
  { name: "moving_average_crossover", label: "Moving-average crossover (SMA)", description: "Long when the short simple moving average is above the long one, otherwise in cash; the signal at a candle's close becomes an order on the next candle.",
    studies: ["holdout", "monte-carlo", "signal-study", "grid", "multi"],
    params: [SPEC("short_window", "Short SMA", "int", 1, 400, 20), SPEC("long_window", "Long SMA", "int", 2, 500, 50)] },
  { name: "rsi_macd_fuzzy", label: "RSI + MACD + stochastic (fuzzy rules)", description: "Long-only: enters when the strength of the Buy rules (RSI, normalized MACD histogram and stochastic with Gaussian memberships) exceeds that of the Sell rules by more than the threshold, exits in the opposite case; without all indicators valid it keeps the state.",
    studies: ["monte-carlo", "signal-study", "multi"],
    params: [SPEC("rsi_window", "RSI (candles)", "int", 2, 200, 14), SPEC("macd_fast", "MACD fast", "int", 2, 200, 12),
             SPEC("macd_slow", "MACD slow", "int", 2, 400, 26), SPEC("macd_signal", "MACD signal", "int", 2, 200, 9),
             SPEC("sto_k", "Stochastic %K (candles)", "int", 2, 200, 14), SPEC("sto_smooth", "Stochastic smoothing", "int", 1, 50, 3),
             SPEC("norm_window", "MACD normalization (candles)", "int", 2, 500, 50),
             SPEC("rsi_low", "RSI low", "float", 0, 100, 30), SPEC("rsi_med", "RSI middle", "float", 0, 100, 50),
             SPEC("rsi_high", "RSI high", "float", 0, 100, 70), SPEC("sto_low", "Stochastic low", "float", 0, 100, 20),
             SPEC("sto_med", "Stochastic middle", "float", 0, 100, 50), SPEC("sto_high", "Stochastic high", "float", 0, 100, 80),
             SPEC("sigma", "Width of the Gaussians (σ)", "float", 0, 10, 1, { min_open: true }),
             SPEC("threshold", "Threshold between Buy and Sell", "float", 0, 1, 0.1, { max_open: true })] },
  { name: "volatility_breakout", label: "Breakout after a volatility squeeze", description: "Long-only: after a volatility squeeze (tight Bollinger bands, or a deviation well below the earlier one) it enters when the close breaks above the highest high of the previous candles, and exits when the close falls below the middle band.",
    studies: ["monte-carlo", "signal-study", "multi"],
    params: [SPEC("bb_window", "Bollinger bands (candles)", "int", 2, 200, 20), SPEC("bb_k", "Band width (σ, absolute mode)", "float", 0, 10, 2, { min_open: true }),
             SPEC("squeeze_bars", "Squeeze length (candles, absolute mode)", "int", 1, 200, 20),
             SPEC("squeeze_pct", "Maximum band width (%, absolute mode)", "float", 0, 100, 5, { min_open: true }),
             SPEC("channel", "Breakout channel (candles)", "int", 2, 200, 20),
             { name: "squeeze_mode", label: "Squeeze mode", type: "choice", choices: ["absolute", "relative"], default: "absolute" },
             SPEC("squeeze_recent", "Recent volatility (candles, relative mode)", "int", 2, 100, 10),
             SPEC("squeeze_ref", "Reference volatility (candles, relative mode)", "int", 2, 200, 20),
             SPEC("squeeze_drop_pct", "Volatility drop (%, relative mode)", "float", 5, 95, 60)] }] });

// Page opened with the first load already done. The technical-consensus panel asks /api/rating
// on opening: it is answered with an empty consensus, unless `{ rating: "manual" }` (the test gives the answer). The
// strategy catalog comes with CATALOG(), unless `{ strategies: "manual" }`.
async function loaded(options, status = STATUS(), logs = LOGS()) {
  const page = makePage(options);
  await page.settle();
  await page.respond("/api/status", 200, status);
  await page.respond("/api/logs", 200, logs);
  if (!(options && options.rating === "manual") && page.open("/api/rating").length)
    await page.respond("/api/rating", 200, { symbol: "SPY", evaluated_at: "2026-12-09T14:35:12", method: "", timeframes: {}, pivots: null });
  if (!(options && options.strategies === "manual") && page.open("/api/strategies").length)
    await page.respond("/api/strategies", 200, CATALOG());
  return page;
}

(async () => {
  const scenario = new Function("makePage", "loaded", "STATUS", "LOGS", "BT", "TRIP", "BARS", "CATALOG", `return (async () => { ${process.argv[3]} })();`);
  console.log(JSON.stringify(await scenario(makePage, loaded, STATUS, LOGS, BT, TRIP, BARS, CATALOG)));
})().catch(e => { console.error(e); process.exit(1); });
"""


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """Runs a scenario (JavaScript) against the page's real script and returns its JSON."""
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    d = tmp_path_factory.mktemp("page")
    (d / "harness.js").write_text(HARNESS, encoding="utf-8")
    (d / "dashboard.js").write_text(SCRIPT, encoding="utf-8")
    values = dict(re.findall(r'<input id="([\w-]+)"[^>]*\bvalue="([^"]*)"', HTML))
    label = re.search(r'<canvas id="chart"[^>]*aria-label="([^"]*)"', HTML).group(1)
    hidden = re.findall(r'<\w+[^>]*\bid="([\w-]+)"[^>]*\shidden(?=[\s>])', HTML)   # elements hidden on opening
    (d / "defaults.json").write_text(json.dumps({"values": values, "attrs": {"chart": {"aria-label": label}}, "hidden": hidden}), encoding="utf-8")

    def run(scenario: str):
        out = subprocess.run(["node", str(d / "harness.js"), str(d / "dashboard.js"), scenario],
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr[-3000:]
        return json.loads(out.stdout)

    return run


ALL_OK = {"status": "ok", "account": "ok", "logs": "ok"}


def test_page_first_load(page):
    u = page("const p = await loaded(); return p.look();")
    assert u["state"] == ALL_OK and u["shown"] == ALL_OK
    assert u["badge"] == "STOPPED" and "SPY" in u["status"] and "paper" in u["account"]
    assert "first" in u["logs"] and all(n["hidden"] for n in u["note"].values())
    assert u["sent"]["/api/status"] == 1, "status and account: a single request"


def test_page_logs_500_only_breaks_the_logs_section(page):
    u = page("""
      const p = await loaded();
      await p.tick();
      await p.respond("/api/status", 200, STATUS({ cycles: 4 }));
      await p.respond("/api/logs", 500, { detail: "test failure" });
      return p.look();
    """)
    assert u["state"] == {"status": "ok", "account": "ok", "logs": "error"} and u["shown"] == u["state"]
    assert "4" in u["status"], "the status must update all the same"
    assert "first" in u["logs"], "the logs loaded before stay visible"
    n = u["note"]["logs"]
    assert n["alert"] == "Log: loading failed (error 500: test failure)."
    assert n["button"] == "Retry" and not n["disabled"] and "Data shown" in n["text"]
    assert u["note"]["status"]["hidden"] and u["note"]["account"]["hidden"]
    assert u["badge"] == "STOPPED"


def test_page_retry_reloads_only_its_section_and_moves_focus(page):
    before, during, after = page("""
      const p = await loaded();
      await p.tick();
      await p.respond("/api/status", 200, STATUS());
      await p.respond("/api/logs", 500, {});
      const before = p.look();
      await p.click("logs");
      const during = p.look();
      await p.respond("/api/logs", 200, LOGS("second"));
      return [before, during, p.look()];
    """)
    assert during["sent"]["/api/logs"] == before["sent"]["/api/logs"] + 1, "«Retry» must reload the logs"
    assert during["sent"]["/api/status"] == before["sent"]["/api/status"], "…and only those"
    assert during["note"]["logs"]["button"] == "Retrying…" and during["note"]["logs"]["disabled"]
    assert after["state"] == ALL_OK and "second" in after["logs"] and after["note"]["logs"]["hidden"]
    assert after["focus"] == "logs", "the button is gone, focus goes to the section content"


def test_page_retry_of_status_reloads_status_and_account_with_one_request(page):
    before, during, after = page("""
      const p = await loaded();
      await p.tick();
      await p.respond("/api/status", 500, {});
      await p.respond("/api/logs", 200, LOGS());
      const before = p.look();
      await p.click("account");
      const during = p.look();
      await p.respond("/api/status", 200, STATUS());
      return [before, during, p.look()];
    """)
    assert before["state"] == {"status": "error", "account": "error", "logs": "ok"}
    assert during["sent"]["/api/status"] == before["sent"]["/api/status"] + 1
    assert during["sent"]["/api/logs"] == before["sent"]["/api/logs"]
    assert after["state"] == ALL_OK and after["focus"] == "account"


def test_page_failed_retry_keeps_the_button_usable_and_focused(page):
    u = page("""
      const p = await loaded();
      await p.tick();
      await p.respond("/api/status", 200, STATUS());
      await p.respond("/api/logs", 500, {});
      p.el("logs-note").querySelector("button").focus();
      await p.click("logs");
      await p.fail("/api/logs");          // this time the error is a different one: the notice is rewritten
      return p.look();
    """)
    n = u["note"]["logs"]
    assert u["state"]["logs"] == "error" and "unreachable" in n["alert"]
    assert n["button"] == "Retry" and not n["disabled"]
    assert u["focus"] == "", "focus stays on the button (the new one, without an id)"


def test_page_periodic_refresh_does_not_touch_the_retry_button(page):
    u = page("""
      const p = await loaded();
      await p.tick();
      await p.respond("/api/status", 200, STATUS());
      await p.respond("/api/logs", 500, {});
      await p.tick();                      // periodic round: request in flight
      const during = p.look();
      await p.respond("/api/status", 200, STATUS());
      await p.respond("/api/logs", 500, {});
      return [during, p.look()];
    """)
    for moment in u:
        n = moment["note"]["logs"]
        assert n["button"] == "Retry" and not n["disabled"], n
        assert moment["shown"]["logs"] == "error", "the section in error must not flash on every round"


def test_page_old_response_does_not_overwrite_a_newer_one(page):
    new_first, meanwhile, old_first = page("""
      const out = [];
      for (const newFirst of [true, false]) {
        const p = await loaded();
        await p.tick();                                   // request A (periodic), open
        await p.respond("/api/status", 200, STATUS());
        p.run("loadLogs(true)");                          // request B, started later («Retry»)
        await p.settle();
        if (newFirst) { await p.respond("/api/logs", 200, LOGS("new"), { nth: 1 }); await p.respond("/api/logs", 200, LOGS("stale")); }
        else { await p.respond("/api/logs", 200, LOGS("stale")); out.push(p.look()); await p.respond("/api/logs", 200, LOGS("new")); }
        out.push(p.look());
      }
      return out;
    """)
    assert "stale" in meanwhile["logs"], "while waiting for the latest one, a good answer is shown"
    assert "new" in new_first["logs"] and "stale" not in new_first["logs"]
    assert "new" in old_first["logs"] and "stale" not in old_first["logs"]
    assert new_first["state"] == ALL_OK and old_first["state"] == ALL_OK


def test_page_old_error_does_not_overwrite_a_newer_success(page):
    u = page("""
      const p = await loaded();
      await p.tick();
      await p.respond("/api/status", 200, STATUS());
      p.run("loadLogs(true)"); await p.settle();
      await p.respond("/api/logs", 200, LOGS("new"), { nth: 1 });
      await p.respond("/api/logs", 500, {});
      return p.look();
    """)
    assert u["state"]["logs"] == "ok" and "new" in u["logs"] and u["note"]["logs"]["hidden"]


def test_page_server_slower_than_the_refresh_interval_still_loads(page):
    # The regression found by QA: every periodic round discarded the previous one's answer and
    # the section stayed on «Loading…» forever.
    first, waiting, done, later = page("""
      const p = makePage();
      await p.settle();
      const first = p.look();
      for (let i = 0; i < 3; i++) await p.tick();        // three rounds before the server answers
      const waiting = p.look();
      await p.respond("/api/status", 200, STATUS());
      await p.respond("/api/logs", 200, LOGS());
      const done = p.look();
      await p.tick();                                    // now that it has finished, the next round starts again
      return [first, waiting, done, p.look()];
    """)
    assert first["state"] == {"status": "loading", "account": "loading", "logs": "loading"}
    assert waiting["sent"]["/api/status"] == 1 and waiting["sent"]["/api/logs"] == 1, \
        "with a request in flight the periodic round does not start another"
    assert done["state"] == ALL_OK and done["shown"] == ALL_OK and "first" in done["logs"]
    assert later["sent"]["/api/status"] == 2 and later["sent"]["/api/logs"] == 2


def test_page_slow_server_after_the_first_load_keeps_updating(page):
    u = page("""
      const p = await loaded();
      await p.tick(); await p.tick(); await p.tick();
      await p.respond("/api/status", 200, STATUS({ cycles: 77, running: true, started_at: p.isoAgo(5) }));
      await p.respond("/api/logs", 200, LOGS("fresh"));
      return p.look();
    """)
    assert u["state"] == ALL_OK and "77" in u["status"] and u["badge"] == "RUNNING" and "fresh" in u["logs"]


def test_page_request_that_never_answers_becomes_an_error_with_retry(page):
    waiting, timed_out, again = page("""
      const p = makePage();
      await p.settle();
      await p.tick();
      const waiting = p.look();
      await p.fireTimers();                              // the requests' maximum time expires
      const timedOut = p.look();
      await p.tick();
      return [waiting, timedOut, p.look()];
    """)
    assert set(waiting["state"].values()) == {"loading"}
    assert timed_out["state"] == {"status": "error", "account": "error", "logs": "error"}
    assert timed_out["shown"] == timed_out["state"]
    for n in timed_out["note"].values():
        assert "no response within" in n["alert"] and n["button"] == "Retry", n
    assert timed_out["badge"] == "—" and timed_out["logs"] == "—"
    assert again["sent"]["/api/status"] == 2, "after the timeout the periodic round retries"


def test_page_status_error_resets_the_badge_and_hides_the_late_banner(page):
    late, broken = page("""
      const p = makePage();
      await p.settle();
      await p.respond("/api/status", 200, STATUS({ running: true, started_at: p.isoAgo(9000), last_run_at: p.isoAgo(600) }));
      await p.respond("/api/logs", 200, LOGS());
      const late = p.look();
      await p.tick();
      await p.respond("/api/status", 500, {});
      await p.respond("/api/logs", 200, LOGS());
      return [late, p.look()];
    """)
    assert late["badge"] == "LATE" and late["state"]["status"] == "stale" and "3 minutes" in late["stale"]
    assert not late["note"]["status"]["alert"], "stale data: notice, not error"
    assert broken["state"] == {"status": "error", "account": "error", "logs": "ok"}
    assert broken["badge"] == "—" and broken["badgeClass"] == "badge off"
    assert broken["stale"] == "", "without a status it cannot be called «late»: the yellow banner must be hidden"


def test_page_lateness_is_rechecked_while_no_answer_arrives(page):
    fresh, later = page("""
      const p = makePage();
      await p.settle();
      await p.respond("/api/status", 200, STATUS({ running: true, started_at: p.isoAgo(9000), last_run_at: p.isoAgo(20) }));
      await p.respond("/api/logs", 200, LOGS());
      const fresh = p.look();
      p.advance(300);                                    // 5 minutes pass, the server does not answer
      await p.tick();
      return [fresh, p.look()];
    """)
    assert fresh["badge"] == "RUNNING" and fresh["stale"] == ""
    assert later["open"]["/api/status"] == 1
    assert later["badge"] == "LATE" and "late" in later["stale"].lower()


def test_page_server_fields_are_never_inserted_as_markup(page):
    evil = '<img src=x onerror="alert(1)">'
    u = page("""
      const evil = '<img src=x onerror="alert(1)">';
      const p = makePage();
      await p.settle();
      await p.respond("/api/status", 200, STATUS({ symbol: evil, strategy: evil, last_error: evil, data_source: evil,
        last_run_at: '"><img src=x onerror=alert(2)>', schedule: evil,
        account: { broker: evil, cash: evil, positions: { [evil]: 1 }, orders: [] } }));
      await p.respond("/api/logs", 200, LOGS(evil));
      const first = p.look();
      await p.tick();
      await p.respond("/api/status", 500, { detail: evil });
      await p.respond("/api/logs", 500, { detail: evil });
      return [first, p.look()];
    """)
    for moment in u:
        assert "<img" not in moment["markup"], moment["markup"]
    assert "&lt;img" in u[0]["statusHtml"]
    assert evil in u[0]["logs"], "in the logs the text stays text"
    assert evil in u[1]["note"]["logs"]["alert"], "also in the error notice"


def test_page_error_messages_say_what_really_happened(page):
    u = page("""
      const out = {};
      let p = await loaded({ online: false });           // the browser believes it is offline, but the server answers 500
      await p.tick();
      await p.respond("/api/status", 500, { detail: "broken" });
      await p.respond("/api/logs", 500, null, { json: false });      // a proxy's HTML error page
      out.offline500 = p.look();

      p = await loaded({ online: false });
      await p.tick(); await p.fail("/api/status"); await p.fail("/api/logs");
      out.offline = p.look();

      p = await loaded();
      await p.tick(); await p.fail("/api/status"); await p.fail("/api/logs");
      out.network = p.look();

      p = await loaded();
      await p.tick();
      await p.respond("/api/status", 200, { running: true });          // params is missing
      await p.respond("/api/logs", 200, { detail: "not a list" });
      out.shape = p.look();

      p = await loaded();
      await p.tick();
      await p.respond("/api/status", 200, null, { json: false });
      await p.respond("/api/logs", 200, [{ level: "INFO" }]);         // row without a timestamp
      out.unreadable = p.look();
      return out;
    """)
    a = u["offline500"]["note"]
    assert a["status"]["alert"] == "Bot status: loading failed (error 500: broken)."
    assert a["logs"]["alert"] == "Log: loading failed (error 500)."
    assert all("you are offline" in n["alert"] for n in u["offline"]["note"].values())
    assert all("network or server unreachable" in n["alert"] for n in u["network"]["note"].values())
    for case in ("shape", "unreadable"):
        notes = u[case]["note"]
        assert notes["status"]["alert"] == "Bot status: loading failed (invalid response).", notes
        assert notes["logs"]["alert"] == "Log: loading failed (invalid response).", notes
        assert "first" in u[case]["logs"], "the earlier logs stay"
    assert u["shape"]["state"]["account"] == "ok", "the account does not depend on the status fields"


def test_page_static_site_reads_state_files_with_the_same_care(page):
    u = page("""
      const out = {};
      let p = makePage({ staticSite: true });
      await p.settle();
      await p.respond("state/status.json", 404, null, { json: false });
      await p.respond("state/logs.json", 404, null, { json: false });
      out.empty = p.look();
      out.interval = p.intervalMs();

      p = makePage({ staticSite: true });
      await p.settle();
      await p.respond("state/status.json", 200, null, { json: false });   // truncated file
      await p.respond("state/logs.json", 200, { not: "a list" });
      out.broken = p.look();

      p = makePage({ staticSite: true });
      await p.settle();
      await p.respond("state/status.json", 200, STATUS());
      await p.respond("state/logs.json", 200, null, { json: false });     // the logs truncated too
      out.cut = p.look();

      p = makePage({ staticSite: true });
      await p.settle();
      await p.respond("state/status.json", 503, null, { json: false });
      await p.fireTimers();                                              // the logs never arrive
      out.down = p.look();
      return out;
    """)
    assert u["interval"] == 60000
    assert u["empty"]["badge"] == "WAITING" and u["empty"]["logs"] == "No logs"
    assert u["empty"]["state"] == ALL_OK
    for n in (u["broken"]["note"]["status"], u["broken"]["note"]["logs"], u["cut"]["note"]["logs"]):
        assert "invalid response" in n["alert"] and n["button"] == "Retry", n
    assert "error 503)." in u["down"]["note"]["status"]["alert"]
    assert "no response within" in u["down"]["note"]["logs"]["alert"]


def test_page_failed_command_message_goes_away_when_data_comes_back(page):
    failed, still, cleared, online = page("""
      const p = await loaded();
      p.run('control("start")'); await p.settle();
      await p.fail("/api/bot/start");
      await p.fail("/api/status"); await p.fail("/api/logs");
      const failed = p.look();
      await p.tick(); await p.fail("/api/status"); await p.fail("/api/logs");
      const still = p.look();
      await p.tick();
      await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      const cleared = p.look();

      const q = await loaded({ online: false });
      q.run('control("stop")'); await q.settle();
      await q.fail("/api/bot/stop"); await q.fail("/api/status"); await q.fail("/api/logs");
      q.net.online = true;
      await q.emit("online");
      const online = q.look();
      return [failed, still, cleared, online];
    """)
    assert failed["msg"].startswith("Start: Command not sent (network or server unreachable)")
    assert "Command not sent" in still["msg"], "the message stays until the data returns"
    assert cleared["msg"] == "" and cleared["state"] == ALL_OK
    assert online["msg"] == "" and online["offline"] == ""
    assert online["open"]["/api/status"] == 1, "with the network back a load starts at once"


def test_page_command_result_is_not_wiped_by_the_next_refresh(page):
    u = page("""
      const p = await loaded();
      p.run('control("start")'); await p.settle();
      await p.respond("/api/bot/start", 401, { detail: "Missing or invalid API key" });
      await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      await p.tick();
      await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      return p.look();
    """)
    assert u["msg"] == "Start: Error 401: Missing or invalid API key"


def test_page_offline_banner(page):
    off, back = page("""
      const p = await loaded();
      p.net.online = false; await p.emit("offline");
      const off = p.look();
      p.net.online = true; await p.emit("online");
      return [off, p.look()];
    """)
    assert "offline" in off["offline"].lower()
    assert back["offline"] == "" and back["sent"]["/api/status"] == off["sent"]["/api/status"] + 1


# ----------------------------------------- More servers: Oracle VM and backup on Render
# config.js in VM mode lists the VM first and then Render (which sleeps): the page switches to Render only if the VM
# is really down (/health too), goes back to the VM when Render sees it up again, and commands go only to the
# server in use. Fake addresses: no IP.
TWO = ('const APIS = [{ url: "https://vm.test", name: "Oracle VM", sleeps: false }, '
       '{ url: "https://render.test", name: "Render", sleeps: true }];\n')
# First opening with the VM down: status and logs fail on the VM, /health too; then Render answers.
VM_DOWN = TWO + """
  const p = makePage({ apis: APIS });
  await p.settle();
  await p.fail("vm.test/api/status"); await p.fail("vm.test/health");
  await p.fail("vm.test/api/logs"); await p.fail("vm.test/health");
  const waking = p.el("server").textContent;
"""
STANDBY = {"active": True, "primary_ok": False, "checks": 5, "takes": 1, "releases": 0}


@needs_node
def test_standby_text():
    assert run_js("""[standbyText(undefined), standbyText(null), standbyText("x"),
      standbyText({ active: true, primary_ok: false }), standbyText({ active: false, primary_ok: true }),
      standbyText({ active: false, primary_ok: false }), standbyText({ active: false })]""") == [
        None, None, None, "bot on this backup server: the VM does not respond", "backup waiting: the bot is on the VM",
        # Merge review: the VM does not respond but the relay has not taken over the bot yet.
        "backup waiting: the VM does not respond, the bot starts here after a few minutes", "backup waiting: the bot is on the VM"]


def test_page_two_servers_move_to_render_when_the_vm_is_down(page):
    u = page(VM_DOWN + f"""
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps(STANDBY)} }}));
      await p.respond("render.test/api/logs", 200, LOGS());
      return {{ ...p.look(), waking, server: p.el("server").textContent, serverHidden: p.el("server").hidden,
               serverClass: p.el("server").className, idx: p.run("apiIdx") }};
    """)
    assert u["state"] == ALL_OK and u["idx"] == 1
    assert u["waking"].startswith("Waking Render")
    assert u["server"] == "Backup server (Render): the VM does not respond" and not u["serverHidden"]
    assert "backup" in u["serverClass"]
    assert "Relay" in u["status"] and "bot on this backup server: the VM does not respond" in u["status"]
    assert "Render paper account, separate from the VM&#39;s" in u["account"]


def test_page_goes_back_to_the_vm_as_soon_as_render_sees_it(page):
    u = page(VM_DOWN + f"""
      await p.respond("render.test/api/logs", 200, LOGS());
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps({**STANDBY, "active": False, "primary_ok": True})} }}));
      await p.respond("vm.test/health", 200, {{ status: "ok" }});
      await p.respond("vm.test/api/status", 200, STATUS());
      return {{ ...p.look(), server: p.el("server").textContent, idx: p.run("apiIdx") }};
    """)
    assert u["idx"] == 0 and u["server"] == "Server: Oracle VM"
    assert u["state"]["status"] == "ok" and "Relay" not in u["status"]
    assert "Render's paper account" not in u["account"]


def test_page_vm_seen_by_render_but_not_by_the_browser_is_retried_once_a_minute(page):
    # Render sees the VM up (primary_ok) but the VM cannot be reached from the browser: the page stays on Render and
    # retries the VM at most once every 60 s, not on every refresh (10 s plus 12 s waiting for /health).
    up = json.dumps({**STANDBY, "active": False, "primary_ok": True})
    u = page(VM_DOWN + f"""
      const round = async () => {{
        await p.respond("render.test/api/status", 200, STATUS({{ standby: {up} }}));
        if (p.open("vm.test/health").length) await p.fail("vm.test/health");
        await p.respond("render.test/api/logs", 200, LOGS());
        return p.sentTo("vm.test/health");
      }};
      const first = await round();
      p.advance(10); await p.tick(); const after10 = await round();
      p.advance(40); await p.tick(); const after50 = await round();
      p.advance(15); await p.tick(); const after65 = await round();
      return {{ first, after10, after50, after65, idx: p.run("apiIdx") }};
    """)
    assert u["after10"] == u["first"] and u["after50"] == u["first"]
    assert u["after65"] == u["first"] + 1 and u["idx"] == 1


def test_page_reserve_waiting_says_whether_the_vm_answers(page):
    # Render answers but its relay has not taken over the bot yet: the line says the backup is waiting and, if
    # not even Render sees the VM (primary_ok false), that the bot will start there shortly (not «the bot is on the VM»).
    down, up = page(VM_DOWN + f"""
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps({**STANDBY, "active": False})} }}));
      const down = {{ ...p.look(), idx: p.run("apiIdx") }};
      await p.respond("render.test/api/logs", 200, LOGS());
      p.advance(10); await p.tick();
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps({**STANDBY, "active": False, "primary_ok": None})} }}));
      return [down, p.look()];
    """)
    assert down["idx"] == 1 and "backup waiting: the VM does not respond, the bot starts here after a few minutes" in down["status"]
    assert "the bot is on the VM" not in down["status"]
    assert "backup waiting: the bot is on the VM" in up["status"]


def test_page_command_goes_only_to_the_server_in_use(page):
    u = page(VM_DOWN + """
      await p.respond("render.test/api/status", 200, STATUS({ standby: { active: true, primary_ok: false } }));
      await p.respond("render.test/api/logs", 200, LOGS());
      p.run('control("start")'); await p.settle();
      await p.fail("/api/bot/start");
      return { ...p.look(), urls: p.calls.filter(c => c.url.includes("/api/bot/")).map(c => [c.url, c.opts.method]) };
    """)
    assert u["urls"] == [["https://render.test/api/bot/start", "POST"]]
    assert u["msg"].startswith("Start: Command not sent")


def test_page_503_with_the_vm_alive_does_not_change_server(page):
    # A busy study (503 with Retry-After) is a request error, not a VM failure.
    u = page(TWO + """
      const p = makePage({ apis: APIS });
      await p.settle();
      const study = p.run('apiGet("/api/backtest/walk-forward", new URLSearchParams({ symbol: "SPY" }), 120000)');
      await p.settle();
      await p.respond("vm.test/api/backtest/walk-forward", 503, { detail: "Another study is running" });
      await p.respond("vm.test/health", 200, { status: "ok" });
      const r = await study;
      return { r, idx: p.run("apiIdx"), render: p.sentTo("render.test") };
    """)
    assert u["r"]["status"] == 503 and u["idx"] == 0 and u["render"] == 0


def test_page_backtest_moves_to_render_when_the_vm_hangs_and_its_health_fails(page):
    # The VM hangs on the backtest: the attempt times out (120 s), the VM's /health fails, Render answers.
    # The overall limit of the backtest (and of request) must leave time for the switch: Render's
    # result appears without an error. Before, it expired together with the attempt on the VM.
    u = page(TWO + """
      const p = makePage({ apis: APIS });
      await p.settle();
      await p.respond("vm.test/api/status", 200, STATUS()); await p.respond("vm.test/api/logs", 200, LOGS());
      const limits = p.timers();
      await p.fireTimersOf(120000);
      await p.fail("vm.test/health");
      await p.respond("render.test/api/backtest?", 200, BT());
      if (p.open("render.test/api/backtest/costs").length)
        await p.respond("render.test/api/backtest/costs", 200, { rows: [], break_even_brackets: [] });
      return { limits, bt: p.bt(), idx: p.run("apiIdx"), left: p.timers() };
    """)
    assert 120000 in u["limits"] and 120000 + 2 * 12000 + 150000 in u["limits"]
    assert u["idx"] == 1
    assert "Error" not in u["bt"]["metrics"]["text"] and "Return" in u["bt"]["metrics"]["text"], u["bt"]["metrics"]
    assert "period" in u["bt"]["bt-params"]["text"]


def test_page_two_servers_body_that_never_ends_becomes_an_error(page):
    # With more servers the per-attempt time covers only the arrival of the response: if the body never fully
    # arrives, the overall limit of request() still puts the section in error with «Retry».
    u = page(TWO + """
      const p = makePage({ apis: APIS });
      await p.settle();
      const call = p.open("vm.test/api/status")[0];
      call.done = true;
      call.resolve({ ok: true, status: 200, json: () => new Promise(() => {}) });
      await p.settle();
      await p.respond("vm.test/api/logs", 200, LOGS());
      const limits = p.timers();
      await p.fireTimersOf(15000 + 2 * 12000 + 150000);
      return { ...p.look(), limits };
    """)
    assert 15000 + 2 * 12000 + 150000 in u["limits"]
    assert u["state"]["status"] == "error" and "no response within 189 seconds" in u["note"]["status"]["text"]


def test_page_one_server_backtest_limit_is_unchanged(page):
    u = page("""
      const p = makePage();
      await p.settle();
      return { limits: p.timers(), sent: p.sentTo("/api/backtest") };
    """)
    assert u["sent"] == 1 and max(u["limits"]) == 120000


def test_page_two_servers_time_each_attempt_and_a_timeout_with_the_vm_alive_stays(page):
    u = page(TWO + """
      const p = makePage({ apis: APIS });
      await p.settle();
      const first = p.timers();
      await p.fireTimersOf(15000);   // the per-attempt time of the sections, not the overall limit
      const health = p.timers();
      await p.respond("vm.test/health", 200, { status: "ok" });
      await p.respond("vm.test/health", 200, { status: "ok" });
      return { ...p.look(), first, health, idx: p.run("apiIdx"), render: p.sentTo("render.test") };
    """)
    # sections: 15 s per attempt on the VM; backtest: 120 s; /health: 12 s
    assert 15000 in u["first"] and 120000 in u["first"] and 12000 in u["health"]
    assert u["idx"] == 0 and u["render"] == 0
    assert u["state"]["status"] == "error" and "no response within 15 seconds" in u["note"]["status"]["text"]


def test_page_one_server_keeps_the_section_time_and_never_checks_health(page):
    # With a single server the request starts at once, in the same round (as before the multiple servers: the
    # out-of-order backtest smoke counts the fetches right after backtest()).
    u = page("""
      const p = makePage();
      const now = p.sentTo("/api/status");
      await p.settle();
      const sent = p.calls.find(c => c.url.includes("/api/status"));
      await p.fail("/api/status");
      return { ...p.look(), now, signal: !!sent.opts.signal, health: p.sentTo("/health"), server: p.el("server").hidden };
    """)
    assert u["now"] == 1 and u["signal"] and u["health"] == 0 and u["server"] is True
    assert u["state"]["status"] == "error"


def test_page_static_site_never_asks_a_server(page):
    u = page("""
      const p = makePage({ staticSite: true });
      await p.settle();
      return { health: p.sentTo("/health"), api: p.sentTo("/api/"), server: p.el("server").hidden };
    """)
    assert u == {"health": 0, "api": 0, "server": True}


def test_page_retry_does_not_steal_focus_from_where_the_user_went(page):
    ok, failed = page("""
      const out = [];
      for (const good of [true, false]) {
        const p = await loaded();
        await p.tick();
        await p.respond("/api/status", 200, STATUS());
        await p.respond("/api/logs", 500, {});
        await p.click("logs");
        p.el("bt-symbol").focus();                        // while waiting the user moves to a backtest field
        if (good) await p.respond("/api/logs", 200, LOGS("second")); else await p.fail("/api/logs");
        out.push(p.look());
      }
      return out;
    """)
    assert ok["state"]["logs"] == "ok" and ok["focus"] == "bt-symbol"
    assert failed["state"]["logs"] == "error" and failed["focus"] == "bt-symbol"
    assert failed["note"]["logs"]["button"] == "Retry" and not failed["note"]["logs"]["disabled"]


def test_page_periodic_refresh_keeps_the_open_date_tooltip(page):
    # The full date opens with focus (Tab, touch): the periodic round must not rebuild
    # the elements on every pass and, when the text changes, focus returns to the same date.
    first, same, changed = page("""
      const p = makePage();
      await p.settle();
      const at = p.isoAgo(30);
      const status = () => STATUS({ last_run_at: at });
      await p.respond("/api/status", 200, status());
      await p.respond("/api/logs", 200, LOGS());
      p.el("status").querySelectorAll("time.ago")[0].focus();
      const first = p.look();
      await p.tick();
      await p.respond("/api/status", 200, status()); await p.respond("/api/logs", 200, LOGS());
      const same = p.look();
      p.advance(120);                                     // «a few seconds ago» becomes «2 minutes ago»
      await p.tick();
      await p.respond("/api/status", 200, status()); await p.respond("/api/logs", 200, LOGS());
      return [first, same, p.look(), at];
    """)[:3]
    assert first["focusTime"] and "a few seconds ago" in first["status"]
    assert same["writes"] == first["writes"], "same data: the section must not be rewritten"
    assert same["focusTime"] == first["focusTime"]
    assert "2 minutes ago" in changed["status"] and changed["writes"]["status"] == first["writes"]["status"] + 1
    assert changed["focusTime"] == first["focusTime"], "focus returns to the same date"


def test_page_retry_does_not_wait_for_the_periodic_request(page):
    # «Retry» takes precedence: with a periodic-round request still hanging, the click
    # starts its own at once, and its response is enough to close the error.
    before, during, after = page("""
      const p = await loaded();
      await p.tick();
      await p.respond("/api/status", 200, STATUS());
      await p.respond("/api/logs", 500, {});
      await p.tick();                                     // periodic round: /api/logs stays hanging
      await p.respond("/api/status", 200, STATUS());
      const before = p.look();
      await p.click("logs");
      const during = p.look();
      await p.respond("/api/logs", 200, LOGS("from the click"), { nth: 1 });
      return [before, during, p.look()];
    """)
    assert before["open"]["/api/logs"] == 1
    assert during["sent"]["/api/logs"] == before["sent"]["/api/logs"] + 1 and during["open"]["/api/logs"] == 2
    assert after["state"]["logs"] == "ok" and "from the click" in after["logs"] and after["focus"] == "logs"


# ------------------------------------------------- Backtest card
BT_PARTS = ("bt-mock", "bt-bot-note", "metrics", "bt-params", "bt-period-note", "bt-execution", "bt-stops", "bt-pending", "bt-sample", "more-stats-body",
            "trades", "trades-summary", "trades-more", "costs", "bt-run")
ROOT = Path(__file__).resolve().parent.parent


def stat(view: dict, field: str) -> str:
    """Markup of the «More statistics» box that shows `field` (name of the API field)."""
    m = re.search(rf'<div class="stat[^"]*" data-field="{field}">.*?</div>', view["more-stats-body"]["html"], re.S)
    assert m, f"{field} is not among the other statistics: {view['more-stats-body']['html']}"
    return m.group(0)


def text_of(markup: str) -> str:
    return re.sub(r"<[^>]*>", " ", markup)


TILE = re.compile(r'<div class="metric"( data-more="1")?( hidden)?><small>(.*?)</small><b>(.*?)</b>(?:<small>(.*?)</small>)?'
                  r'(?:<span class="vs (\w+)">(.*?)</span>)?</div>')


def tiles(view: dict) -> dict:
    """The metrics (also those behind «Show more»): label → [value, text below the value]."""
    found = TILE.findall(view["metrics"]["html"])
    assert len(found) == view["metrics"]["html"].count('class="metric"')
    return {label: [value, extra] for _, _, label, value, extra, _, _ in found}


def badges(view: dict) -> dict:
    """Comparison with Buy & Hold below the metrics: label → [kind, text]; only those that have it."""
    return {label: [kind, text] for _, _, label, _, _, kind, text in TILE.findall(view["metrics"]["html"]) if kind}


def folded_tiles(view: dict) -> list:
    """Labels of the metrics behind «Show N more metrics» (data-more), and whether they are hidden."""
    return [(label, bool(hidden)) for more, hidden, label, *_ in TILE.findall(view["metrics"]["html"]) if more]


def trade_rows(view: dict) -> list[list[str]]:
    body = re.search(r"<tbody>.*?</tbody>", view["trades"]["html"], re.S).group(0)
    return re.findall(r"<tr[^>]*>.*?</tr>", body, re.S)


def cells(row: str) -> list[str]:
    return [text_of(c).strip() for c in re.findall(r"<td[^>]*>.*?</td>", row)]


def test_backtest_card_has_the_new_places_once():
    for element_id in ("bt-params", "bt-period-note", "bt-execution", "bt-pending", "bt-sample", "more-stats",
                       "more-stats-body", "trades", "trades-summary", "trades-more", "bt-run"):
        assert HTML.count(f'id="{element_id}"') == 1, element_id
    # «More statistics» closes by itself: <details>, not an invention with JavaScript.
    assert re.search(r'<details id="more-stats"[^>]*>\s*<summary>More statistics</summary>', HTML)
    # The tables scroll inside their box (at 390 px the page must not scroll) and the
    # box is reachable by keyboard, with a name for those who use a screen reader.
    for box in ("trades", "costs"):
        tag = re.search(rf'<div id="{box}"[^>]*>', HTML).group(0)
        assert 'class="scroll"' in tag and 'tabindex="0"' in tag and 'role="region"' in tag and "aria-label=" in tag, tag
    assert re.search(r"\.scroll\s*\{[^}]*overflow-x:\s*auto", HTML)
    # «Show all» says what it controls; the chart has a name. A short line is announced
    # («Results for…» or the error), always on the page, not all the metrics.
    assert re.search(r'<button id="trades-more"[^>]*aria-controls="trades"', HTML)
    assert "aria-live" not in re.search(r'<div[^>]*id="metrics"[^>]*>', HTML).group(0)
    row = re.search(r'<div[^>]*id="bt-params"[^>]*>', HTML).group(0)
    assert 'role="status"' in row and 'aria-live="polite"' in row and "hidden" not in row, row
    assert re.search(r'<canvas id="chart"[^>]*role="img"[^>]*aria-label="[^"]+"', HTML)


def _luminance(hex_color: str) -> float:
    rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_trade_and_cost_table_colours_have_enough_contrast():
    card = re.search(r"--card:(#[0-9a-f]{6})", HTML).group(1)
    # The open trade's row has a light-blue background at 8% over the card's.
    tint = re.search(r"table\.trades tr\.open td \{ background:rgba\((\d+),(\d+),(\d+),\.08\)", HTML)
    base = [int(card[i:i + 2], 16) for i in (1, 3, 5)]
    open_row = "#" + "".join(f"{round(0.08 * int(t) + 0.92 * b):02x}" for t, b in zip(tint.groups(), base))
    for tone in ("neg", "pos"):
        colour = re.search(rf"table\.trades td\.{tone} \{{ color:(#[0-9a-f]{{6}})", HTML).group(1)
        for background in (card, open_row):
            assert _contrast(colour, background) >= 4.5, (tone, colour, background, _contrast(colour, background))
        # The costs table has the same colors, with the same classes (no inline style).
        cost = re.search(rf"table\.costs td\.{tone} \{{ color:(#[0-9a-f]{{6}})", HTML).group(1)
        assert cost == colour and _contrast(cost, card) >= 4.5, (tone, cost, _contrast(cost, card))
    assert "var(--red)" not in function_body("costs") and "style=" not in function_body("costs")
    # The backtest error line is also readable on the card.
    error = re.search(r"#bt-params\.error \{ color:(#[0-9a-f]{6})", HTML).group(1)
    assert _contrast(error, card) >= 4.5, (error, _contrast(error, card))


def test_markers_and_legend_talk_about_the_execution_bar():
    assert "bar of the signal)" not in SCRIPT, "the comment on the markers has stayed the stale one"
    assert "equity still" in HTML and "execution bar" in HTML


def test_every_fetch_goes_through_api_base_or_site_file():
    # The page's fetches are four: siteFile(), the two paths of fetchT() (without and with per-attempt
    # time), which always receive the address of a server in the list, and control(), which sends the
    # command only to the server in use. The other checks on addresses and siteFile() are in
    # tests/test_api.py::test_dashboard_calls_go_through_the_api_address.
    calls = re.findall(r"(?<![A-Za-z])fetch\(\s*([^,)]*)", SCRIPT)
    assert len(calls) == 4, calls
    for arg in calls:
        assert arg.strip().startswith(("new URL(name", "url", "`${apiBase(")), arg
    assert SCRIPT.count("fetch(url,") == 2


def test_the_two_smoke_scripts_share_the_same_backtest_card_check():
    # BT_LOOK and check_backtest_card are copied in the two scripts (they have no common file):
    # if one copy changes, the other must follow.
    blocks = []
    for name in ("smoke_dashboard.sh", "smoke_static.sh"):
        text = (ROOT / "tools" / name).read_text(encoding="utf-8")
        m = re.search(r"^# Backtest card: .*?^check_backtest_card\(\) \{.*?^\}\n", text, re.S | re.M)
        assert m, f"backtest card block not found in {name}"
        blocks.append(m.group(0))
    assert blocks[0] == blocks[1]


@needs_node
def test_numbers_are_written_the_english_way_and_missing_ones_as_a_dash():
    assert run_js("""[num(1.06, 2), num(10106.37, 2), num(-14.48, 2), num(9), num(0.112, 3), num(25, 2), num(38.5),
      num(-0.001, 2), signed(5.4905, 2), signed(-4.076, 2), signed(0, 2), num(9589.57, 2), num(13000), signed(1234.5, 2),
      signed(0.004, 2), signed(-0.004, 2)]""") == \
        ["1.06", "10,106.37", "-14.48", "9", "0.112", "25.00", "38.5", "0.00", "+5.49", "-4.08", "0.00",
         "9,589.57", "13,000", "+1,234.50", "0.00", "0.00"]
    assert run_js("""[num(null), num(undefined, 2), num(NaN, 2), num(Infinity), num("12", 2), num("<b>", 2), num({}, 2),
      signed(null, 2), signed("x", 2)]""") == ["—"] * 9
    # The value as displayed: color, sign and words are decided on this, not on the raw number.
    assert run_js("[shown(-0.004, 2), shown(1.4999, 2), shown(0.996, 2), shown(null, 2), shown('1', 2), shown(NaN, 2)]") == \
        [0, 1.5, 1, None, None, None]
    assert run_js("Object.is(shown(-0.004, 2), 0)") is True, "never −0"


@needs_node
def test_bar_kinds_tell_the_exit_bar_from_cash():
    # in_market: 0 1 1 0 0 → on the first bar at 0 after a position the equity still moves
    # (previous close → open with next_open, sell commission with close): it is not liquidity.
    assert run_js("barKinds([0, 1, 1, 0, 0, 1, 0].map(in_market => ({ in_market })))") == \
        ["flat", "long", "long", "exit", "flat", "long", "exit"]
    assert run_js("barKinds([])") == []
    assert run_js("""[positionText("long", "next_open"), positionText("flat", "next_open"),
      positionText("exit", "next_open"), positionText("exit", "close")]""") == [
        "Position: LONG", "Position: in cash",
        "Position: exit at the open (invested until the open)", "Position: exit (sell commission)"]
    assert "in cash" not in run_js('positionText("exit", "bogus")')
    # Stop, target and trailing exits: the exit bar is «exit» even when in_market
    # stays 0 (entry and exit on the same bar) and the text states the reason, not «at the open».
    assert run_js("barKinds([0, 0, 0, 1, 0].map(in_market => ({ in_market })), { 1: 'stop_loss' })") == \
        ["flat", "exit", "flat", "long", "exit"]
    assert run_js("barKinds([0, 1, 0].map(in_market => ({ in_market })), {})") == ["flat", "long", "exit"]
    assert run_js("""[positionText("exit", "next_open", "stop_loss"), positionText("exit", "close", "take_profit"),
      positionText("exit", "next_open", "trailing_stop"), positionText("exit", "next_open", "signal"),
      positionText("long", "next_open", "stop_loss")]""") == [
        "Position: exit due to stop loss", "Position: exit due to take profit", "Position: exit due to trailing stop",
        "Position: exit at the open (invested until the open)", "Position: LONG"]
    assert run_js("""[reasonText("signal"), reasonText("stop_loss"), reasonText("take_profit"), reasonText("trailing_stop"),
      reasonText(null), reasonText(undefined), reasonText("toString"), reasonText("other")]""") == \
        ["signal", "stop loss", "take profit", "trailing stop", "—", "—", "toString", "other"]


def test_backtest_main_tiles_show_each_metric_under_its_own_label(page):
    u, as_of, no_open = page("""
      const p = await loaded();
      const out = [await p.backtested(BT())];
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT({}, { data_source: "snapshot", data_as_of: "2026-11-27T00:00:00" })));
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT({ round_trips: 1, open_trades: 0 })));
      return out;
    """)
    assert tiles(u) == {
        "Return %": ["1.06", ""], "Buy&amp;Hold %": ["13.96", ""], "CAGR %": ["0.59", ""], "Sharpe": ["0.112", ""],
        "Max DD %": ["-14.48", ""], "Annual volatility %": ["13.87", ""],
        # «Trade» counts complete trades (round trips), like the table: executed orders are elsewhere.
        "Trades": ["5", "4 closed, 1 open"],
        "Win rate %": ["25.00", "95% CI: from 0.00 to 75.00"], "Data": ["mock", ""]}
    assert "<b>9</b>" in stat(u, "num_trades") and "Orders executed" in stat(u, "num_trades")
    assert tiles(as_of)["Data"] == ["snapshot as of 2026-11-27", ""]
    assert tiles(no_open)["Trades"] == ["1", "1 closed"]


def test_backtest_shows_the_evaluated_period_and_the_execution_rule(page):
    u, close, odd, no_warmup = page("""
      const p = await loaded();
      const out = [await p.backtested(BT())];
      for (const metrics of [{ params: { execution: "close" } }, { params: { execution: "bogus" } }, { warmup_bars: 0, data_start: "2025-03-03" }]) {
        p.run("backtest()"); await p.settle();
        out.push(await p.backtested(BT(metrics)));
      }
      return out;
    """)
    note = u["bt-period-note"]
    assert not note["hidden"]
    assert note["text"] == "Evaluated from 2025-03-03 to 2026-11-27: 455 bars (49 warm-up bars excluded, data from 2024-12-24)."
    assert "at the open of the bar after the signal" in u["bt-execution"]["text"] and "next_open" in u["bt-execution"]["text"]
    assert u["bt-pending"]["hidden"], "without a pending order the line is not shown"
    assert "at the close of the signal bar" in close["bt-execution"]["text"]
    assert "bogus" in odd["bt-execution"]["text"] and "at the open of the bar after the signal" not in odd["bt-execution"]["text"]
    assert no_warmup["bt-period-note"]["text"] == "Evaluated from 2025-03-03 to 2026-11-27: 455 bars."
    assert u["metrics"]["html"].count('class="metric"') == 9


def test_backtest_says_which_parameters_the_numbers_belong_to(page):
    u, other, changed = page("""
      const p = await loaded();
      const first = await p.backtested(BT());
      // the fields change afterwards: the line stays the one of the answer shown
      p.change("bt-interval", "1wk"); p.el("bt-period").value = "10y"; p.el("bt-symbol").value = "QQQ"; p.el("bt-capital").value = "1";
      const later = p.bt();
      // The form changes between the request and the answer: the symbol, candles and period
      // of the answer (what the API used), not what is in the form when it arrives.
      p.run("backtest()"); await p.settle();
      p.change("bt-interval", "5m"); p.el("bt-symbol").value = "OTHER";
      const answer = BT({ params: { short_window: 10, long_window: 30, initial_capital: 2500.5, fee_bps: 7.5, slippage_bps: 5, execution: "next_open" } },
                        { symbol: "QQQ", interval: "1wk", period: "10y" });
      return [first, later, { ...(await p.backtested(answer)), form: p.form() }];
    """)
    assert not u["bt-params"]["hidden"]
    assert u["bt-params"]["text"] == "Results for SPY · 1d candles · period 2y · SMA 20/50 · capital 10,000 · commission 5 bps · slippage 0 bps."
    assert other["bt-params"]["text"] == u["bt-params"]["text"]
    assert changed["form"]["interval"] == "5m" and changed["form"]["period"] == "60d" and changed["form"]["symbol"] == "OTHER"
    assert changed["bt-params"]["text"] == \
        "Results for QQQ · 1wk candles · period 10y · SMA 10/30 · capital 2,500.5 · commission 7.5 bps · slippage 5 bps."


def test_backtest_old_answer_never_replaces_a_newer_one(page):
    waiting, new, late, mixed, costs = page("""
      const out = [];
      const view = (p) => ({ ...p.bt(), chart: p.chart() });
      // 1) The first request (A) is slow; the second (B) answers first.
      let p = await loaded();
      p.run("backtest()"); await p.settle();                       // B: now there are two open requests
      await p.respond("/api/backtest", 200, BT({}, { symbol: "OLD" }));       // A arrives while B is in progress
      out.push(view(p));
      await p.respond("/api/backtest", 200, BT({ total_return_pct: 7.5 }, { symbol: "NEW" }));
      await p.respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] });
      out.push(view(p));

      // 2) B answers first, A afterwards: A must not touch anything, not even ask for the costs.
      p = await loaded();
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 200, BT({ total_return_pct: 7.5 }, { symbol: "NEW" }), { nth: 1 });
      await p.respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] });
      await p.respond("/api/backtest", 200, BT({}, { symbol: "OLD" }));
      out.push({ ...view(p), openCosts: p.open("/api/backtest/costs").length });

      // 3) B fails with 422, then A arrives: the error stays, not a mixed status.
      p = await loaded();
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 422, { detail: "wrong parameters" }, { nth: 1 });
      await p.respond("/api/backtest", 200, BT({}, { symbol: "OLD" }));
      out.push(view(p));

      // 4) A's costs arrive after B has finished: B's remain.
      p = await loaded();
      await p.respond("/api/backtest", 200, BT({}, { symbol: "OLD" }));        // A: backtest yes, costs not yet
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 200, BT({}, { symbol: "NEW" }), { nth: 1 });
      const row = (v) => ({ rows: [{ fee_multiplier: 1, slippage_bps: 0, total_return_pct: v, sharpe_ratio: 1 }], break_even_brackets: [] });
      await p.respond("/api/backtest/costs", 200, row(22.22), { nth: 1 });
      await p.respond("/api/backtest/costs", 200, row(11.11));
      out.push(view(p));
      return out;
    """)
    assert "Computing…" in waiting["metrics"]["text"] and waiting["bt-params"]["text"] == "", \
        "the answer of the superseded request is not shown"
    assert waiting["bt-run"]["busy"] and waiting["chart"]["live"] == 0
    for view in (new, late):
        assert "NEW" in view["bt-params"]["text"] and "OLD" not in view["bt-params"]["text"]
        assert tiles(view)["Return %"][0] == "7.50"
        assert not view["bt-run"]["busy"] and view["chart"]["live"] == 1
    assert late["openCosts"] == 0, "the superseded answer must not start the costs request"
    # The 422 «detail» is shown as it is, as text (no quotes or markup), in the announced line.
    assert mixed["bt-params"]["text"] == "Error: wrong parameters" and mixed["bt-params"]["html"] == ""
    assert "error" in mixed["bt-params"]["cls"] and mixed["metrics"]["text"] == ""
    assert mixed["trades"]["text"] == "—" and mixed["chart"]["live"] == 0
    assert not mixed["bt-run"]["busy"]
    assert "22.22" in costs["costs"]["text"] and "11.11" not in costs["costs"]["text"]


def test_backtest_button_is_busy_while_it_computes_and_ignores_clicks(page):
    busy, clicked, done, again = page("""
      const p = await loaded();
      const sent = () => p.open("/api/backtest").length;
      const busy = { ...p.bt(), sent: sent() };
      p.el("bt-run").click(); await p.settle();
      const clicked = { ...p.bt(), sent: sent() };
      const done = await p.backtested(BT());
      p.el("bt-run").click(); await p.settle();
      return [busy, clicked, done, { ...p.bt(), sent: sent() }];
    """)
    assert busy["bt-run"]["busy"] and busy["bt-run"]["text"] == "Computing…" and busy["sent"] == 1
    assert clicked["sent"] == 1, "a click during the calculation does not start a second backtest"
    assert not done["bt-run"]["busy"] and done["bt-run"]["text"] == "Run backtest"
    assert again["sent"] == 1 and again["bt-run"]["busy"], "once the calculation is done the button works again"


def test_backtest_error_leaves_nothing_of_the_previous_result(page):
    before, failed, down = page("""
      const p = await loaded();
      const many = BT({}, { round_trips: Array.from({ length: 14 }, () => TRIP()) });
      await p.respond("/api/backtest", 200, many);
      await p.respond("/api/backtest/costs", 200, { rows: [{ fee_multiplier: 1, slippage_bps: 0, total_return_pct: 1.06, sharpe_ratio: 0.11 }], break_even_brackets: [] });
      p.el("trades-more").click();
      const before = { ...p.bt(), chart: p.chart() };
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 422, { detail: "no" });
      const failed = { ...p.bt(), chart: p.chart(), all: p.run("showAllTrades") };
      p.run("backtest()"); await p.settle();
      await p.fail("/api/backtest");
      return [before, failed, { ...p.bt(), chart: p.chart() }];
    """)
    assert before["chart"]["live"] == 1 and "1.06" in before["costs"]["text"]
    assert before["trades-more"]["expanded"] == "true"
    for view in (failed, down):
        assert view["chart"]["live"] == 0, "the previous backtest's chart must be removed"
        assert view["costs"]["text"] == "—" and view["trades"]["text"] == "—" and view["more-stats-body"]["text"] == "—"
        for part in ("bt-mock", "bt-period-note", "bt-execution", "bt-pending", "bt-sample", "trades-more"):
            assert view[part]["hidden"], part
        assert not view["bt-run"]["busy"] and view["metrics"]["text"] == ""
    assert failed["all"] is False, "«Show all» starts closed again at the next backtest"
    assert failed["bt-params"]["text"] == "Error: no"
    assert down["bt-params"]["text"] == "API unreachable: network or server unreachable"


def test_backtest_answer_with_an_unexpected_shape_is_an_error_not_an_endless_wait(page):
    views = page("""
      const p = await loaded();
      const out = [];
      const broken = [{ detail: "bogus" }, (() => { const b = BT(); delete b.equity_curve; return b; })(), { ...BT(), metrics: null },
                      { ...BT(), equity_curve: [{ date: "2025-03-03" }, null] }, []];
      for (const body of broken) {
        if (out.length) { p.run("backtest()"); await p.settle(); }
        await p.respond("/api/backtest", 200, body);
        out.push({ ...p.bt(), chart: p.chart(), openCosts: p.open("/api/backtest/costs").length });
      }
      // costs with an unexpected shape do not break the rest
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 200, BT());
      await p.respond("/api/backtest/costs", 200, { lines: [] });
      out.push({ ...p.bt(), chart: p.chart() });
      return out;
    """)
    for view in views[:-1]:
        assert view["bt-params"]["text"] == "Error: invalid response.", view["bt-params"]["text"]
        assert not view["bt-run"]["busy"] and view["chart"]["live"] == 0 and view["openCosts"] == 0
        assert view["metrics"]["text"] == "" and view["trades"]["text"] == "—"
    last = views[-1]
    assert last["costs"]["text"] == "Error: invalid response." and tiles(last)["Return %"][0] == "1.06"
    assert last["chart"]["live"] == 1


def test_backtest_pending_order(page):
    buy, sell, close, gone, odd = page("""
      const p = await loaded();
      const out = [];
      for (const metrics of [{ pending_order: "BUY" }, { pending_order: "SELL" },
                             { pending_order: "BUY", params: { execution: "close" } }, { pending_order: null },
                             { pending_order: { side: "BUY" } }, { pending_order: 1 }, { pending_order: "" }, { pending_order: true }]) {
        if (out.length) { p.run("backtest()"); await p.settle(); }
        out.push(await p.backtested(BT(metrics)));
      }
      return [...out.slice(0, 4), out.slice(4)];
    """)
    assert not buy["bt-pending"]["hidden"]
    assert buy["bt-pending"]["text"] == "Pending order: BUY at the next bar's open."
    assert sell["bt-pending"]["text"] == "Pending order: SELL at the next bar's open."
    assert close["bt-pending"]["text"].startswith("Pending order: BUY") and "at the open" not in close["bt-pending"]["text"]
    assert gone["bt-pending"]["hidden"], "the next backtest has no pending orders: the line disappears"
    for view in odd:   # a value that is not text is not an order: no «[object Object]»
        assert view["bt-pending"]["hidden"] and view["bt-pending"]["text"] == "", view["bt-pending"]


def test_backtest_expectancy_and_profit_factor_have_a_sign_or_a_word_besides_the_colour(page):
    bad, good = page("""
      const p = await loaded();
      const bad = await p.backtested(BT());
      p.run("backtest()"); await p.settle();
      return [bad, await p.backtested(BT({ expectancy_pct: 1.2512, profit_factor: 1.8, expectancy_ci95_pct: [0.2, 2.31] }))];
    """)
    e = stat(bad, "expectancy_pct")
    assert 'class="stat neg"' in e, e
    assert "-0.96" in e and "negative" in e, "red is not enough: sign and word are needed"
    assert "average net per trade" in text_of(e), "expectancy and average net trade are the same number: a single box"
    assert "95% CI: from -4.14 to +3.10" in text_of(e)
    assert 'data-field="avg_trade_pct"' not in bad["more-stats-body"]["html"]
    pf = stat(bad, "profit_factor")
    assert 'class="stat"' in pf and "0.59" in pf and "below 1" in pf, pf
    e = stat(good, "expectancy_pct")
    assert 'class="stat"' in e and "+1.25" in e and "positive" in e, e
    pf = stat(good, "profit_factor")
    assert 'class="stat pos"' in pf and "1.80" in pf and "≥ 1.5" in pf, pf
    # The other parameters requested, with the API field name.
    expected = {"num_trades": "9", "accuracy_magnitude_pct": "37.00", "accuracy_frequency_pct": "25.00",
                "fragility_ratio": "0.00", "best_trade_pct": "+5.49", "worst_trade_pct": "-4.20",
                "max_consecutive_wins": "1", "max_consecutive_losses": "2", "exposure_pct": "49.01",
                "calmar_ratio": "0.041", "max_drawdown_duration_bars": "185"}
    for field, value in expected.items():
        assert f"<b>{value}</b>" in stat(bad, field), (field, stat(bad, field))
    assert bad["more-stats-body"]["html"].count('class="stat') == len(expected) + 2


def test_backtest_colour_sign_and_word_follow_the_number_as_it_is_shown(page):
    cases = {
        "limit": {"profit_factor": 1.5, "expectancy_pct": 0},
        "nearly": {"profit_factor": 1.4999, "expectancy_pct": -0.004},     # shown as «1.50» and «0.00»
        "under": {"profit_factor": 1.4949, "expectancy_pct": 0.004},
        "one": {"profit_factor": 0.996, "expectancy_pct": -0.005001},      # «1.00»: it is not «below 1»
        "no_loss": {"profit_factor": None, "expectancy_pct": 2.0, "round_trips": 3},
        "no_trade": {"profit_factor": None, "expectancy_pct": None, "round_trips": 0},
    }
    u = page("""
      const cases = %s, out = {};
      const p = await loaded();
      for (const [name, metrics] of Object.entries(cases)) {
        if (Object.keys(out).length) { p.run("backtest()"); await p.settle(); }
        out[name] = await p.backtested(BT(metrics));
      }
      return out;
    """ % json.dumps(cases))
    word = lambda view, field: re.findall(r"<small>(.*?)</small>", stat(view, field))[1:]   # after the label
    pf, e = stat(u["limit"], "profit_factor"), stat(u["limit"], "expectancy_pct")
    assert 'class="stat pos"' in pf and "<b>1.50</b>" in pf and "≥ 1.5" in pf, "exactly 1.5 is already «≥ 1.5»"
    assert 'class="stat"' in e and "<b>0.00</b>" in e and "negative" not in e and "positive" not in e, e
    pf, e = stat(u["nearly"], "profit_factor"), stat(u["nearly"], "expectancy_pct")
    assert 'class="stat pos"' in pf and "<b>1.50</b>" in pf and "≥ 1.5" in pf, "shown as 1.50: treated as 1.50"
    assert 'class="stat"' in e and "<b>0.00</b>" in e and "negative" not in e, "shown as 0.00: neither red nor «negative»"
    pf, e = stat(u["under"], "profit_factor"), stat(u["under"], "expectancy_pct")
    assert 'class="stat"' in pf and "<b>1.49</b>" in pf and word(u["under"], "profit_factor") == [], pf
    assert "<b>0.00</b>" in e and "positive" not in e, e
    pf, e = stat(u["one"], "profit_factor"), stat(u["one"], "expectancy_pct")
    assert "<b>1.00</b>" in pf and "below 1" not in pf, pf
    assert 'class="stat neg"' in e and "<b>-0.01</b>" in e and "negative" in e, e
    pf = stat(u["no_loss"], "profit_factor")
    assert "<b>—</b>" in pf and word(u["no_loss"], "profit_factor") == ["no losses"], pf
    assert word(u["no_trade"], "profit_factor") == [], "without closed trades there is nothing to say"


def test_backtest_small_sample_badge_and_confidence_intervals(page):
    small, big, no_ci = page("""
      const p = await loaded();
      const out = [await p.backtested(BT())];
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT({ sample_warning: false, round_trips: 40 })));
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT({ round_trips: 1, expectancy_ci95_pct: null, win_rate_ci95_pct: null })));
      return out;
    """)
    s = small["bt-sample"]
    assert not s["hidden"] and '<span class="badge warn">small sample</span>' in s["html"]
    assert "fewer than 30 closed trades (4)" in s["text"] and "not very reliable" in s["text"]
    assert big["bt-sample"]["hidden"], "with 40 closed trades there is no badge"
    assert tiles(small)["Win rate %"] == ["25.00", "95% CI: from 0.00 to 75.00"]
    assert "95% CI" in stat(small, "expectancy_pct")
    assert "95% CI" not in no_ci["metrics"]["text"] + no_ci["more-stats-body"]["text"], "without an interval nothing is written"
    assert not no_ci["bt-sample"]["hidden"] and "(1)" in no_ci["bt-sample"]["text"]


def test_backtest_trade_table_marks_the_open_trade(page):
    u = page("""
      const p = await loaded();
      const body = BT();
      body.round_trips.splice(1, 0, TRIP({ entry_time: "2025-07-03", exit_time: "2025-09-15", net_pct: 0.3, pnl: -12.5, fees: 1234.5 }),
        TRIP({ entry_time: "2025-10-01", exit_time: "2025-10-02", net_pct: 0.004, pnl: -0.004 }));
      return p.backtested(body);
    """)
    table = u["trades"]["html"]
    assert not u["trades"]["hidden"]
    head = re.search(r"<thead>.*?</thead>", table, re.S).group(0)
    assert [text_of(h).strip() for h in re.findall(r"<th[^>]*>.*?</th>", head)] == \
        ["Entry", "Exit", "Bars", "Net %", "P&amp;L", "Commissions", "Status", "Reason"]
    rows = trade_rows(u)
    assert len(rows) == 5
    # Most recent first: the open trade, recognizable by the word and not only by the color.
    # Its «exit» is not a sell: it is valued at the last close.
    assert 'class="open"' in rows[0]
    assert cells(rows[0]) == ["2026-08-25", "— (last close)", "68", "+5.38", "+516.02", "9.80", "open", "—"]
    assert "open" not in rows[4]
    assert cells(rows[4]) == ["2025-05-21", "2025-06-16", "18", "-4.08", "-407.60", "9.80", "closed", "signal"]
    tones = lambda row: re.findall(r"<td( class=\"(?:pos|neg)\")?>", row)
    assert tones(rows[0]) == ["", "", "", ' class="pos"', ' class="pos"', "", "", ""]
    assert tones(rows[4]) == ["", "", "", ' class="neg"', ' class="neg"', "", "", ""]
    # Net % and P&L of different sign: each cell has the color of its own number.
    assert cells(rows[3])[3:6] == ["+0.30", "-12.50", "1,234.50"]
    assert tones(rows[3])[3:5] == [' class="pos"', ' class="neg"']
    # Shown as «0.00»: neither sign nor color, even if the raw number is not zero.
    assert cells(rows[2])[3:5] == ["0.00", "0.00"] and tones(rows[2])[3:5] == ["", ""]
    assert u["trades-summary"]["text"] == "5 trades: 4 closed, 1 open (valued at the last close)."
    assert u["trades-more"]["hidden"], "with 5 trades «Show all» is not needed"


def test_backtest_trade_table_is_cut_to_ten_rows_with_show_all(page):
    cut, full, back, again = page("""
      const p = await loaded();
      const trips = Array.from({ length: 14 }, (_, i) => TRIP({ entry_time: "2025-01-" + String(i + 1).padStart(2, "0") }));
      const many = BT({}, { round_trips: trips });
      const cut = await p.backtested(many);
      p.el("trades-more").click();
      const full = p.bt();
      p.el("trades-more").click();
      const back = p.bt();
      p.el("trades-more").click();
      p.run("backtest()"); await p.settle();
      return [cut, full, back, await p.backtested(many)];
    """)
    body = lambda v: re.search(r"<tbody>.*?</tbody>", v["trades"]["html"], re.S).group(0)
    assert body(cut).count("<tr") == 10 and "2025-01-14" in body(cut) and "2025-01-04" not in body(cut)
    assert not cut["trades-more"]["hidden"] and cut["trades-more"]["text"] == "Show all (14)"
    assert cut["trades-more"]["expanded"] == "false"
    assert body(full).count("<tr") == 14 and "2025-01-01" in body(full)
    assert full["trades-more"]["text"] == "Show only the latest 10" and full["trades-more"]["expanded"] == "true"
    assert body(back).count("<tr") == 10 and back["trades-more"]["text"] == "Show all (14)"
    assert body(again).count("<tr") == 10 and again["trades-more"]["expanded"] == "false", \
        "a new backtest starts again from the last 10 rows"


def test_backtest_missing_values_are_dashes(page):
    u, empty, none = page("""
      const p = await loaded();
      const nothing = Object.fromEntries(["cagr_pct", "sharpe_ratio", "max_drawdown_pct", "win_rate_pct", "avg_trade_pct",
        "profit_factor", "expectancy_pct", "accuracy_magnitude_pct", "accuracy_frequency_pct", "best_trade_pct",
        "worst_trade_pct", "fragility_ratio", "calmar_ratio", "exposure_pct", "max_drawdown_duration_bars",
        "max_consecutive_wins", "max_consecutive_losses", "expectancy_ci95_pct", "win_rate_ci95_pct", "start",
        "data_start", "warmup_bars", "buy_and_hold_return_pct", "num_trades", "open_trades"].map(k => [k, null]));
      const u = await p.backtested(BT({ ...nothing, round_trips: 0 }, { round_trips: [
        TRIP({ exit_time: null, exit_price: null, bars: null, net_pct: null, pnl: null, fees: null, status: "open" }), TRIP({ net_pct: undefined, pnl: NaN })] }));
      p.run("backtest()"); await p.settle();
      const body = BT({ round_trips: 0, win_rate_pct: null });
      delete body.round_trips; delete body.metrics.params; delete body.metrics.expectancy_ci95_pct; delete body.symbol;
      const empty = await p.backtested(body);
      p.run("backtest()"); await p.settle();
      return [u, empty, await p.backtested(BT({ round_trips: 0, open_trades: 0 }, { round_trips: [] }))];
    """)
    for view in (u, empty, none):
        for part in BT_PARTS:
            for word in ("null", "NaN", "undefined", "Infinity", "[object"):
                assert word not in view[part]["text"], (part, view[part]["text"])
    # open_trades is missing: the open trades are counted from the table (one), the closed ones are 0.
    assert tiles(u)["Win rate %"] == ["—", ""] and tiles(u)["Trades"] == ["1", "1 open"]
    for field in ("expectancy_pct", "profit_factor", "fragility_ratio", "calmar_ratio", "max_consecutive_wins", "num_trades"):
        s = stat(u, field)
        assert "<b>—</b>" in s and "neg" not in s and "pos" not in s and "negative" not in s, s
    assert u["bt-period-note"]["text"] == "Evaluated from — to 2026-11-27: 455 bars."
    rows = trade_rows(u)
    assert cells(rows[1]) == ["2025-05-21", "—", "—", "—", "—", "—", "open", "—"]
    assert "neg" not in rows[0] and "pos" not in rows[0]
    # Response without a trade table (an older API): the card says so, and does not
    # confuse it with a period without trades.
    assert empty["trades"]["text"] == "Trade table not available." and empty["trades-more"]["hidden"]
    assert empty["trades-summary"]["text"] == ""
    assert empty["bt-execution"]["hidden"] and empty["metrics"]["html"].count('class="metric"') == 9
    assert empty["bt-params"]["text"] == "Results for — · 1d candles · period 2y · SMA — · capital — · commission — bps · slippage — bps."
    assert none["trades"]["text"] == "No trades in the period." and tiles(none)["Trades"] == ["0", ""]


def test_backtest_fields_are_never_inserted_as_markup(page):
    evil_text = '<img src=x onerror="alert(1)">'
    u = page("""
      const evil = '<img src=x onerror="alert(1)">';
      const p = await loaded();
      p.el("bt-period").value = evil;
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 200, BT(), { nth: 0 });           // the opening's request, by now superseded
      await p.respond("/api/backtest", 200, BT({ start: evil, end: evil, data_start: evil, pending_order: evil, warmup_bars: evil,
        bars: evil, round_trips: evil, open_trades: evil, expectancy_pct: evil, profit_factor: evil, win_rate_pct: evil, total_return_pct: evil,
        num_trades: evil, max_consecutive_wins: evil, expectancy_ci95_pct: [evil, evil], win_rate_ci95_pct: evil,
        sample_warning: evil, exit_reasons: { [evil]: 2, stop_loss: evil, take_profit: 1 },
        params: { execution: evil, short_window: evil, long_window: evil, initial_capital: evil, fee_bps: evil, slippage_bps: evil,
                  position_size_pct: evil, stop_loss_pct: evil, take_profit_pct: 5, trailing_pct: evil } },
        { symbol: evil, interval: evil, period: evil, data_source: evil, data_as_of: evil,
          equity_curve: [{ date: evil, equity: 1, benchmark: 1, in_market: 0 }], trades: [{ date: evil, side: evil }],
          round_trips: [TRIP({ entry_time: evil, exit_time: evil, status: evil, bars: evil, net_pct: evil, pnl: evil, fees: evil, exit_reason: evil }),
                        TRIP({ exit_time: evil, exit_reason: evil })] }));
      await p.respond("/api/backtest/costs", 200, { rows: [{ fee_multiplier: evil, slippage_bps: evil, total_return_pct: evil, sharpe_ratio: evil }],
        break_even_brackets: [{ fee_multiplier_interval: [evil, evil], slippage_bps: evil }] });
      const first = { ...p.bt(), aria: p.chart().aria };
      p.run("backtest()"); await p.settle();
      const failed = await p.backtested({ detail: evil }, 422);
      p.run("backtest()"); await p.settle();
      const listed = await p.backtested({ detail: [{ loc: ["query", evil], msg: evil }] }, 422);   // FastAPI's list
      // The bot's status can also carry any text into the form and the line below the button.
      const q = makePage(); await q.settle();
      await q.respond("/api/status", 200, STATUS({ symbol: evil, params: { interval: evil, period: evil, short_window: 5, long_window: 9 } }));
      await q.respond("/api/logs", 200, LOGS()); await q.backtested(BT());
      q.el("bt-bot").click(); await q.settle();
      return [first, failed, listed, q.bt(), p.look().markup + q.look().markup];
    """)
    assert evil_text in u[1]["bt-params"]["text"] and evil_text in u[2]["bt-params"]["text"]
    assert evil_text in u[3]["bt-bot-note"]["text"] and u[3]["bt-bot-note"]["html"] == ""
    u = [*u[:2], u[4], u[2], u[3]]
    for view in (u[0], u[1], u[3], u[4]):
        for part in BT_PARTS:
            assert "<img" not in view[part]["html"], (part, view[part]["html"])
    assert "<img" not in u[2]
    assert "&lt;img" in u[0]["trades"]["html"] and "&lt;img" in u[0]["metrics"]["html"]
    # The notes are written as text (textContent): the field reads as it is, without turning into markup.
    for part in ("bt-pending", "bt-period-note", "bt-execution", "bt-params"):
        assert u[0][part]["html"] == "" and evil_text in u[0][part]["text"], part
    escaped = '&lt;img src=x onerror=&quot;alert(1)&quot;&gt;'
    assert f"<td>{escaped}</td></tr>" in u[0]["trades"]["html"], "unknown exit reason: shown as it is, escaped"
    assert f"{escaped} 2" in u[0]["more-stats-body"]["html"], "exit_reasons: even an unknown reason goes through esc()"
    assert u[0]["bt-stops"]["html"] == "" and not u[0]["bt-stops"]["hidden"], "the stops note is text"
    assert u[1]["bt-params"]["text"].startswith("Error: ") and u[1]["bt-params"]["html"] == ""


def test_backtest_chart_marks_trades_on_the_execution_bar_and_keeps_the_exit_bar_blue(page):
    c, close = page("""
      const p = await loaded();
      await p.backtested(BT());
      const first = p.chart();
      p.run("backtest()"); await p.settle();
      await p.backtested(BT({ params: { execution: "close" } }));
      return [first, p.chart()];
    """)
    # Curve: in_market 0 1 0 0; BUY executed on the second bar, SELL on the third.
    assert c["labels"] == ["2025-03-03", "2025-03-04", "2025-03-05", "2025-03-06"]
    assert c["equity"] == [10000.0, 9882.91, 9892.4, 9892.4]
    assert c["benchmark"] == [10000.0, 9999.46, 9990.0, 9995.0], "the drawn Buy & Hold is the API's"
    assert c["radius"] == [0, 5, 5, 0], "one marker per execution, on the bar of its date"
    assert c["style"] == ["circle", "triangle", "triangle", "circle"]
    assert c["rotation"] == [0, 0, 180, 0], "the SELL is the upside-down triangle"
    assert c["fill"] == ["transparent", "#22c55e", "#ef4444", "transparent"]
    # The segment that reaches the exit bar stays blue and solid; dashed grey only afterwards.
    assert c["line"] == [None, "blue", "blue", "#6b7280"]
    assert c["dash"] == [None, False, False, True]
    assert c["tips"] == [["Position: in cash"], ["Position: LONG", "Trade: BUY"],
                         ["Position: exit at the open (invested until the open)", "Trade: SELL"], ["Position: in cash"]]
    assert close["tips"][2] == ["Position: exit (sell commission)", "Trade: SELL"]
    # Tooltip and axes with the same numbers as the rest of the card.
    assert c["label"] == "Strategy SPY: 9,589.57" and c["tick"] == "13,000"
    assert "SPY" in c["aria"] and "2025-03-03" in c["aria"] and "2025-03-06" in c["aria"]
    assert close["made"] == 2 and close["live"] == 1, "the previous chart is destroyed"


def test_backtest_cost_table_shows_each_cell_in_its_place(page):
    u = page("""
      const p = await loaded();
      await p.respond("/api/backtest", 200, BT());
      const cell = (m, s, r, sh) => ({ fee_multiplier: m, slippage_bps: s, total_return_pct: r, sharpe_ratio: sh });
      await p.respond("/api/backtest/costs", 200, { rows: [cell(1, 0, 1234.5, 1.18), cell(2, 0, 0.61, 0.07), cell(1, 5, -0.29, -0.03), cell(2, 5, null, null)],
        break_even_brackets: [{ fee_multiplier_interval: [1, 2], slippage_bps: 5 }] });
      return p.bt();
    """)
    table = u["costs"]["html"]
    rows = re.findall(r"<tr>.*?</tr>", table, re.S)
    assert [text_of(c).strip() for c in re.findall(r"<th[^>]*>.*?</th>", rows[0])] == ["Slippage \\ Commissions", "×1", "×2"]
    assert [text_of(c).strip() for c in re.findall(r"<t[hd][^>]*>.*?</t[hd]>", rows[1])] == ["0 bps", "1,234.50", "0.61"]
    assert [text_of(c).strip() for c in re.findall(r"<t[hd][^>]*>.*?</t[hd]>", rows[2])] == ["5 bps", "-0.29", "—"]
    tones = lambda row: re.findall(r'<td(?: class="(pos|neg)")? title="([^"]*)"', row)
    assert tones(rows[1]) == [("pos", "Sharpe 1.18"), ("pos", "Sharpe 0.07")]
    assert tones(rows[2]) == [("neg", "Sharpe -0.03"), ("", "Sharpe —")]
    assert "style=" not in table
    assert "The return changes sign between ×1 and ×2 (slippage 5 bps)." in u["costs"]["text"]


# ------------------------------------------- Backtest form
def test_backtest_form_has_its_fields_and_the_advanced_block():
    for element_id in ("bt-symbol", "bt-interval", "bt-period", "bt-short", "bt-long", "bt-advanced", "bt-capital", "bt-fee",
                       "bt-slippage", "bt-exec", "bt-exec-note", "bt-bot", "bt-bot-note", "bt-mock"):
        assert HTML.count(f'id="{element_id}"') == 1, element_id
    for select in ("bt-interval", "bt-period", "bt-exec"):
        assert re.search(rf'<label>[^<]+<select id="{select}"', HTML), f"{select} must be a list with its own label"
    # The less-used fields are in a collapsible block, closed on opening (on the phone the form stays short).
    block = re.search(r'<details id="bt-advanced"[^>]*>(.*?)</details>', HTML, re.S)
    assert block and "open" not in block.group(0).split(">")[0]
    assert re.search(r"<summary>Advanced options</summary>", block.group(1))
    for field in ("bt-capital", "bt-fee", "bt-slippage", "bt-exec", "bt-exec-note"):
        assert f'id="{field}"' in block.group(1), field
    for field in ("bt-symbol", "bt-interval", "bt-period", "bt-short", "bt-long", "bt-run", "bt-bot"):
        assert f'id="{field}"' not in block.group(1), field
    # «close» is for comparison only, and the line tied to the field says so.
    assert "only useful to compare" in re.search(r'<div[^>]*id="bt-exec-note"[^>]*>(.*?)</div>', HTML, re.S).group(1)
    assert re.search(r'<select id="bt-exec"[^>]*aria-describedby="bt-exec-note"', HTML)
    # On opening: SPY, daily candles, 2 years, with the bot's starting costs.
    for field, value in (("bt-symbol", "SPY"), ("bt-short", "20"), ("bt-long", "50"), ("bt-capital", "10000"), ("bt-fee", "5"), ("bt-slippage", "0")):
        assert re.search(rf'<input id="{field}"[^>]*value="{value}"', HTML), field
    assert 'fillSelect("bt-interval", BT_INTERVALS, "1d")' in SCRIPT and 'fillSelect("bt-period", BT_PERIODS, "2y")' in SCRIPT
    # The bot button starts disabled, with the explanation tied to the button.
    assert re.search(r'<button id="bt-bot"[^>]*aria-describedby="bt-bot-note"[^>]*aria-disabled="true"[^>]*>Use the bot configuration</button>', HTML)
    assert "Simulated data, not market data" in re.search(r'<div[^>]*id="bt-mock"[^>]*hidden>(.*?)</div>', HTML, re.S).group(1)


def test_position_size_and_stop_fields_are_in_the_advanced_block():
    # Share invested (100 on opening) and stops (empty = off), text with the decimal keyboard.
    block = re.search(r'<details id="bt-advanced"[^>]*>(.*?)</details>', HTML, re.S).group(1)
    for field, label, value in (("bt-size", "Share invested (%)", "100"), ("bt-stop", "Stop loss (%)", ""),
                                ("bt-target", "Take profit (%)", ""), ("bt-trailing", "Trailing stop (%)", "")):
        assert HTML.count(f'id="{field}"') == 1, field
        tag = re.search(rf'<label>{re.escape(label)}<input id="{field}"[^>]*>', block)
        assert tag, f"{field} must be in «Advanced options» with the label {label}"
        tag = tag.group(0)
        assert 'type="text"' in tag and 'inputmode="decimal"' in tag and f'value="{value}"' in tag, tag
        assert "bt-decimal-note" in tag and "bt-stops-help" in tag, tag
    help_text = re.search(r'<div[^>]*id="bt-stops-help"[^>]*>(.*?)</div>', block, re.S).group(1)
    # The bot applies the stops if set, from the candle after the buy one.
    assert "empty" in help_text and "STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT" in help_text and "after the purchase" in help_text, help_text
    assert "the bot does not apply them" not in HTML
    # The result note with the stops active is on the card, hidden on opening, and is not a live region.
    tag = re.search(r'<div[^>]*id="bt-stops"[^>]*>', HTML).group(0)
    assert "hidden" in tag and "aria-live" not in tag and "role=" not in tag, tag


@needs_node
def test_backtest_intervals_and_periods_are_the_ones_the_api_accepts():
    from utils.data_fetcher import BACKTEST_INTERVALS, BACKTEST_PERIODS, check_backtest_range

    assert run_js("[Object.keys(BT_INTERVALS), Object.keys(BT_PERIODS)]") == [list(BACKTEST_INTERVALS), list(BACKTEST_PERIODS)]
    allowed = run_js("Object.fromEntries(Object.keys(BT_INTERVALS).map(i => [i, Object.keys(BT_PERIODS).filter(p => periodAllowed(i, p))]))")
    for interval in BACKTEST_INTERVALS:
        for period in BACKTEST_PERIODS:
            try:
                check_backtest_range(period, interval)
                ok = True
            except ValueError:
                ok = False
            assert (period in allowed[interval]) == ok, (interval, period, ok)
    assert allowed["1m"] == ["1d", "5d", "7d"] and allowed["5m"] == ["1d", "5d", "7d", "1mo", "60d"]
    assert allowed["1h"] == [p for p in BACKTEST_PERIODS if p not in ("5y", "10y", "max")] and allowed["1d"] == list(BACKTEST_PERIODS)
    assert run_js("Object.keys(BT_INTERVALS).map(longestPeriod)") == ["7d", "60d", "60d", "60d", "2y", "2y", "max", "max", "max"]
    assert run_js("""[periodAllowed("90m", "5d"), periodAllowed("1d", "3d"), periodAllowed("toString", "1d"), periodAllowed("1d", "constructor"),
      periodAllowed(null, undefined), longestPeriod("90m")]""") == [False, False, False, False, False, None]


@needs_node
def test_dates_with_the_time_are_readable_and_daily_ones_are_unchanged():
    assert run_js("""[when("2025-03-03"), when("2026-11-27T13:35:00"), when("2026-11-27T09:05:00.123456"), when("2026-11-27T13:35:00+00:00"),
      when("2026-11-27T13:35:00Z"), when("2026-11-27T13:35"), when(null), when(undefined), when(""), when("bogus"), when(12), when("<b>T")]""") == \
        ["2025-03-03", "2026-11-27 13:35", "2026-11-27 09:05", "2026-11-27 13:35", "2026-11-27 13:35", "2026-11-27 13:35",
         "—", "—", "—", "bogus", "12", "<b>T"]
    # Intraday data arrive in UTC without offset (or with zero offset). A non-zero offset
    # is not UTC: it stays written next to the time, and the page does not call it «UTC».
    assert run_js("""[when("2026-11-27T09:30:00-05:00"), when("2026-11-27T15:00:00+0530"), when("2026-11-27T13:35:00-00:00"),
      when("2026-11-27T13:35:00+0000")]""") == ["2026-11-27 09:30 -05:00", "2026-11-27 15:00 +05:30", "2026-11-27 13:35", "2026-11-27 13:35"]
    assert run_js("""[timeKind("2025-03-03"), timeKind("2026-11-27T13:35:00"), timeKind("2026-11-27T13:35:00Z"), timeKind("2026-11-27T13:35:00+00:00"),
      timeKind("2026-11-27T09:30:00-05:00"), timeKind(null), timeKind("bogus"), timeKind(5)]""") == \
        ["date", "utc", "utc", "utc", "offset", None, None, None]


@needs_node
def test_api_error_detail_is_plain_text():
    assert run_js("""[detailText("With 5m candles the source gives at most 60 days of history.", 422),
      detailText([{ type: "less_than_equal", loc: ["query", "fee_bps"], msg: "Input should be less than or equal to 500", input: "900" }], 422),
      detailText([{ loc: ["query", "a"], msg: "one" }, { loc: ["query", "b"], msg: "two" }], 422),
      detailText(undefined, 503), detailText(null, 500), detailText("", 500), detailText({ a: 1 }, 400), detailText([null, "x"], 422), detailText([], 422)]""") == [
        "With 5m candles the source gives at most 60 days of history.",
        "fee_bps: Input should be less than or equal to 500", "a: one; b: two",
        "HTTP 503", "HTTP 500", "HTTP 500", '{"a":1}', "null; x", "HTTP 422"]


@needs_node
def test_bot_config_reads_the_status_with_fallbacks_for_an_old_state_file():
    full = {"symbol": "BTC-USD", "params": {"short_window": 20, "long_window": 50, "fee_bps": 5.0, "slippage_bps": 0.0,
            "initial_capital": 10000.0, "position_size_pct": 100.0, "interval": "5m", "period": "5d"},
            "data_interval": "1h", "data_period": "1mo"}
    got = run_js("botConfig(%s)" % json.dumps(full))
    assert got == {"symbol": "BTC-USD", "short_window": 20, "long_window": 50, "initial_capital": 10000, "fee_bps": 5,
                   "slippage_bps": 0, "position_size_pct": 100, "interval": "5m", "period": "5d"}
    # Share limited to [0, 100] like the bot does (a stale status may carry the raw value); fixed quantity only if > 0.
    sized = lambda **p: run_js("botConfig(%s)" % json.dumps({"symbol": "SPY", "params": p}))
    assert sized(position_size_pct=150) == {"symbol": "SPY", "position_size_pct": 100}
    assert sized(position_size_pct=-3, trade_quantity=0) == {"symbol": "SPY", "position_size_pct": 0}
    assert sized(position_size_pct=40, trade_quantity=2.5) == {"symbol": "SPY", "position_size_pct": 40, "trade_quantity": 2.5}
    assert sized(position_size_pct="40", trade_quantity=-1) == {"symbol": "SPY"}
    # Status written before the new fields existed: candles and period from the top level.
    old = {"symbol": "SPY", "params": {"short_window": 10, "long_window": 30, "fee_bps": 5}, "data_interval": "1d", "data_period": "2y"}
    assert run_js("botConfig(%s)" % json.dumps(old)) == {"symbol": "SPY", "short_window": 10, "long_window": 30, "fee_bps": 5,
                                                         "interval": "1d", "period": "2y"}
    # Those are missing too: the form values stay (no invented key).
    assert run_js('botConfig({ symbol: "SPY", params: { short_window: 10 } })') == {"symbol": "SPY", "short_window": 10}
    assert run_js('botConfig({ symbol: " ", params: { short_window: "10", fee_bps: null, interval: 5, period: "" } })') is None
    assert run_js("[botConfig(null), botConfig(undefined), botConfig({}), botConfig([]), botConfig('x'), botConfig({ params: 3 })]") == [None] * 6


FIRST_QUERY = {"symbol": "SPY", "interval": "1d", "period": "2y", "short_window": "20", "long_window": "50",
               "initial_capital": "10000", "fee_bps": "5", "slippage_bps": "0", "execution": "next_open",
               "position_size_pct": "100"}


def test_backtest_request_always_carries_interval_period_and_costs_and_costs_ask_the_same(page):
    first, costs, form, later, later_costs, static = page("""
      const p = await loaded();
      const first = p.query("/api/backtest?"), form = p.form();
      await p.respond("/api/backtest", 200, BT());
      const costs = p.query("/api/backtest/costs");
      await p.respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] });
      // form changed: everything in the form goes into the two requests.
      p.el("bt-symbol").value = "BTC-USD"; p.change("bt-interval", "5m"); p.el("bt-period").value = "5d";
      p.el("bt-short").value = "5"; p.el("bt-long").value = "9"; p.el("bt-capital").value = "2500.5";
      p.el("bt-fee").value = "7.5"; p.el("bt-slippage").value = "5"; p.el("bt-exec").value = "close";
      p.el("bt-run").click(); await p.settle();
      const later = p.query("/api/backtest?");
      p.el("bt-symbol").value = "LATER";          // changed during the calculation: the costs ask what the backtest asked
      await p.respond("/api/backtest", 200, BT());
      const laterCosts = p.query("/api/backtest/costs");
      // Without a server: the same parameters reach the Python in the browser.
      const s = makePage({ staticSite: true }); await s.settle();
      let got = null;
      s.ctx.__seen = (q) => { got = Object.fromEntries(q.entries()); };
      s.run("staticGet = async (path, q) => { __seen(q); return new Promise(() => {}); }");
      s.run("backtest()"); await s.settle();
      return [first, costs, form, later, laterCosts, got];
    """)
    assert first == FIRST_QUERY, "on opening: SPY, daily, 2 years, with explicit interval and period"
    assert costs == first, "the costs are computed on the same parameters as the backtest"
    assert {k: form[k] for k in FIRST_QUERY} == FIRST_QUERY
    assert later == {"symbol": "BTC-USD", "interval": "5m", "period": "5d", "short_window": "5", "long_window": "9",
                     "initial_capital": "2500.5", "fee_bps": "7.5", "slippage_bps": "5", "execution": "close",
                     "position_size_pct": "100"}
    assert later_costs == later
    assert static == FIRST_QUERY
    # Lists: each option has the API code as value and a readable name.
    assert form["options"]["bt-exec"][0][0] == "next_open" and form["options"]["bt-exec"][1][0] == "close"
    assert "comparison only" in form["options"]["bt-exec"][1][1]
    assert ["5m", "5 minutes (5m)"] in form["options"]["bt-interval"] and ["2y", "2 years (2y)"] in form["options"]["bt-period"]


def test_periods_not_allowed_for_the_interval_cannot_be_chosen(page):
    daily, five, one, hour, back, kept, forced, picked = page("""
      const p = await loaded();
      const out = [p.form()];
      p.change("bt-interval", "5m"); out.push(p.form());      // was 2y: not allowed → the longest allowed
      p.change("bt-interval", "1m"); out.push(p.form());      // it was 60d → 7d
      p.el("bt-period").value = "5d";
      p.change("bt-interval", "1h"); out.push(p.form());      // 5d stays: it is allowed
      p.change("bt-interval", "1d"); p.el("bt-period").value = "10y";
      p.change("bt-interval", "60m"); out.push(p.form());     // 10y → 2y
      p.change("bt-interval", "1wk"); out.push(p.form());     // everything allowed, 2y stays
      // A period not allowed put in the form without going through the list (values restored by the
      // browser after a reload): the request does not carry it.
      await p.backtested(BT());
      p.change("bt-interval", "5m"); p.el("bt-period").value = "1y";
      p.el("bt-run").click(); await p.settle();
      out.push({ ...p.form(), query: p.query("/api/backtest?") });
      p.change("bt-period", "max"); out.push(p.form());
      return out;
    """)

    assert daily["disabled"] == [] and daily["period"] == "2y"
    assert five["disabled"] == ["3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"] and five["period"] == "60d"
    assert one["disabled"] == ["1mo", "60d", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"] and one["period"] == "7d"
    assert hour["disabled"] == ["5y", "10y", "max"] and hour["period"] == "5d"
    assert back["disabled"] == ["5y", "10y", "max"] and back["period"] == "2y"
    assert kept["disabled"] == [] and kept["period"] == "2y"
    assert forced["query"]["interval"] == "5m" and forced["query"]["period"] == "60d" and forced["period"] == "60d"
    assert picked["period"] == "60d", "even when chosen by command, a disabled period does not stay in the form"


def test_use_bot_config_fills_the_form_and_runs_the_backtest(page):
    before, after, old, partial = page("""
      const bot = { symbol: "BTC-USD", data_interval: "5m", data_period: "5d", params: { short_window: 12, long_window: 26, fee_bps: 7.5,
        slippage_bps: 5, initial_capital: 2500, position_size_pct: 50, interval: "5m", period: "5d" } };
      const p = await loaded({}, STATUS(bot));
      await p.backtested(BT());
      p.el("bt-exec").value = "close";
      const before = { ...p.bt(), form: p.form(), sent: p.open("/api/backtest").length };
      p.el("bt-bot").click(); await p.settle();
      const after = { ...p.bt(), form: p.form(), query: p.query("/api/backtest?"), sent: p.open("/api/backtest?").length };
      // Status written by an earlier version: without interval and period in params.
      const q = await loaded({}, STATUS({ symbol: "QQQ", data_interval: "1h", data_period: "1mo", params: { short_window: 10, long_window: 30, fee_bps: 5 } }));
      await q.backtested(BT());
      q.el("bt-capital").value = "777";
      q.el("bt-bot").click(); await q.settle();
      const old = { ...q.bt(), form: q.form(), query: q.query("/api/backtest?") };
      // data_interval and data_period are missing too: candles and period stay those of the form.
      const r = await loaded({}, STATUS({ symbol: "QQQ", data_interval: undefined, data_period: undefined, params: { short_window: 10, long_window: 30 } }));
      await r.backtested(BT());
      r.change("bt-interval", "1wk"); r.el("bt-period").value = "5y";
      r.el("bt-bot").click(); await r.settle();
      return [before, after, old, { ...r.bt(), form: r.form(), query: r.query("/api/backtest?") }];
    """)
    assert not before["bt-bot"]["busy"], "once the status has arrived the button is active"
    assert before["sent"] == 0
    want = {"symbol": "BTC-USD", "interval": "5m", "period": "5d", "short_window": "12", "long_window": "26",
            "initial_capital": "2500", "fee_bps": "7.5", "slippage_bps": "5", "execution": "next_open", "position_size_pct": "50"}
    assert after["query"] == want and after["sent"] == 1, "the backtest starts at once, with the status values"
    assert {k: after["form"][k] for k in want} == {**want, "fee_bps": "7.5"}, \
        "also the bot's share invested; decimals with the comma, as the form's user writes them"
    assert after["form"]["disabled"] == ["3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"], "the periods follow the bot's candles"
    assert after["bt-run"]["busy"] and after["bt-bot"]["busy"], "during the calculation the two buttons are busy"
    assert after["bt-bot-note"]["text"] == "Bot configuration loaded: BTC-USD, 5m candles, period 5d, share invested 50%."
    assert "the backtest uses 100%" not in SCRIPT, "the earlier notice is no longer true: the backtest uses the bot's share"
    assert old["query"] == {"symbol": "QQQ", "interval": "1h", "period": "1mo", "short_window": "10", "long_window": "30",
                            "initial_capital": "777", "fee_bps": "5", "slippage_bps": "0", "execution": "next_open",
                            "position_size_pct": "100"}
    assert partial["query"]["interval"] == "1wk" and partial["query"]["period"] == "5y" and partial["query"]["symbol"] == "QQQ"
    # Status with only some parameters: the line says which ones were loaded.
    assert partial["bt-bot-note"]["text"] == \
        "Bot configuration partly loaded: only symbol, short SMA and long SMA (the bot state says nothing else). The rest of the form was left as it was."
    assert old["bt-bot-note"]["text"] == \
        "Bot configuration partly loaded: only symbol, candles, period, short SMA, long SMA and commission (the bot state says nothing else). The rest of the form was left as it was."


def test_use_bot_config_with_candles_or_periods_the_backtest_does_not_have(page):
    odd, long, busy = page("""
      // 90-minute candles: the backtest does not have them. The rest loads, the backtest does not start by itself.
      const p = await loaded({}, STATUS({ symbol: "QQQ", params: { short_window: 10, long_window: 30, interval: "90m", period: "60d" } }));
      await p.backtested(BT());
      p.el("bt-bot").click(); await p.settle();
      const odd = { ...p.bt(), form: p.form(), sent: p.open("/api/backtest?").length };
      // Period longer than the source gives for those candles: reduced as the bot does.
      const q = await loaded({}, STATUS({ symbol: "QQQ", params: { short_window: 10, long_window: 30, interval: "5m", period: "2y" } }));
      await q.backtested(BT());
      q.el("bt-bot").click(); await q.settle();
      const long = { ...q.bt(), query: q.query("/api/backtest?") };
      // During a calculation the click does nothing: neither the form changes nor another request starts.
      const r = await loaded({}, STATUS({ symbol: "QQQ", params: { short_window: 10, long_window: 30, interval: "5m", period: "5d" } }));
      r.el("bt-bot").click(); await r.settle();
      return [odd, long, { ...r.bt(), form: r.form(), sent: r.open("/api/backtest?").length }];
    """)
    assert odd["sent"] == 0 and not odd["bt-run"]["busy"]
    assert odd["form"]["symbol"] == "QQQ" and odd["form"]["short_window"] == "10" and odd["form"]["interval"] == "1d" and odd["form"]["period"] == "2y"
    assert "90m" in odd["bt-bot-note"]["text"] and "choose candles and period" in odd["bt-bot-note"]["text"]
    assert long["query"]["interval"] == "5m" and long["query"]["period"] == "60d"
    assert "the bot's period 2y is not available with 5m candles" in long["bt-bot-note"]["text"]
    assert busy["sent"] == 1 and busy["form"]["symbol"] == "SPY" and busy["bt-bot"]["busy"]


def test_use_bot_config_is_disabled_with_a_reason_when_the_status_is_missing(page):
    start, error, back, none, empty = page("""
      const p = makePage(); await p.settle();
      const start = { ...p.bt(), sent: p.open("/api/backtest?").length };
      await p.respond("/api/status", 500, { detail: "broken" });
      await p.respond("/api/logs", 200, LOGS());
      await p.backtested(BT());
      p.el("bt-bot").click(); await p.settle();
      const error = { ...p.bt(), sent: p.open("/api/backtest?").length };
      await p.tick(); await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      const back = p.bt();
      // Without a server, the bot has not written its status yet.
      const s = makePage({ staticSite: true }); await s.settle();
      await s.respond("state/status.json", 404, null); await s.respond("state/logs.json", 404, null);
      // A status with nothing usable.
      const e = await loaded({}, STATUS({ symbol: null, params: {}, data_interval: null, data_period: null }));
      await e.backtested(BT());
      return [start, error, back, s.bt(), e.bt()];
    """)
    assert start["bt-bot"]["busy"], "before the status arrives the button is disabled"
    assert error["bt-bot"]["busy"] and error["sent"] == 0, "without a status the click starts nothing"
    assert error["bt-bot-note"]["text"] == "Bot configuration not available: the bot state does not load (see “Bot status”)."
    assert not back["bt-bot"]["busy"] and "not available" not in back["bt-bot-note"]["text"], "once the status is back the button is active again"
    assert none["bt-bot"]["busy"] and "the bot has not written its state yet" in none["bt-bot-note"]["text"]
    assert empty["bt-bot"]["busy"]
    assert empty["bt-bot-note"]["text"] == "Bot configuration not available: the bot state has no usable parameters."
    assert "has not written its state yet" not in empty["bt-bot-note"]["text"]


# True response of /api/backtest?symbol=BTC-USD&interval=5m&period=5d with mock data, shortened.
INTRADAY = """BT({ start: "2026-11-24T00:45:00", end: "2026-11-28T20:35:00", data_start: "2026-11-23T20:40:00", bars: 1391, bars_per_year: 105120 },
  { symbol: "BTC-USD", interval: "5m", period: "5d",
    equity_curve: [{ date: "2026-11-24T00:45:00", equity: 10000.0, benchmark: 10000.0, in_market: 0 },
                   { date: "2026-11-24T00:50:00", equity: 10026.24, benchmark: 10026.24, in_market: 1 },
                   { date: "2026-11-24T00:55:00", equity: 10011.1, benchmark: 10030.0, in_market: 0 }],
    trades: [{ date: "2026-11-24T00:50:00", side: "BUY", price: 100.0335 }, { date: "2026-11-24T00:55:00", side: "SELL", price: 99.7022 }],
    round_trips: [TRIP({ entry_time: "2026-11-24T00:50:00", exit_time: "2026-11-24T03:05:00" }),
                  TRIP({ entry_time: "2026-11-28T19:10:00", exit_time: "2026-11-28T20:35:00", status: "open" })] })"""


def test_intraday_backtest_shows_date_and_time_in_notes_chart_and_trades(page):
    u, c = page("""
      const p = await loaded();
      const view = await p.backtested(%s);
      return [view, p.chart()];
    """ % INTRADAY)
    assert u["bt-params"]["text"].startswith("Results for BTC-USD · 5m candles · period 5d · SMA 20/50")
    assert u["bt-period-note"]["text"] == \
        "Evaluated from 2026-11-24 00:45 to 2026-11-28 20:35 (UTC time): 1,391 bars (49 warm-up bars excluded, data from 2026-11-23 20:40)."
    # Axis and tooltip: the chart labels have readable date and time and are all different.
    assert c["labels"] == ["2026-11-24 00:45", "2026-11-24 00:50", "2026-11-24 00:55"]
    # The time is UTC and the page says so: in the tooltip title, below the axis, in the chart name and in the trade columns.
    assert c["title"] == "2026-11-24 00:45 UTC" and c["xTitle"] == {"display": True, "text": "UTC time", "color": "#8b95a1"}
    assert "(UTC time)" in c["aria"]
    head = re.search(r"<thead>.*?</thead>", u["trades"]["html"], re.S).group(0)
    assert [text_of(h).strip() for h in re.findall(r"<th[^>]*>.*?</th>", head)][:3] == ["Entry (UTC)", "Exit (UTC)", "Bars"]
    assert c["radius"] == [0, 5, 5] and c["rotation"] == [0, 0, 180], "the markers stay on the execution bar"
    assert "2026-11-24 00:45" in c["aria"] and "2026-11-24 00:55" in c["aria"] and "T00" not in c["aria"]
    rows = trade_rows(u)
    assert cells(rows[0])[:2] == ["2026-11-28 19:10", "— (last close)"]
    assert cells(rows[1])[:2] == ["2026-11-24 00:50", "2026-11-24 03:05"]
    for part in BT_PARTS:
        assert not re.search(r"\dT\d", u[part]["text"]), (part, "a raw ISO date is left")


def test_simulated_data_have_a_visible_warning_and_the_snapshot_date_only_for_snapshots(page):
    mock, real, snapshot, odd, failed = page("""
      const p = await loaded();
      const out = [await p.backtested(BT())];
      for (const extra of [{ data_source: "yahoo" }, { data_source: "snapshot", data_as_of: "2026-11-27T00:00:00" },
                           { data_source: "mock", data_as_of: "2026-11-27T00:00:00" }]) {
        p.run("backtest()"); await p.settle();
        out.push(await p.backtested(BT({}, extra)));
      }
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested({ detail: "no" }, 422));
      return out;
    """)
    assert not mock["bt-mock"]["hidden"], "with mock data the warning is shown"
    assert real["bt-mock"]["hidden"] and tiles(real)["Data"] == ["yahoo", ""]
    assert snapshot["bt-mock"]["hidden"] and tiles(snapshot)["Data"] == ["snapshot as of 2026-11-27", ""]
    # Without a server with non-daily candles the calculation uses the mock series: the snapshot's date is irrelevant.
    assert not odd["bt-mock"]["hidden"] and tiles(odd)["Data"] == ["mock", ""]
    assert failed["bt-mock"]["hidden"], "after an error the previous backtest's warning disappears"
    assert 'out.data_source === "snapshot"' in function_body("staticGet")


def test_backtest_errors_from_the_server_are_shown_as_they_arrive(page):
    text, listed, bare, costs = page("""
      const p = await loaded();
      const out = [];
      const detail = "With 5m candles the source gives at most 60 days of history: period=1y is not available (valid: 1d, 5d, 7d, 1mo, 60d).";
      out.push(await p.backtested({ detail }, 422));
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested({ detail: [{ type: "less_than_equal", loc: ["query", "fee_bps"], msg: "Input should be less than or equal to 500", input: "900" }] }, 422));
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 502, null, { json: false });      // a proxy's HTML page
      out.push(p.bt());
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 200, BT());
      await p.respond("/api/backtest/costs", 422, { detail });
      out.push(p.bt());
      return out;
    """)
    detail = "With 5m candles the source gives at most 60 days of history: period=1y is not available (valid: 1d, 5d, 7d, 1mo, 60d)."
    assert text["bt-params"]["text"] == "Error: " + detail and text["bt-params"]["html"] == ""
    assert listed["bt-params"]["text"] == "Error: fee_bps: Input should be less than or equal to 500"
    assert bare["bt-params"]["text"] == "Error: HTTP 502"
    assert costs["costs"]["text"] == "Error: " + detail and costs["costs"]["html"] == ""


# ---------------------------------------- Fixes from the second review round
def test_backtest_request_that_never_answers_becomes_an_error_and_frees_the_button(page):
    waiting, late, again, costs, static = page("""
      const p = await loaded();
      const waiting = { ...p.bt(), timers: p.timers() };
      await p.fireTimers();                                   // the 120 seconds pass
      const late = { ...p.bt(), chart: p.chart(), open: p.open("/api/backtest").length };
      // The button works again; the first request's answer, if it ever arrived, does not count.
      p.el("bt-run").click(); await p.settle();
      const again = { ...(await p.backtested(BT())), sent: p.query("/api/backtest?") };
      // Costs that never answer also end in an error, without touching the rest.
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 200, BT());
      const during = p.bt().costs.text;
      await p.fireTimers();
      const costs = { ...p.bt(), during };
      // Without a server, with Python that never finishes loading: longer limit, then error and a retry is possible.
      const s = makePage({ staticSite: true }); await s.settle();
      s.run("importPyodide = () => new Promise(() => {})");
      s.run("backtest()"); await s.settle();
      const timers = s.timers();
      await s.fireTimers();
      return [waiting, late, again, costs, { ...s.bt(), timers, pyReady: s.run("pyReady") }];
    """)
    assert waiting["bt-run"]["busy"] and waiting["bt-run"]["text"] == "Computing…" and waiting["cardBusy"] == "true"
    assert 120000 in waiting["timers"], "the backtest has a maximum time of 120 seconds"
    assert late["bt-params"]["text"] == "Error: no response within 120 seconds. Try again."
    assert not late["bt-run"]["busy"] and late["bt-run"]["text"] == "Run backtest" and late["cardBusy"] == "false"
    assert late["metrics"]["text"] == "" and late["chart"]["live"] == 0 and late["costs"]["text"] == "—"
    assert late["open"] == 0, "the hanging request is interrupted"
    assert tiles(again)["Return %"][0] == "1.06" and again["sent"] == FIRST_QUERY
    assert costs["during"] == "Computing…", "while the costs arrive the table says so"
    assert costs["costs"]["text"] == "Error: no response within 120 seconds. Try again."
    assert tiles(costs)["Return %"][0] == "1.06" and not costs["bt-run"]["busy"]
    assert 300000 in static["timers"] and 120000 not in static["timers"], "while Python loads the limit is longer"
    assert static["bt-params"]["text"] == \
        "Error: Python did not load in the browser within 300 seconds. Try again; if it happens again, reload the page."
    assert not static["bt-run"]["busy"] and static["pyReady"] is None, "the next attempt reloads Python from scratch"


def test_backtest_late_answer_after_the_timeout_changes_nothing(page):
    u = page("""
      const p = makePage(); await p.settle();
      await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      // The page under test does not abort the request (fetch without AbortController): the answer arrives after the maximum time.
      const sent = p.open("/api/backtest")[0];
      sent.opts.signal = null;
      await p.fireTimers();
      const before = p.bt();
      sent.done = true;
      sent.resolve({ ok: true, status: 200, json: async () => BT() });
      await p.settle();
      return [before, p.bt(), p.open("/api/backtest/costs").length];
    """)
    assert u[0]["bt-params"]["text"].startswith("Error: no response within 120 seconds")
    assert u[1]["bt-params"]["text"] == u[0]["bt-params"]["text"] and u[1]["metrics"]["text"] == ""
    assert not u[1]["bt-run"]["busy"]


def test_cost_table_colours_follow_the_number_as_it_is_shown(page):
    u = page("""
      const p = await loaded();
      await p.respond("/api/backtest", 200, BT());
      const cell = (m, r) => ({ fee_multiplier: m, slippage_bps: 0, total_return_pct: r, sharpe_ratio: 0 });
      await p.respond("/api/backtest/costs", 200, { rows: [cell(1, -0.004), cell(2, 0), cell(3, 0.004), cell(4, -0.005001), cell(5, 0.005), cell(6, "x")],
        break_even_brackets: [] });
      return p.bt();
    """)
    row = re.findall(r"<tr>.*?</tr>", u["costs"]["html"], re.S)[1]
    found = [(tone, text) for tone, text in re.findall(r'<td(?: class="(pos|neg)")?[^>]*>(.*?)</td>', row)]
    # −0.004 and 0 read «0.00»: neither color nor «-0.00».
    assert found == [("", "0.00"), ("", "0.00"), ("", "0.00"), ("neg", "-0.01"), ("pos", "0.01"), ("", "—")]


def test_the_short_row_is_announced_and_the_card_is_busy_while_computing(page):
    busy, done, failed = page("""
      const p = await loaded();
      const out = [p.bt()];
      out.push(await p.backtested(BT()));
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested({ detail: "no" }, 422));
      return out;
    """)
    assert busy["cardBusy"] == "true" and busy["bt-params"]["text"] == "", "during the calculation the line is empty: no half-way announcement"
    assert done["cardBusy"] == "false" and done["bt-params"]["text"].startswith("Results for SPY")
    assert "error" not in done["bt-params"]["cls"] and not done["bt-params"]["hidden"]
    assert failed["cardBusy"] == "false" and failed["bt-params"]["text"] == "Error: no" and "error" in failed["bt-params"]["cls"]
    assert not failed["bt-params"]["hidden"], "the announced line always stays on the page"
    assert 'setAttribute("aria-busy"' in function_body("setBusy")


def test_old_api_without_trade_counts_in_the_metrics(page):
    counted, unknown = page("""
      const p = await loaded();
      const old = BT(); delete old.metrics.round_trips; delete old.metrics.open_trades;
      const counted = await p.backtested(old);                // the trade table is there: its rows are counted
      p.run("backtest()"); await p.settle();
      const none = BT(); delete none.metrics.round_trips; delete none.metrics.open_trades; delete none.round_trips;
      return [counted, await p.backtested(none)];
    """)
    assert tiles(counted)["Trades"] == ["3", "2 closed, 1 open"]
    assert "fewer than 30 closed trades (2):" in counted["bt-sample"]["text"]
    assert tiles(unknown)["Trades"] == ["—", ""], "without a count no subtitle"
    assert "(—)" not in unknown["bt-sample"]["text"] and "fewer than 30 closed trades:" in unknown["bt-sample"]["text"]


@needs_node
def test_num_without_digits_never_writes_minus_zero():
    assert run_js("[num(-0), num(-0.00001), num(-0.00004), num(-0.00005), num(0.00001), num(-1.23456), num(1234.5), num(-0, 2)]") == \
        ["0", "0", "0", "-0.0001", "0", "-1.2346", "1,234.5", "0.00"]


def test_canvas_name_describes_a_chart_only_when_one_is_drawn(page):
    drawn, cleared, without = page("""
      const p = await loaded();
      await p.backtested(BT());
      const drawn = p.el("chart").getAttribute("aria-label");
      p.run("backtest()"); await p.settle();
      await p.backtested({ detail: "no" }, 422);
      const cleared = p.el("chart").getAttribute("aria-label");
      const q = await loaded({ chartLib: false });           // Chart.js not loaded (CDN unreachable)
      const view = await q.backtested(BT());
      return [drawn, cleared, { label: q.el("chart").getAttribute("aria-label"), tiles: view.metrics.html.split('class="metric"').length - 1 }];
    """)
    default = re.search(r'<canvas id="chart"[^>]*aria-label="([^"]*)"', HTML).group(1)
    assert "SPY" in drawn and "2025-03-03" in drawn
    assert cleared == default and "no chart drawn" in default
    assert without["label"] == default and without["tiles"] == 9, "without Chart.js the rest of the card is there, and the canvas does not describe a chart"


def test_answer_that_is_not_json_is_not_called_unreachable(page):
    bad, costs = page("""
      const p = await loaded();
      await p.respond("/api/backtest", 200, null, { json: false });
      const bad = p.bt();
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 200, BT());
      await p.respond("/api/backtest/costs", 200, null, { json: false });
      return [bad, p.bt()];
    """)
    assert bad["bt-params"]["text"] == "Error: invalid response." and not bad["bt-run"]["busy"]
    assert costs["costs"]["text"] == "Error: invalid response."
    for view in (bad, costs):
        assert "unreachable" not in view["bt-params"]["text"] + view["costs"]["text"]


# ------------------------------- Fixes after QA and the form review
def test_daily_backtest_does_not_talk_about_utc(page):
    u, c, offset, oc = page("""
      const p = await loaded();
      const daily = await p.backtested(BT());
      const dc = p.chart();
      p.run("backtest()"); await p.settle();
      // Data with a non-zero offset: they are not UTC, and the offset stays visible.
      const body = BT({ start: "2026-11-27T09:30:00-05:00", end: "2026-11-27T16:00:00-05:00", data_start: "2026-11-26T09:30:00-05:00" },
        { interval: "5m", period: "5d", equity_curve: [{ date: "2026-11-27T09:30:00-05:00", equity: 1, benchmark: 1, in_market: 0 }],
          trades: [], round_trips: [TRIP({ entry_time: "2026-11-27T09:35:00-05:00", exit_time: "2026-11-27T10:00:00-05:00" })] });
      return [daily, dc, await p.backtested(body), p.chart()];
    """)
    for part in BT_PARTS:
        assert "UTC" not in u[part]["text"], part
    assert c["title"] == "2025-03-03" and not (c["xTitle"] or {}).get("display") and "UTC" not in c["aria"]
    assert "UTC" not in offset["bt-period-note"]["text"] and "2026-11-27 09:30 -05:00" in offset["bt-period-note"]["text"]
    assert "(UTC)" not in offset["trades"]["html"] and "2026-11-27 09:35 -05:00" in offset["trades"]["html"]
    assert oc["title"] == "2026-11-27 09:30 -05:00" and not (oc["xTitle"] or {}).get("display")


def test_bot_note_says_how_the_bot_sizes_positions(page):
    # The bot's share invested goes into the form and the request; with a fixed quantity
    # (TRADE_QUANTITY) the line says so; a bot without stops (STOP_LOSS_PCT… off) empties them in the form.
    half, full, odd, fixed, none, old = page("""
      const out = [];
      const base = { short_window: 12, long_window: 26, fee_bps: 5, slippage_bps: 0, initial_capital: 10000, interval: "5m", period: "5d" };
      for (const extra of [{ position_size_pct: 50 }, { position_size_pct: 100, trade_quantity: 0 }, { position_size_pct: "x" },
                           { position_size_pct: 30, trade_quantity: 2.5 }, { position_size_pct: 0, trade_quantity: 0 },
                           { position_size_pct: 150 }]) {
        const p = await loaded({}, STATUS({ symbol: "BTC-USD", params: { ...base, ...extra } }));
        await p.backtested(BT());
        p.el("bt-size").value = "75"; p.el("bt-stop").value = "2"; p.el("bt-target").value = ""; p.el("bt-trailing").value = "3,5";
        p.el("bt-bot").click(); await p.settle();
        out.push({ ...p.bt(), query: p.query("/api/backtest?"), form: p.form(), sent: p.open("/api/backtest?").length });
      }
      return out;
    """)
    assert half["bt-bot-note"]["text"] == ("Bot configuration loaded: BTC-USD, 5m candles, period 5d, share invested 50%. "
                                           "Stops cleared: stops off in the bot.")
    assert half["query"]["position_size_pct"] == "50" and half["form"]["position_size_pct"] == "50"
    for view in (half, full, odd, fixed, none, old):
        assert view["sent"] == 1
        assert not {"stop_loss_pct", "take_profit_pct", "trailing_pct"} & set(view["query"]), view["query"]
        assert [view["form"][k] for k in ("stop_loss_pct", "take_profit_pct", "trailing_pct")] == ["", "", ""]
    assert full["bt-bot-note"]["text"] == "Bot configuration loaded: BTC-USD, 5m candles, period 5d. Stops cleared: stops off in the bot."
    assert full["query"]["position_size_pct"] == "100"
    # Unreadable share: the rest is loaded, the form's share stays as it was (75) and the line says so.
    assert odd["query"]["position_size_pct"] == "75"
    assert odd["bt-bot-note"]["text"].startswith("Bot configuration partly loaded: only symbol, candles, period, short SMA, "
                                                 "long SMA, capital, commission and slippage (the bot state says nothing else).")
    # Fixed quantity: the backtest switches to the event engine with the bot's quantity; the share stays in the form.
    assert fixed["query"]["position_size_pct"] == "30"
    assert fixed["query"]["engine"] == "events" and fixed["query"]["trade_quantity"] == "2.5"
    assert (fixed["form"]["engine"], fixed["form"]["trade_quantity"]) == ("events", "2.5")
    assert fixed["bt-bot-note"]["text"] == ("Bot configuration loaded: BTC-USD, 5m candles, period 5d. The bot buys a fixed quantity (2.5): the backtest uses the events engine, with the PaperBroker's real orders. Stops cleared: stops off in the bot.")
    # Without a fixed quantity the engine goes back to vectorized and the quantity to 0: the request is the usual one.
    for view in (half, full, odd, none, old):
        assert "engine" not in view["query"] and "trade_quantity" not in view["query"], view["query"]
        assert (view["form"]["engine"], view["form"]["trade_quantity"]) == ("vectorized", "0")
    # The bot does not invest (share 0): the backtest cannot use 0, the form's share stays.
    assert none["query"]["position_size_pct"] == "75"
    assert none["bt-bot-note"]["text"] == ("Bot configuration loaded: BTC-USD, 5m candles, period 5d. "
        "The bot does not invest (share 0%): the backtest uses the form's share, 75%. Stops cleared: stops off in the bot.")
    # A status written before /api/status limited the share (150): the bot was investing 100%.
    assert old["query"]["position_size_pct"] == "100"


def test_bot_note_without_stops_to_clear_does_not_talk_about_them(page):
    u = page("""
      const p = await loaded({}, STATUS({ symbol: "SPY", params: { short_window: 20, long_window: 50, fee_bps: 5, slippage_bps: 0,
        initial_capital: 10000, position_size_pct: 100, trade_quantity: 0, interval: "1d", period: "2y" } }));
      await p.backtested(BT());
      p.el("bt-bot").click(); await p.settle();
      return p.bt();
    """)
    assert u["bt-bot-note"]["text"] == "Bot configuration loaded: SPY, 1d candles, period 2y."


def test_bot_config_with_the_rating_filter_loads_it_into_the_form(page):
    u = page("""
      const p = await loaded({}, STATUS({ symbol: "SPY", rating_filter: { mode: "not_sell", last: null, error: null },
        params: { short_window: 20, long_window: 50, fee_bps: 5, slippage_bps: 0, initial_capital: 10000, position_size_pct: 100,
                  trade_quantity: 0, interval: "1d", period: "2y" } }));
      await p.backtested(BT());
      p.el("bt-bot").click(); await p.settle();
      const after = { select: p.el("bt-rating").value, note: p.bt()["bt-bot-note"]["text"] };
      p.change("bt-rating", "buy");
      const touched = p.bt()["bt-bot-note"]["text"];
      return { after, touched };
    """)
    assert u["after"]["select"] == "not_sell"
    assert "Bot consensus filter loaded (RATING_FILTER=not_sell)." in u["after"]["note"]
    assert "RATING_FILTER" not in u["touched"], "form touched: the line goes neutral again"


def test_bot_period_the_backtest_does_not_have_loads_the_rest_and_does_not_run(page):
    u = page("""
      const p = await loaded({}, STATUS({ symbol: "QQQ", params: { short_window: 10, long_window: 30, interval: "1d", period: "3y" } }));
      await p.backtested(BT());
      p.change("bt-interval", "1wk");
      p.el("bt-bot").click(); await p.settle();
      return { ...p.bt(), form: p.form(), sent: p.open("/api/backtest?").length };
    """)
    assert u["sent"] == 0 and not u["bt-run"]["busy"], "no «max» backtest starts instead of the bot's"
    assert u["form"]["symbol"] == "QQQ" and u["form"]["short_window"] == "10" and u["form"]["long_window"] == "30"
    assert u["form"]["interval"] == "1wk" and u["form"]["period"] == "2y", "candles and period stay those of the form"
    assert "3y" in u["bt-bot-note"]["text"] and "choose candles and period" in u["bt-bot-note"]["text"]


def test_bot_note_goes_back_to_neutral_when_the_form_is_edited(page):
    loaded_note, after_input, after_change, neutral = page("""
      const bot = { symbol: "BTC-USD", params: { short_window: 12, long_window: 26, fee_bps: 5, slippage_bps: 0, initial_capital: 10000,
        position_size_pct: 100, interval: "5m", period: "5d" } };
      const p = await loaded({}, STATUS(bot));
      await p.backtested(BT());
      const neutral = p.bt()["bt-bot-note"].text;
      p.el("bt-bot").click(); await p.settle(); await p.backtested(BT());
      const first = p.bt()["bt-bot-note"].text;
      await p.tick(); await p.respond("/api/status", 200, STATUS(bot)); await p.respond("/api/logs", 200, LOGS());
      const kept = p.bt()["bt-bot-note"].text;                 // the periodic round does not erase it
      p.input("bt-symbol", "SPY");
      const afterInput = p.bt()["bt-bot-note"].text;
      p.el("bt-bot").click(); await p.settle(); await p.backtested(BT());
      p.change("bt-interval", "1d");
      return [[first, kept], afterInput, p.bt()["bt-bot-note"].text, neutral];
    """)
    assert loaded_note[0].startswith("Bot configuration loaded") and loaded_note[1] == loaded_note[0]
    assert after_input == neutral and after_change == neutral and "loaded" not in neutral


def test_hostile_bot_symbol_never_becomes_markup_in_the_bot_note(page):
    u, markup = page("""
      const evil = "<img onerror=a()>";
      const p = await loaded({}, STATUS({ symbol: evil, params: { short_window: 12, long_window: 26, fee_bps: 5, slippage_bps: 0,
        initial_capital: 10000, position_size_pct: 100, interval: "5m", period: "5d" } }));
      await p.backtested(BT());
      p.el("bt-bot").click(); await p.settle();
      return [{ ...p.bt(), query: p.query("/api/backtest?") }, p.look().markup];
    """)
    note = u["bt-bot-note"]
    assert note["text"] == "Bot configuration loaded: <img onerror=a()>, 5m candles, period 5d." and note["html"] == ""
    assert u["query"]["symbol"] == "<img onerror=a()>", "the symbol goes to the API as it is: it is the API that answers"
    assert "<img" not in markup
    assert "innerHTML" not in function_body("useBotConfig") and "innerHTML" not in function_body("syncBotButton")


def test_period_changed_by_the_page_is_said_in_a_visible_line_that_is_not_live(page):
    start, five, picked, hour, back = page("""
      const p = await loaded();
      const out = [p.bt()];
      p.change("bt-interval", "5m"); out.push(p.bt());        // 2y → 60d
      p.change("bt-period", "5d"); out.push(p.bt());          // the user's choice: the line disappears
      p.el("bt-period").value = "10y"; p.change("bt-interval", "1h"); out.push(p.bt());
      p.change("bt-interval", "1d"); out.push(p.bt());        // nothing to change: the line disappears
      return out;
    """)
    assert start["bt-period-auto"]["hidden"]
    assert not five["bt-period-auto"]["hidden"]
    assert five["bt-period-auto"]["text"] == "Period raised to 60 days: it is the maximum with 5 minutes candles."
    assert picked["bt-period-auto"]["hidden"] and picked["bt-period-auto"]["text"] == ""
    assert hour["bt-period-auto"]["text"] == "Period raised to 2 years: it is the maximum with 1 hour candles."
    assert back["bt-period-auto"]["hidden"]
    tag = re.search(r'<div[^>]*id="bt-period-auto"[^>]*>', HTML).group(0)
    assert "aria-live" not in tag and "role=" not in tag and "hidden" in tag
    # A single live region for the backtest: the short line. The other is the history summary, which changes
    # only after a user action (removing or clearing runs) and receives focus.
    card = re.search(r"<h2>Backtest.*?</section>", HTML, re.S).group(0)
    # The final outcomes of the studies (cancellation, errors) are announced too, from a region that stays on the page.
    assert re.findall(r'id="([\w-]+)"[^>]*(?:role="status"|aria-live)', card) == ["bt-params", "history-status", "studies-live"]
    assert "history-status" not in function_body("drawHistory") and "history-status" not in function_body("rememberBacktest")
    assert 'role="status"' not in re.search(r'<div[^>]*id="bt-pending"[^>]*>', HTML).group(0)


def test_status_shows_why_the_last_order_was_skipped(page):
    skipped, none, old, evil, odd = page("""
      const out = [];
      const why = "BUY skipped: zero quantity for BTC-USD";
      for (const sig of [{ action: "BUY", close: 101.5, skipped: why }, { action: "HOLD", close: 101.5, skipped: null },
                         { action: "HOLD", close: 101.5 }, { action: "BUY", close: 1, skipped: '<img src=x onerror="alert(1)">' },
                         { action: "BUY", close: 1, skipped: { a: 1 } }]) {
        const p = await loaded({}, STATUS({ last_signal: sig }));
        out.push({ ...p.look(), html: p.el("status").innerHTML });
      }
      return out;
    """)
    assert "Last order skipped" in skipped["status"] and "BUY skipped: zero quantity for BTC-USD" in skipped["status"]
    assert "<span>Last order skipped</span><span>BUY skipped: zero quantity for BTC-USD</span>" in skipped["html"]
    for view in (none, old, odd):
        assert "skipped" not in view["status"], "without a reason (or with a stale status) the line is absent"
        assert view["state"]["status"] == "ok"
    assert "<img" not in evil["html"] and "&lt;img" in evil["html"]


def test_no_timer_is_left_alive_after_an_answer(page):
    before, after, failed, costs_only = page("""
      const p = await loaded();
      const before = p.timers();
      await p.backtested(BT());
      const after = p.timers();
      p.run("backtest()"); await p.settle();
      await p.backtested({ detail: "no" }, 422);
      const failed = p.timers();
      p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest", 200, BT());
      return [before, after, failed, p.timers()];
    """)
    assert before.count(120000) == 2, "request and wait each have their own maximum time"
    assert after == [] and failed == [], "once the answer has arrived no timer is left"
    assert costs_only.count(120000) == 2, "only the costs' ones remain, in progress"


# ------------------------------------------------ Validation in the browser, in English
VALID = {"symbol": "SPY", "short_window": "20", "long_window": "50", "initial_capital": "10000", "fee_bps": "5", "slippage_bps": "0",
         "position_size_pct": "100"}
NO_STOPS = {"stop_loss_pct": "", "take_profit_pct": "", "trailing_pct": ""}


def check_form(**changes):
    return run_js("checkValues(%s)" % json.dumps({**VALID, **changes}))


@needs_node
def test_form_values_are_checked_before_sending():
    ok = check_form()
    assert ok["errors"] == [] and ok["values"] == {**VALID, **NO_STOPS, "trade_quantity": ""}
    one = lambda **c: [(e["field"], e["text"]) for e in check_form(**c)["errors"]]
    assert one(symbol="  ") == [("symbol", "Symbol: enter a symbol, for example SPY or BTC-USD.")]
    assert one(symbol="X" * 21) == [("symbol", "Symbol: at most 20 characters.")]
    assert check_form(symbol=" spy ")["values"]["symbol"] == "spy"
    for bad in ("", "abc", "20.5", "0", "401", "-3", "1e2"):
        assert one(short_window=bad) == [("short_window", "Short SMA: enter a whole number between 1 and 400.")], bad
    for bad in ("", "1", "501", "50,0"):
        assert one(long_window=bad, short_window="1") == [("long_window", "Long SMA: enter a whole number between 2 and 500.")], bad
    assert one(short_window="60") == [("short_window", "Short SMA must be smaller than long SMA (now 60 and 50).")]
    assert one(short_window="50") == [("short_window", "Short SMA must be smaller than long SMA (now 50 and 50).")]
    for bad in ("", "abc", "0", "0,5", "1000000000001", "-1", "1e3", "1.000,50", "1,2,3", "12 000"):
        assert one(initial_capital=bad) == [("initial_capital", "Initial capital: enter a number between 1 and 1000000000000.")], bad
    for bad in ("", "x", "500,01", "-1", "501"):
        assert one(fee_bps=bad) == [("fee_bps", "Commission (bps): enter a number between 0 and 500.")], bad
        assert one(slippage_bps=bad) == [("slippage_bps", "Slippage (bps): enter a number between 0 and 500.")], bad
    # Several errors together, in the order of the fields.
    assert [f for f, _ in one(symbol="", short_window="x", fee_bps="x")] == ["symbol", "short_window", "fee_bps"]
    # What is not text (missing field) is an error, not an exception.
    assert len(run_js("checkValues({})")["errors"]) == 7 and len(run_js("checkValues(null)")["errors"]) == 7, \
        "empty stops are off, not an error; the share invested is required instead"


@needs_node
def test_position_size_and_stops_are_checked_with_the_api_limits():
    # Same limits as BacktestRequest: share 0 < v ≤ 100; stop and trailing 0 < v < 100; target 0 < v ≤ 1000; empty stops = off.
    one = lambda **c: [(e["field"], e["text"]) for e in check_form(**c)["errors"]]
    got = check_form(position_size_pct="50,5", stop_loss_pct=" 2,5 ", take_profit_pct="1000", trailing_pct="99.9")
    assert got["errors"] == [] and got["values"] == {**VALID, "position_size_pct": "50.5", "stop_loss_pct": "2.5",
                                                     "take_profit_pct": "1000", "trailing_pct": "99.9", "trade_quantity": ""}
    assert check_form(position_size_pct="100", stop_loss_pct="   ")["values"]["stop_loss_pct"] == ""
    for bad in ("", "0", "0,0", "100,01", "101", "-5", "x", "1e2"):
        assert one(position_size_pct=bad) == [("position_size_pct",
            "Share invested (%): enter a number greater than 0 and at most 100.")], bad
    for field, label, what in (("stop_loss_pct", "Stop loss (%)", "the stop loss"), ("trailing_pct", "Trailing stop (%)", "the trailing stop")):
        for bad in ("0", "100", "150", "-1", "abc", "5%"):
            assert one(**{field: bad}) == [(field, f"{label}: enter a number greater than 0 and less than 100, "
                                                   f"or leave the field empty to turn {what} off.")], (field, bad)
    for bad in ("0", "1000,5", "1001", "-2"):
        assert one(take_profit_pct=bad) == [("take_profit_pct", "Take profit (%): enter a number greater than 0 and at most 1000, "
                                                                "or leave the field empty to turn the take profit off.")], bad
    # Field order: those of «Advanced options» after the others, in the order they appear.
    assert [f for f, _ in one(symbol="", trailing_pct="0", position_size_pct="0", stop_loss_pct="x")] == \
        ["symbol", "position_size_pct", "stop_loss_pct", "trailing_pct"]


@needs_node
def test_decimal_comma_is_accepted_and_a_thousands_separator_is_refused():
    got = check_form(fee_bps="5,5", slippage_bps=" 2.25 ", initial_capital="10000,50")
    assert got["errors"] == []
    assert (got["values"]["fee_bps"], got["values"]["slippage_bps"], got["values"]["initial_capital"]) == ("5.5", "2.25", "10000.5")
    assert check_form(initial_capital="1000000000000")["values"]["initial_capital"] == "1000000000000"
    assert check_form(fee_bps="0,0")["values"]["fee_bps"] == "0" and check_form(short_window=" 07 ")["values"]["short_window"] == "7"
    # «10.000» can mean ten thousand or ten: it is not guessed, the user is asked to rewrite it.
    got = check_form(initial_capital="10.000")
    assert [(e["field"], e["text"]) for e in got["errors"]] == [("initial_capital",
        "Initial capital: “10.000” is ambiguous. Write 10000 without a thousands separator, or 10 if you mean a decimal.")]
    # «10,000» is how English speakers (and this page) write ten thousand: never silently read as 10.
    for text, whole, decimal in (("10,000", "10000", "10"), ("1,250", "1250", "1.25"), ("1.234", "1234", "1.2340"),
                                 ("999,999", "999999", "999.9990")):
        got = check_form(initial_capital=text)
        assert [(e["field"], e["text"]) for e in got["errors"]] == [("initial_capital",
            f"Initial capital: “{text}” is ambiguous. Write {whole} without a thousands separator, or {decimal} if you mean a decimal.")]
        assert check_form(initial_capital=whole)["errors"] == [] and check_form(initial_capital=decimal)["errors"] == [], \
            "both suggestions must be accepted"
    assert check_form(take_profit_pct="1,000")["errors"][0]["field"] == "take_profit_pct"
    assert check_form(position_size_pct="12,125")["values"]["position_size_pct"] == "12.125", "the share stops at 100: only a decimal"
    assert check_form(fee_bps="1.250")["errors"] == [] and check_form(fee_bps="1.250")["values"]["fee_bps"] == "1.25", \
        "1250 bps is outside the range: «1.250» is not ambiguous"
    # Unambiguous: decimals with the comma, fewer or more than three digits after the point, integer part 0 or of four digits.
    for text, value in (("10,00", "10"), ("10.5", "10.5"), ("10.0005", "10.0005"), ("0.125", "0.125"), ("1234.567", "1234.567")):
        got = check_form(initial_capital=text) if float(value) >= 1 else check_form(fee_bps=text)
        assert got["errors"] == [], text
        assert value in (got["values"]["initial_capital"], got["values"]["fee_bps"]), text


def test_decimal_fields_are_text_with_a_decimal_keyboard_and_say_how_to_write_numbers():
    for field in ("bt-capital", "bt-fee", "bt-slippage"):
        tag = re.search(rf'<input id="{field}"[^>]*>', HTML).group(0)
        assert 'type="text"' in tag and 'inputmode="decimal"' in tag and 'aria-describedby="bt-decimal-note"' in tag, tag
    note = re.search(r'<div[^>]*id="bt-decimal-note"[^>]*>(.*?)</div>', HTML, re.S).group(1)
    assert "comma" in note and "10000" in note and "10,000" in note, note


def test_invalid_form_is_not_sent_and_the_error_is_in_english(page):
    comma, bad, fixed, static = page("""
      const p = await loaded();
      await p.backtested(BT());
      const sent = () => p.sentTo("/api/backtest");
      // «5,5» is five and a half: the API gets 5.5 (not 55).
      p.el("bt-fee").value = "5,5"; p.el("bt-capital").value = "2500,50";
      p.el("bt-run").click(); await p.settle();
      const comma = { query: p.query("/api/backtest?"), invalid: p.invalid() };
      await p.respond("/api/backtest", 200, BT());
      const costsQuery = p.query("/api/backtest/costs");
      await p.respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] });
      // Wrong values: no request, error in English with the field names, earlier numbers removed.
      const before = sent();
      p.el("bt-capital").value = "10.000"; p.el("bt-short").value = "60"; p.el("bt-symbol").value = "";
      p.el("bt-run").click(); await p.settle();
      const bad = { ...p.bt(), sent: sent() - before, invalid: p.invalid(), focus: p.look().focus, chart: p.chart().live, advanced: p.el("bt-advanced").open };
      p.el("bt-capital").value = "10000"; p.el("bt-short").value = "20"; p.el("bt-symbol").value = "SPY";
      p.el("bt-run").click(); await p.settle();
      const fixed = { invalid: p.invalid(), sent: sent() - before, busy: p.bt()["bt-run"].busy };
      // Without a server: same sentences, and Python is not even loaded.
      const s = makePage({ staticSite: true }); await s.settle();
      let asked = 0;
      s.ctx.__asked = () => { asked++; };
      s.run("staticGet = async () => { __asked(); return new Promise(() => {}); }");
      s.el("bt-capital").value = "10.000"; s.el("bt-short").value = "60"; s.el("bt-symbol").value = "";
      s.run("backtest()"); await s.settle();
      return [{ ...comma, costsQuery }, bad, fixed, { ...s.bt(), asked }];
    """)
    assert comma["query"]["fee_bps"] == "5.5" and comma["query"]["initial_capital"] == "2500.5" and comma["invalid"] == []
    assert comma["costsQuery"] == comma["query"]
    assert bad["sent"] == 0 and not bad["bt-run"]["busy"] and bad["cardBusy"] == "false"
    assert bad["bt-params"]["text"] == ("Error: Symbol: enter a symbol, for example SPY or BTC-USD. "
        "Short SMA must be smaller than long SMA (now 60 and 50). "
        "Initial capital: “10.000” is ambiguous. Write 10000 without a thousands separator, or 10 if you mean a decimal.")
    assert "error" in bad["bt-params"]["cls"] and bad["bt-params"]["html"] == ""
    assert bad["invalid"] == ["symbol", "short_window", "initial_capital"] and bad["focus"] == "bt-symbol"
    assert bad["advanced"] is True, "the wrong field inside «Advanced options» must be visible"
    assert bad["metrics"]["text"] == "" and bad["chart"] == 0 and bad["trades"]["text"] == "—"
    assert fixed["invalid"] == [] and fixed["sent"] == 1 and fixed["busy"]
    assert static["bt-params"]["text"] == bad["bt-params"]["text"] and static["asked"] == 0 and not static["bt-run"]["busy"]


# --------------------------------------- Without a server: Python loaded only once
# Fake Pyodide: importPyodide() returns promises that the test settles when it wants.
FAKE_PYTHON = """
  const s = makePage({ staticSite: true }); await s.settle();
  const imports = [], made = [];
  const fakePy = (n) => ({ n, loadPackage: async () => {}, FS: { mkdirTree() {}, writeFile() {} }, runPython() {}, toPy: (x) => x,
    pyimport: (name) => name === "json" ? { dumps: (x) => JSON.stringify(x) }
      : { snapshot_name: (sym) => sym + ".csv", backtest: () => BT({}, { symbol: "PY" + n }), costs: () => ({ rows: [], break_even_brackets: [] }) } });
  s.ctx.__import = (url) => new Promise((resolve, reject) => imports.push({ url, reject,
    finish: () => resolve({ loadPyodide: async () => { const py = fakePy(made.length + 1); made.push(py); return py; } }) }));
  s.run("importPyodide = (url) => __import(url)");
  // The site files requested during loading (module manifest, snapshot index).
  const files = async () => { for (let i = 0; i < 6; i++) { await s.settle();
    for (const part of ["py/manifest.json", "data/index.json"]) if (s.open(part).length) await s.respond(part, 200, part.startsWith("py") ? { packages: [], files: [] } : { symbols: {} }); } };
"""


def test_python_that_loads_after_the_timeout_is_adopted_and_not_loaded_twice(page):
    late, retried, adopted, final = page(FAKE_PYTHON + """
      s.run("backtest()"); await s.settle();
      await s.fireTimers();                                    // 300 seconds without Pyodide arriving
      const late = { ...s.bt(), urls: imports.map(i => i.url), loaded: s.run("pyLoaded") };
      s.el("bt-run").click(); await s.settle();                // «retry»: a second attempt, with a different address
      const retried = { ...s.bt(), urls: imports.map(i => i.url) };
      imports[0].finish(); await files();                      // the first load, the hanging one, finally arrives
      const adopted = { ...s.bt(), made: made.length, loaded: s.run("pyLoaded") };
      imports[1].finish(); await files();                      // then the second one arrives too: it is no longer needed
      s.el("bt-run").click(); await files();
      return [late, retried, adopted, { ...s.bt(), made: made.length, urls: imports.length }];
    """)
    assert late["bt-params"]["text"].startswith("Error: Python did not load in the browser within 300 seconds.")
    assert late["loaded"] is False and not late["bt-run"]["busy"]
    assert len(late["urls"]) == 1 and "/pyodide/pyodide.mjs" in late["urls"][0]
    assert len(retried["urls"]) == 2 and retried["urls"][1] != retried["urls"][0] and "pyodide.mjs?" in retried["urls"][1], \
        "the new attempt does not reuse the same hanging import()"
    assert retried["bt-run"]["busy"]
    assert adopted["loaded"] is True and adopted["made"] == 1
    assert adopted["bt-params"]["text"].startswith("Results for PY1"), "the waiting backtest uses the Python that arrived first"
    assert final["made"] == 1, "the second load, arrived later, does not create another Python"
    assert final["bt-params"]["text"].startswith("Results for PY1") and final["urls"] == 2, "and the later backtests reload nothing"


def test_python_load_failure_can_be_retried_and_a_stale_failure_does_not_break_a_good_load(page):
    failed, again = page(FAKE_PYTHON + """
      s.run("backtest()"); await s.settle();
      imports[0].reject(new Error("network")); await s.settle();
      const failed = { ...s.bt(), ready: s.run("pyReady") };
      s.el("bt-run").click(); await s.settle();
      imports[1].finish(); await files();
      return [failed, { ...s.bt(), made: made.length, loaded: s.run("pyLoaded") }];
    """)
    assert failed["bt-params"]["text"].startswith("Computation in the browser failed: ") and "Pyodide cannot be downloaded" in failed["bt-params"]["text"]
    assert failed["ready"] is None and not failed["bt-run"]["busy"]
    assert again["loaded"] is True and again["made"] == 1 and again["bt-params"]["text"].startswith("Results for PY1")


# ------------------------------------------------------ Loading skeletons and first-start steps
# A page whose timers wait for the test: with the first load of status, account and logs already drawn.
SKELETON_PAGE = """
  const p = makePage({ skeleton: "manual" }); await p.settle();
  await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS()); await p.fireTimersOf(300);
  const look = () => ({ metrics: p.el("metrics").innerHTML, text: p.el("metrics").textContent, trades: p.el("trades").innerHTML,
    costs: p.el("costs").textContent, chart: p.el("chart-box").className, price: p.el("price-box").className,
    gaps: ["metrics", "more-stats", "chart-box", "trades"].filter(id => !p.el("sk-gap-" + id).hidden),
    waits: p.timers().filter(ms => ms === 300).length });
"""


def test_skeletons_stay_at_least_300_ms(page):
    before, early, drawn, costs, done = page(SKELETON_PAGE + """
      const before = look();
      await p.respond("/api/backtest", 200, BT());
      const early = look();
      await p.fireTimersOf(300);
      const drawn = look();
      await p.respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] });
      const costs = look();
      await p.fireTimersOf(300);
      return [before, early, drawn, costs, look()];
    """)
    for view in (before, early):
        assert view["metrics"].count("sk-tile") == 4 and 'class="metric"' not in view["metrics"] and "<table" not in view["metrics"]
        assert "skeleton" in view["trades"] and "<table" not in view["trades"]
        assert view["chart"] == view["price"] == "skeleton" and len(view["gaps"]) == 4 and "Computing…" in view["text"]
    assert early["waits"] == 1, "the answer is there: it waits for the rest of the 300 ms"
    assert 'class="metric"' in drawn["metrics"] and "<table" in drawn["trades"] and not drawn["gaps"]
    assert drawn["chart"] == drawn["price"] == "" and drawn["costs"] == "Computing…"
    assert costs["costs"] == "Computing…" and costs["waits"] == 1 and done["costs"] != "Computing…"


def test_a_slow_answer_is_drawn_at_once_and_a_superseded_one_keeps_the_skeleton(page):
    slow, superseded, failed = page(SKELETON_PAGE + """
      p.advance(1); await p.respond("/api/backtest", 200, BT());
      const slow = look();
      p.run("backtest()"); await p.settle(); p.run("backtest()"); await p.settle();
      await p.respond("/api/backtest?", 200, BT({}, { symbol: "OLD" })); await p.fireTimersOf(300);
      const superseded = look();
      await p.respond("/api/backtest?", 422, { detail: "no" }); await p.fireTimersOf(300);
      return [slow, superseded, { ...look(), params: p.el("bt-params").textContent }];
    """)
    assert 'class="metric"' in slow["metrics"] and slow["waits"] == 0
    assert "sk-tile" in superseded["metrics"] and superseded["chart"] == "skeleton"
    assert failed["params"] == "Error: no" and failed["metrics"] == "" and failed["chart"] == failed["price"] == ""
    assert not failed["gaps"] and "skeleton" not in failed["trades"]


def test_skeletons_keep_the_places_of_the_previous_result(page):
    u = page(SKELETON_PAGE + """
      await p.respond("/api/backtest", 200, BT()); await p.fireTimersOf(300);
      const card = p.el("metrics").closest();
      card.offsetTop = 0; card.offsetWidth = 800;
      const ids = ["metrics", "more-stats", "chart-box", "trades"];
      // With the skeleton every block would start 40 px higher, without the spacer.
      ids.forEach((id, i) => Object.defineProperty(p.el(id), "offsetTop", { get: () => !p.el("metrics").innerHTML.includes("sk-tile")
        ? 100 * (i + 1) : 100 * (i + 1) - 40 + (parseFloat(p.el("sk-gap-" + id).style.height) || 0) }));
      p.el("trades").offsetHeight = 333;
      // The cost box: 500 px lower with the result (the monthly returns are above it) than under the 333 px block.
      const block = () => Number((p.el("trades").innerHTML.match(/height:(\\d+)px/) || [])[1] || 0);
      Object.defineProperty(p.el("costs-box"), "offsetTop", { get: () => p.el("metrics").innerHTML.includes("sk-tile") ? 400 + block() : 1233 });
      p.run("backtest()"); await p.settle();
      return { gaps: ids.map(id => p.el("sk-gap-" + id).style.height), trades: p.el("trades").innerHTML };
    """)
    assert u["gaps"] == ["40px"] * 4
    assert u["trades"].count("sk-block") == 1 and "height:833px" in u["trades"], "one block down to the cost box"


def test_sections_and_bot_panel_wait_only_at_their_first_load(page):
    u = page("""
      const p = makePage({ skeleton: "manual" }); await p.settle();
      await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      const early = p.look();
      await p.fireTimersOf(300);
      const drawn = p.look();
      await p.tick(); await p.respond("/api/status", 200, STATUS({ cycles: 4 })); await p.respond("/api/logs", 200, LOGS("second"));
      const after = { ...p.look(), waits: p.timers().filter(ms => ms === 300).length };
      p.el("boteq-box").open = true; p.run("loadBotEquity()"); await p.settle();
      const shape = () => [p.el("boteq").children.map(c => c.className), p.el("boteq").textContent, p.el("boteq").getAttribute("aria-busy")];
      const box = shape();
      await p.respond("/api/bot/equity", 200, { rows: [], source: "memory" });
      const boxEarly = shape();
      return { early, drawn, after, box, boxEarly };
    """)
    assert u["early"]["status"] != u["drawn"]["status"] and u["early"]["logs"] != u["drawn"]["logs"]
    assert "second" in u["after"]["logs"] and u["after"]["waits"] == 0, "a periodic refresh does not wait"
    assert u["box"] == [["skeleton sk-boteq", "sr-only"], "Loading…", "true"] and u["boxEarly"] == u["box"]


def test_a_bot_panel_in_error_keeps_its_text_at_the_next_refresh(page):
    u = page("""
      const p = makePage({ skeleton: "manual" }); await p.settle();
      p.el("boteq-box").open = true; p.run("loadBotEquity()"); await p.settle();
      const view = () => ({ box: p.el("boteq").textContent, months: p.el("boteq-months-body").textContent,
        classes: [...p.el("boteq").children, ...p.el("boteq-months-body").children].map(c => c.className),
        busy: [p.el("boteq").getAttribute("aria-busy"), p.el("boteq-months-body").getAttribute("aria-busy")],
        waits: p.timers().filter(ms => ms === 300).length });
      await p.respond("/api/bot/equity", 500, {}); await p.fireTimersOf(300);
      await p.respond("/api/bot/equity/monthly", 500, {}); await p.fireTimersOf(300);
      const first = view();
      p.run("loadBotEquity()"); await p.settle();
      const pending = view();
      await p.respond("/api/bot/equity?", 500, {});
      const pendingMonths = view();
      await p.respond("/api/bot/equity/monthly", 500, {});
      return { first, pending, pendingMonths, again: view() };
    """)
    assert u["first"]["box"] == "Equity curve not available (error 500)." and u["first"]["classes"] == []
    for later in ("pending", "pendingMonths", "again"):
        assert u[later] == u["first"], later


def test_first_start_shows_the_three_steps_in_order(page):
    fake = FAKE_PYTHON.replace("staticSite: true", 'staticSite: true, skeleton: "manual"')
    u = page(fake + """
      const step = () => (s.el("metrics").innerHTML.match(/class="sk-status">([^<]*)</) || [])[1] || "";   // the visible one
      const out = [];
      s.run("backtest()"); await s.settle(); out.push(step());
      imports[0].reject(new Error("network")); await s.settle(); await s.fireTimersOf(300);
      s.el("bt-run").click(); await s.settle(); out.push(step());
      imports[1].finish(); await s.settle(); out.push(step());
      await files(); out.push(step());
      await s.fireTimersOf(50); await s.fireTimersOf(300);
      s.el("bt-run").click(); await s.settle(); out.push(step());
      return out;
    """)
    assert u == ["1 of 3 Downloading Python", "1 of 3 Downloading Python", "2 of 3 Loading the packages", "3 of 3 Computing",
                 "Computing…"]


def test_only_the_python_steps_are_announced_and_the_metrics_are_busy_while_loading(page):
    assert re.search(r'<div id="py-step" class="sr-only" role="status" aria-live="polite"></div>\n', HTML.split('<main>')[0])
    plain = page(SKELETON_PAGE + """
      const early = [p.el("py-step").textContent, p.el("metrics").getAttribute("aria-busy"), p.el("metrics").innerHTML];
      await p.respond("/api/backtest", 200, BT()); await p.fireTimersOf(300);
      return [early, [p.el("py-step").textContent, p.el("metrics").getAttribute("aria-busy")]];
    """)
    assert plain[0][:2] == ["", "true"], "an ordinary backtest is announced once, by #bt-params"
    assert '<div aria-hidden="true" class="sk-status">Computing…</div>' in plain[0][2]
    assert plain[1] == ["", "false"]
    fake = FAKE_PYTHON.replace("staticSite: true", 'staticSite: true, skeleton: "manual"')
    steps = page(fake + """
      const said = () => s.el("py-step").textContent;
      const out = [];
      s.run("backtest()"); await s.settle(); out.push(said());
      imports[0].finish(); await s.settle(); out.push(said());
      await files(); out.push(said());
      await s.fireTimersOf(50); await s.fireTimersOf(300); out.push(said());
      return out;
    """)
    assert steps == ["1 of 3 Downloading Python", "2 of 3 Loading the packages", "3 of 3 Computing", ""]


def test_a_hanging_attempt_does_not_change_the_step_of_the_newer_one(page):
    fake = FAKE_PYTHON.replace("staticSite: true", 'staticSite: true, skeleton: "manual"')
    u = page(fake + """
      const step = () => s.el("py-step").textContent;
      s.run("backtest()"); await s.settle();
      await s.fireTimers();                                    // the first attempt hangs: the backtest gives up
      await s.fireTimersOf(300);
      s.el("bt-run").click(); await s.settle();                // and a second one starts
      imports[0].finish(); await s.settle();                   // the old one moves on: it is not the step to show
      const old = step();
      await files();                                           // it arrives first: now the computation is running
      return [old, step()];
    """)
    assert u == ["1 of 3 Downloading Python", "3 of 3 Computing"]


def test_python_computes_only_after_the_page_has_painted_step_3(page):
    fake = FAKE_PYTHON.replace("staticSite: true", 'staticSite: true, skeleton: "manual"')
    u = page(fake + """
      s.run("backtest()"); await s.settle(); imports[0].finish(); await files();
      await s.fireTimersOf(300);
      const before = [s.timers().filter(ms => ms === 50).length, s.el("bt-params").textContent, made.length];
      await s.fireTimersOf(50); await s.fireTimersOf(300);
      return [before, s.el("bt-params").textContent];
    """)
    assert u[0] == [1, "", 1], "Python is loaded, the computation waits for the paint pause"
    assert u[1].startswith("Results for PY1")


def test_bot_months_skeleton_stays_at_least_300_ms_and_is_there_from_the_opening(page):
    u = page("""
      const p = makePage({ skeleton: "manual" }); await p.settle();
      p.el("boteq-months").hidden = true;
      p.el("boteq-box").open = true; p.run("loadBotEquity()"); await p.settle();
      const look = () => [p.el("boteq-months").hidden, p.el("boteq-months-body").children.map(c => c.className)];
      const opened = look();
      await p.respond("/api/bot/equity", 200, { rows: [], source: "memory" }); await p.fireTimersOf(300);
      await p.respond("/api/bot/equity/monthly", 200, { months: [], summary: {} });
      const early = [...look(), p.timers().filter(ms => ms === 300).length];
      await p.fireTimersOf(300);
      return [opened, early, look()];
    """)
    assert u[0] == [False, ["skeleton sk-months", "sr-only"]], "both skeletons together: nothing moves later"
    assert u[1] == [False, ["skeleton sk-months", "sr-only"], 1]
    assert u[2][1] != u[1][1]


def test_costs_are_not_left_busy_when_a_newer_backtest_takes_over(page):
    u = page(SKELETON_PAGE + """
      await p.respond("/api/backtest", 200, BT()); await p.fireTimersOf(300);
      const busy = () => p.el("costs").getAttribute("aria-busy");
      const flying = busy();
      p.el("bt-short").value = "0"; p.run("backtest()"); await p.settle();      // wrong form: no new request
      const invalid = busy();
      await p.respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] }); await p.fireTimersOf(300);
      return [flying, invalid, busy(), p.el("costs").textContent];
    """)
    assert u == ["true", "false", "false", "—"]


def test_spacers_are_sized_in_two_passes_and_only_at_the_same_width(page):
    u = page(SKELETON_PAGE + """
      await p.respond("/api/backtest", 200, BT()); await p.fireTimersOf(300);
      await p.respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] }); await p.fireTimersOf(300);
      const card = p.el("metrics").closest();
      card.offsetTop = 0; card.offsetWidth = 800;
      const ids = ["metrics", "more-stats", "chart-box", "trades"];
      // A spacer with a height also stops the margins from collapsing: the block then moves 10 px more than the height.
      ids.forEach((id, i) => Object.defineProperty(p.el(id), "offsetTop", { get: () => {
        if (!p.el("metrics").innerHTML.includes("sk-tile")) return 100 * (i + 1);
        const h = parseFloat(p.el("sk-gap-" + id).style.height) || 0;
        return 100 * (i + 1) - 40 + h + (h > 0 ? 10 : 0); } }));
      const gaps = () => ids.map(id => p.el("sk-gap-" + id).style.height);
      p.run("backtest()"); await p.settle();
      const same = gaps();
      await p.respond("/api/backtest?", 200, BT()); await p.fireTimersOf(300);
      // The window was resized before the next run: the sizes of the old result do not apply.
      let width = 800; Object.defineProperty(card, "offsetWidth", { get: () => width });
      p.run("lastMetricsBody = {}"); const measure = p.run("skeletonMeasure");
      p.run("backtest()"); await p.settle(); width = 500;
      p.run("skeletonOn('x')");
      return [same, gaps()];
    """)
    assert u[0] == ["30px"] * 4
    assert u[1] == [""] * 4, "another width: the CSS defaults"


def test_the_bot_panel_and_status_keep_their_room():
    # Heights of a bot that has run a cycle on market data (production), measured at 1280 and 390 px.
    for rule in (".sk-status-rows { height:350px; }", "#boteq, .sk-boteq { min-height:299px; }", "#boteq-months { min-height:428px; }",
                 ".sk-status-rows { height:367px; }", "#boteq, .sk-boteq { min-height:373px; }", "#boteq-months { min-height:613px; }",
                 "#boteq-note { min-height:64px; }", "#boteq-months-note { min-height:54px; }",
                 "#boteq-months-note { min-height:182px; }", ".sk-months { height:349px; }", ".sk-months { height:406px; }"):
        assert rule in HTML, rule


def test_spacers_look_like_skeletons_and_say_nothing():
    spacers = re.findall(r'<div id="sk-gap-([\w-]+)" class="sk-gap" aria-hidden="true" hidden></div>', HTML)
    assert spacers == ["metrics", "more-stats", "chart-box", "trades"], "empty, hidden from screen readers"
    assert re.search(r"\.sk-gap::before \{[^}]*background:#0b0f14", HTML) and ".skeleton::after, .sk-gap::after" in HTML
    assert "sk-gap-costs-box" not in HTML, "the trades block reserves that height"


def test_default_spacers_are_those_of_market_data():
    # Measured without the «simulated data» warning (43 px at 1280, 79 at 390), which production does not show.
    assert "#sk-gap-metrics { height:62px; }" in HTML and "#sk-gap-metrics { height:172px; }" in HTML


def test_the_state_badge_keeps_its_room_before_the_state_arrives():
    # Otherwise the title wraps when "—" becomes "STOPPED" (some fonts, 390 px) and the whole page moves down.
    assert re.search(r"#badge \{ display:inline-block; min-width:7em;", HTML)


def test_skeleton_styles_and_first_markup():
    assert re.search(r"@media \(prefers-reduced-motion: reduce\) \{ \.skeleton::after, \.sk-gap::after \{ animation:none;", HTML)
    for box in ("status", "account", "logs"):
        first = re.search(rf'id="{box}"[^>]*>(.*?)</(?:div|pre)>\n', HTML, re.S).group(1)
        assert "skeleton" in first and "Loading…" in first and "<table" not in first, box


# ------------------------------- Share invested and stops in the dashboard
# True response of /api/backtest (SPY 1d, mock data) with share 50 and stop loss 1%, shortened: the first trade
# enters and exits on the same bar (BUY and SELL with the same date), the second exits by trailing stop.
STOPS = """BT({ exit_reasons: { signal: 1, stop_loss: 1, take_profit: 0, trailing_stop: 1 }, round_trips: 3, open_trades: 0, num_trades: 6,
    params: { short_window: 20, long_window: 50, initial_capital: 10000.0, fee_bps: 5.0, risk_free_rate: 0.0, execution: "next_open",
              slippage_bps: 0.0, position_size_pct: 50.0, stop_loss_pct: 1.0, take_profit_pct: null, trailing_pct: 2.5 } },
  { equity_curve: [{ date: "2025-05-22", equity: 10000.0, benchmark: 10000.0, in_market: 0 },
                   { date: "2025-05-23", equity: 9945.05, benchmark: 9840.0, in_market: 0 },
                   { date: "2025-05-26", equity: 9945.05, benchmark: 9815.0, in_market: 0 },
                   { date: "2025-05-27", equity: 9930.0, benchmark: 9800.0, in_market: 1 },
                   { date: "2025-05-28", equity: 9920.0, benchmark: 9790.0, in_market: 0 },
                   { date: "2025-05-29", equity: 9920.0, benchmark: 9850.0, in_market: 0 },
                   { date: "2025-05-30", equity: 9940.0, benchmark: 9870.0, in_market: 1 },
                   { date: "2025-06-02", equity: 9950.0, benchmark: 9880.0, in_market: 0 }],
    trades: [{ date: "2025-05-23", side: "BUY", price: 86.6046 }, { date: "2025-05-23", side: "SELL", price: 85.7385 },
             { date: "2025-05-27", side: "BUY", price: 86.0 }, { date: "2025-05-28", side: "SELL", price: 85.5 },
             { date: "2025-05-30", side: "BUY", price: 86.2 }, { date: "2025-06-02", side: "SELL", price: 86.4 }],
    round_trips: [TRIP({ entry_time: "2025-05-23", exit_time: "2025-05-23", bars: 1, exit_reason: "stop_loss" }),
                  TRIP({ entry_time: "2025-05-27", exit_time: "2025-05-28", bars: 2, exit_reason: "trailing_stop" }),
                  TRIP({ entry_time: "2025-05-30", exit_time: "2025-06-02", bars: 2, exit_reason: "signal" })] })"""


def test_channel_field_is_checked_with_the_api_limits():
    # Trailing on the channel: integer from 2 to 200, empty = off (and no key among the values).
    assert "trailing_channel_bars" not in check_form()["values"]
    assert check_form(trailing_channel_bars=" 20 ")["values"]["trailing_channel_bars"] == "20"
    for ok in ("2", "200"):
        assert check_form(trailing_channel_bars=ok)["errors"] == [], ok
    for bad in ("0", "1", "201", "2,5", "-3", "x", "20%"):
        assert [(e["field"], e["text"]) for e in check_form(trailing_channel_bars=bad)["errors"]] == [("trailing_channel_bars",
            "Channel trailing (bars): enter a whole number between 2 and 200, or leave the field empty to turn the channel trailing off.")], bad


def test_channel_field_is_sent_with_the_backtest_and_counts_for_the_lens(page):
    sent, empty = page("""
      const p = await loaded();
      await p.backtested(BT());
      p.el("bt-channel").value = "20";
      p.el("bt-run").click(); await p.settle();
      const sent = p.query("/api/backtest?");
      await p.respond("/api/backtest", 200, BT());
      p.el("bt-channel").value = "";
      p.el("bt-run").click(); await p.settle();
      return [sent, p.query("/api/backtest?")];
    """)
    assert sent == {**FIRST_QUERY, "trailing_channel_bars": "20"}
    off, on = run_js("""[lensWhy("1d", { take_profit_pct: "5", trailing_channel_bars: "" }),
                         lensWhy("1d", { take_profit_pct: "5", trailing_channel_bars: "20" })]""")
    assert off.startswith("Lens off") and on == "", "the channel counts as a stop for the lens"
    assert empty == FIRST_QUERY


def test_position_size_and_stops_go_to_backtest_costs_and_the_static_site(page):
    sent, costs, empty, static, again = page("""
      const p = await loaded();
      await p.backtested(BT());
      p.el("bt-size").value = "50"; p.el("bt-stop").value = "2,5"; p.el("bt-target").value = "10"; p.el("bt-trailing").value = "";
      p.el("bt-run").click(); await p.settle();
      const sent = p.query("/api/backtest?");
      await p.respond("/api/backtest", 200, BT());
      const costs = p.query("/api/backtest/costs");
      await p.respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] });
      // Emptied: the stops no longer start (off); the share stays.
      p.el("bt-stop").value = " "; p.el("bt-target").value = "";
      p.el("bt-run").click(); await p.settle();
      const empty = p.query("/api/backtest?");
      await p.backtested(BT());
      const s = makePage({ staticSite: true }); await s.settle();
      let got = null;
      s.ctx.__seen = (q) => { got = Object.fromEntries(q.entries()); };
      s.run("staticGet = async (path, q) => { __seen(q); return new Promise(() => {}); }");
      s.el("bt-size").value = "25"; s.el("bt-trailing").value = "3";
      s.run("backtest()"); await s.settle();
      // A wrong value in a stop: no request, «Advanced options» opens, focus goes to the field.
      p.el("bt-advanced").open = false; p.el("bt-trailing").value = "100";
      const before = p.sentTo("/api/backtest");
      p.el("bt-run").click(); await p.settle();
      return [sent, costs, empty, got, { ...p.bt(), sent: p.sentTo("/api/backtest") - before, invalid: p.invalid(),
                                         focus: p.look().focus, advanced: p.el("bt-advanced").open }];
    """)
    assert sent == {**FIRST_QUERY, "position_size_pct": "50", "stop_loss_pct": "2.5", "take_profit_pct": "10"}
    assert costs == sent, "the costs are computed with the same share and the same stops"
    assert empty == {**FIRST_QUERY, "position_size_pct": "50"}
    assert static == {**FIRST_QUERY, "position_size_pct": "25", "trailing_pct": "3"}
    assert again["sent"] == 0 and again["invalid"] == ["trailing_pct"] and again["focus"] == "bt-trailing" and again["advanced"] is True
    assert again["bt-params"]["text"] == ("Error: Trailing stop (%): enter a number greater than 0 and less than 100, or leave the field empty to turn the trailing stop off.")


def test_stops_and_position_size_are_said_next_to_the_results(page):
    stops, plain, odd = page("""
      const p = await loaded();
      const stops = await p.backtested(%s);
      p.run("backtest()"); await p.settle();
      const plain = await p.backtested(BT());
      p.run("backtest()"); await p.settle();
      return [stops, plain, await p.backtested(BT({ params: { ...BT().metrics.params, position_size_pct: 99.999, stop_loss_pct: "2" } }))];
    """ % STOPS)
    assert stops["bt-params"]["text"] == ("Results for SPY · 1d candles · period 2y · SMA 20/50 · capital 10,000 · "
                                          "commission 5 bps · slippage 0 bps · share invested 50%.")
    assert not stops["bt-stops"]["hidden"]
    assert stops["bt-stops"]["text"] == ("Active stops: stop loss 1% · trailing stop 2.5%. In the bot they apply only if set (STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT), from the candle after the purchase.")
    # Share 100 and stops off: the line stays the usual one and the stops note is absent.
    assert plain["bt-params"]["text"].endswith("slippage 0 bps.") and plain["bt-stops"]["hidden"]
    assert "The stops" not in plain["bt-stops"]["text"]
    # A value that is not a number is not an active stop; 99,999 is written as it is (not «100%»).
    assert odd["bt-stops"]["hidden"] and odd["bt-params"]["text"].endswith("share invested 99.999%.")


def test_trade_table_and_more_stats_say_why_each_trade_closed(page):
    u, plain = page("""
      const p = await loaded();
      const u = await p.backtested(%s);
      p.run("backtest()"); await p.settle();
      return [u, await p.backtested(BT())];
    """ % STOPS)
    rows = trade_rows(u)
    assert [cells(r)[0:2] + cells(r)[7:] for r in rows] == [["2025-05-30", "2025-06-02", "signal"],
                                                          ["2025-05-27", "2025-05-28", "trailing stop"],
                                                          ["2025-05-23", "2025-05-23", "stop loss"]]
    box = stat(u, "exit_reasons")
    assert "Exits by reason" in box and text_of(box).split() == text_of(
        '<small>Exits by reason (closed trades)</small><b>signal 1 · stop loss 1 · trailing stop 1</b>').split(), box
    # Without stops the API gives no exit_reasons: the box is absent (all exits are by signal, the table says so).
    assert 'data-field="exit_reasons"' not in plain["more-stats-body"]["html"]
    assert all(cells(r)[7] in ("signal", "—") for r in trade_rows(plain))


def test_buy_and_sell_on_the_same_bar_both_show_on_the_chart(page):
    c = page("""
      const p = await loaded();
      await p.backtested(%s);
      return p.chart();
    """ % STOPS)
    # Bar 1: BUY and SELL (exit on the entry bar with next_open): a combined marker, not the SELL in place of the BUY.
    assert c["radius"] == [0, 6, 0, 5, 5, 0, 5, 5]
    assert c["style"] == ["circle", "rectRot", "circle", "triangle", "triangle", "circle", "triangle", "triangle"]
    assert c["rotation"] == [0, 0, 0, 0, 180, 0, 0, 180]
    assert c["fill"][1] == "#22c55e" and c["border"][1] == "#ef4444" and c["fill"][4] == "#ef4444"
    # The tooltip lists the two orders; the stop exit states its reason, not «at the open».
    assert c["tips"][1] == ["Position: exit due to stop loss", "Trade: BUY", "Trade: SELL (stop loss)"]
    assert c["tips"][4] == ["Position: exit due to trailing stop", "Trade: SELL (trailing stop)"]
    assert c["tips"][7] == ["Position: exit at the open (invested until the open)", "Trade: SELL"]
    assert c["tips"][3] == ["Position: LONG", "Trade: BUY"]
    # The exit bar on the entry bar is not liquidity: the equity moves, hence a blue segment.
    assert c["line"][1] == "blue" and c["dash"][1] is False
    assert c["line"][2] == "#6b7280"
    # One marker per bar with orders, one order per tooltip line: 6 orders on 5 bars.
    assert sum(1 for r in c["radius"] if r) == 5 and sum(sum(t.startswith("Trade: ") for t in tips) for tips in c["tips"]) == 6


def test_chart_legend_explains_the_combined_marker():
    legend = re.search(r"<small[^>]*>Blue = invested.*?</small>", HTML, re.S).group(0)
    assert "BUY and SELL on the same bar" in legend



# ------------------------------------------------ Fixes after the review
@needs_node
def test_a_dot_is_ambiguous_only_when_the_thousands_reading_fits_the_field():
    # Share, stop loss and trailing do not reach a thousand: «12.125» is just twelve point something.
    got = check_form(position_size_pct="12.125", stop_loss_pct="33.333", trailing_pct="2.125", take_profit_pct="12.125")
    assert got["errors"] == [], got["errors"]
    assert [got["values"][k] for k in ("position_size_pct", "stop_loss_pct", "trailing_pct", "take_profit_pct")] == \
        ["12.125", "33.333", "2.125", "12.125"]
    # Take profit goes up to 1000: «1.000» stays ambiguous, and the message says how to write it (1000, like the limit).
    got = check_form(take_profit_pct="1.000")
    assert [(e["field"], e["text"]) for e in got["errors"]] == [("take_profit_pct",
        "Take profit (%): “1.000” is ambiguous. Write 1000 without a thousands separator, or 1 if you mean a decimal.")]
    assert check_form(take_profit_pct="1000")["errors"] == [], "the limit written in the message can be copied into the field"
    assert check_form(initial_capital="10.000")["errors"][0]["field"] == "initial_capital"


@needs_node
def test_plain_writes_every_digit_with_the_decimal_point_and_no_exponent():
    assert run_js("""[plain(12.5), plain(33.333), plain(1e-7), plain(0.00001), plain(1e21), plain(1000), plain(1e12), plain(-0),
      plain(-2.5), plain(0.1 + 0.2), plain(5e-324 * 0), plain(NaN), plain(null), plain("3")]""") == \
        ["12.5", "33.333", "0.0000001", "0.00001", "1000000000000000000000", "1000", "1000000000000", "0",
         "-2.5", "0.30000000000000004", "0", "—", "—", "—"]
    # What plain() writes is accepted by checkValues and returns the same number.
    got = check_form(position_size_pct=run_js("plain(1e-7)"), fee_bps=run_js("plain(12.5)"))
    assert got["errors"] == [] and float(got["values"]["position_size_pct"]) == 1e-7 and got["values"]["fee_bps"] == "12.5"


def test_use_bot_config_writes_the_bot_numbers_as_a_person_would(page):
    third, tiny = page("""
      const out = [];
      for (const extra of [{ position_size_pct: 33.333, fee_bps: 12.5, slippage_bps: 0.25 }, { position_size_pct: 1e-7 }]) {
        const p = await loaded({}, STATUS({ symbol: "SPY", params: { short_window: 20, long_window: 50, fee_bps: 5, slippage_bps: 0,
          initial_capital: 10000, interval: "1d", period: "2y", ...extra } }));
        await p.backtested(BT());
        p.el("bt-bot").click(); await p.settle();
        out.push({ ...p.bt(), query: p.query("/api/backtest?"), form: p.form(), invalid: p.invalid() });
      }
      return out;
    """)
    assert third["form"]["position_size_pct"] == "33.333" and third["form"]["fee_bps"] == "12.5" and third["form"]["slippage_bps"] == "0.25"
    assert third["query"]["position_size_pct"] == "33.333" and third["query"]["fee_bps"] == "12.5" and third["invalid"] == []
    assert third["bt-bot-note"]["text"] == "Bot configuration loaded: SPY, 1d candles, period 2y, share invested 33.333%."
    # A tiny share does not become «1e-7» (rejected by the form) nor «0%»: all the digits.
    assert tiny["form"]["position_size_pct"] == "0.0000001" and tiny["invalid"] == []
    assert float(tiny["query"]["position_size_pct"]) == 1e-7
    assert tiny["bt-bot-note"]["text"] == "Bot configuration loaded: SPY, 1d candles, period 2y, share invested 0.0000001%."


def test_tiny_position_size_is_never_shown_as_zero_next_to_the_results(page):
    u = page("""
      const p = await loaded();
      return p.backtested(BT({ params: { ...BT().metrics.params, position_size_pct: 0.00001, take_profit_pct: 1000 } }));
    """)
    assert u["bt-params"]["text"].endswith(" · share invested 0.00001%."), u["bt-params"]["text"]
    assert "take profit 1000%" in u["bt-stops"]["text"], "the limit reads as it is written in the field, without a thousands point"


def test_bot_note_with_candles_the_backtest_lacks_and_a_bot_that_does_not_invest(page):
    zero, bad, sized = page("""
      const out = [];
      for (const [pct, mine] of [[0, "75"], [0, "abc"], [40, "75"]]) {
        const p = await loaded({}, STATUS({ symbol: "QQQ", params: { short_window: 10, long_window: 30, fee_bps: 5, slippage_bps: 0,
          initial_capital: 10000, position_size_pct: pct, interval: "90m", period: "60d" } }));
        await p.backtested(BT());
        p.el("bt-size").value = mine;
        p.el("bt-bot").click(); await p.settle();
        out.push({ ...p.bt(), form: p.form(), sent: p.open("/api/backtest?").length });
      }
      return out;
    """)
    for view in (zero, bad, sized):
        assert view["sent"] == 0 and "choose candles and period" in view["bt-bot-note"]["text"]
    # Share 0: the share is not among the loaded items, and the line does not contradict itself.
    assert zero["bt-bot-note"]["text"] == ("The bot uses 90m candles, which the backtest does not have: symbol, SMA, capital and costs are loaded; choose candles and period and run the backtest. The bot does not invest (share 0%): the backtest uses the form's share, 75%.")
    # An invalid form share is not reported as it is.
    assert "abc" not in bad["bt-bot-note"]["text"] and bad["form"]["position_size_pct"] == "abc"
    assert bad["bt-bot-note"]["text"].endswith("The bot does not invest (share 0%): the backtest uses the form's share, which is now invalid: fix it.")
    assert sized["form"]["position_size_pct"] == "40"
    assert sized["bt-bot-note"]["text"].startswith("The bot uses 90m candles, which the backtest does not have: symbol, SMA, capital, costs and share are loaded;")


def test_fixed_quantity_with_a_bot_that_has_no_share_uses_the_form_share(page):
    u = page("""
      const p = await loaded({}, STATUS({ symbol: "SPY", params: { short_window: 20, long_window: 50, fee_bps: 5, slippage_bps: 0,
        initial_capital: 10000, position_size_pct: 0, trade_quantity: 3, interval: "1d", period: "2y" } }));
      await p.backtested(BT());
      p.el("bt-size").value = "60";
      p.el("bt-bot").click(); await p.settle();
      return { ...p.bt(), query: p.query("/api/backtest?") };
    """)
    assert u["query"]["position_size_pct"] == "60"
    assert u["query"]["engine"] == "events" and u["query"]["trade_quantity"] == "3"
    assert u["bt-bot-note"]["text"] == ("Bot configuration loaded: SPY, 1d candles, period 2y. The bot buys a fixed quantity (3): the backtest uses the events engine, with the PaperBroker's real orders.")


def test_chart_legend_says_the_combined_marker_is_for_next_open():
    legend = re.search(r"<small[^>]*>Blue = invested.*?</small>", HTML, re.S).group(0)
    assert "BUY and SELL on the same bar (with next_open" in legend, legend



# ------------------------------------------------ Refinements after the closing review
@needs_node
def test_range_check_and_ambiguity_use_the_same_comparator():
    # withinLimits is the form's limit check, open ends included; «ambiguous» uses the same.
    assert run_js("""[withinLimits(100, 0, 100, true, true), withinLimits(100, 0, 100, true, false), withinLimits(0, 0, 100, true, false),
      withinLimits(0, 0, 500, false, false), withinLimits(500, 0, 500, false, false), withinLimits(1000, 0, 1000, true, true),
      withinLimits(NaN, 0, 1, false, false)]""") == [False, True, False, True, True, False, False]
    assert 'withinLimits(Number(t.replace(/[.,]/, "")), min, max, minOut, maxOut)' in function_body("checkValues")
    assert "is rejected because it is ambiguous" not in SCRIPT, "the checkValues comment said «10.000» is always rejected"


@needs_node
def test_share_text_is_readable_and_never_zero():
    assert run_js("""[shareText(33.33333333333333), shareText(0.00001), shareText(1e-7), shareText(12.5), shareText(50),
      shareText(99.99999), shareText(33.000001), shareText(0.000012345678)]""") == \
        ["33.3333", "0.00001", "0.0000001", "12.5", "50", "99.99999", "33.000001", "0.00001235"]


def test_results_row_shows_a_readable_share(page):
    long, tiny = page("""
      const p = await loaded();
      const out = [await p.backtested(BT({ params: { ...BT().metrics.params, position_size_pct: 100 / 3 } }))];
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT({ params: { ...BT().metrics.params, position_size_pct: 0.00001 } })));
      return out;
    """)
    assert long["bt-params"]["text"].endswith(" · share invested 33.3333%."), long["bt-params"]["text"]
    assert tiny["bt-params"]["text"].endswith(" · share invested 0.00001%."), tiny["bt-params"]["text"]


def test_bot_share_of_zero_is_not_listed_as_loaded(page):
    partial, full = page("""
      const out = [];
      for (const params of [{ short_window: 10, long_window: 30, position_size_pct: 0 },
                            { short_window: 10, long_window: 30, fee_bps: 5, slippage_bps: 0, initial_capital: 10000,
                              position_size_pct: 0, interval: "1d", period: "2y" }]) {
        const p = await loaded({}, STATUS({ symbol: "QQQ", data_interval: undefined, data_period: undefined, params }));
        await p.backtested(BT());
        p.el("bt-bot").click(); await p.settle();
        out.push({ ...p.bt(), form: p.form() });
      }
      return out;
    """)
    # Share 0 is not written into the form (it stays 100): it is not among the loaded items.
    assert partial["form"]["position_size_pct"] == "100"
    assert partial["bt-bot-note"]["text"] == ("Bot configuration partly loaded: only symbol, short SMA and long SMA (the bot state says nothing else). The rest of the form was left as it was. The bot does not invest (share 0%): the backtest uses the form's share, 100%.")
    # Everything else is there: the configuration is loaded, and the line says the bot does not invest.
    assert full["bt-bot-note"]["text"] == ("Bot configuration loaded: QQQ, 1d candles, period 2y. "
        "The bot does not invest (share 0%): the backtest uses the form's share, 100%.")


# ------------------------------------------- Comparison with Buy & Hold
BENCH = {"total_return_pct": 13.96, "cagr_pct": 7.62, "annual_volatility_pct": 18.4, "sharpe_ratio": 0.481, "max_drawdown_pct": -20.5}


@needs_node
def test_bench_compare_says_above_below_or_equal_on_the_number_as_shown():
    assert run_js("""[benchCompare(1.06, 1.06, 2), benchCompare(1.064, 1.061, 2), benchCompare(5, 3, 2), benchCompare(2, 3, 2),
      benchCompare(0.112, 0.481, 3)]""") == [
        {"kind": "equal", "text": "equal to Buy & Hold (1.06)"}, {"kind": "equal", "text": "equal to Buy & Hold (1.06)"},
        {"kind": "better", "text": "above Buy & Hold (3.00)"}, {"kind": "worse", "text": "below Buy & Hold (3.00)"},
        {"kind": "worse", "text": "below Buy & Hold (0.481)"}]
    # Drawdown: the comparison is inverted, smaller in absolute value is better.
    assert run_js("""[benchCompare(-10, -20.5, 2, "drawdown"), benchCompare(-25, -20.5, 2, "drawdown"),
      benchCompare(-14.48, -14.48, 2, "drawdown"), benchCompare(0, -3, 2, "drawdown")]""") == [
        {"kind": "better", "text": "shallower than Buy & Hold (-20.50)"},
        {"kind": "worse", "text": "deeper than Buy & Hold (-20.50)"},
        {"kind": "equal", "text": "equal to Buy & Hold (-14.48)"},
        {"kind": "better", "text": "shallower than Buy & Hold (-3.00)"}]
    assert run_js('[benchCompare(10, 15, 2, "lower"), benchCompare(20, 15, 2, "lower")]') == [
        {"kind": "better", "text": "lower than Buy & Hold (15.00)"}, {"kind": "worse", "text": "higher than Buy & Hold (15.00)"}]
    assert run_js('[benchCompare(null, 1, 2), benchCompare(1, undefined, 2), benchCompare("1", 1, 2), benchCompare(1, NaN, 2)]') == [None] * 4


def test_page_badges_under_each_metric(page):
    same, better, old = page("""
      const p = await loaded();
      // Always-invested strategy: same metrics as Buy & Hold, «equal» on return and drawdown.
      const m = { total_return_pct: 13.96, cagr_pct: 7.62, annual_volatility_pct: 18.4, sharpe_ratio: 0.481, max_drawdown_pct: -20.5 };
      const out = [await p.backtested(BT(m, { benchmark_metrics: m }))];
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT({ max_drawdown_pct: -14.48 }, { benchmark_metrics: m })));
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT()));                      // older API: no benchmark_metrics
      return out;
    """)
    assert badges(same) == {
        "Return %": ["equal", "equal to Buy &amp; Hold (13.96)"], "Max DD %": ["equal", "equal to Buy &amp; Hold (-20.50)"],
        "CAGR %": ["equal", "equal to Buy &amp; Hold (7.62)"], "Sharpe": ["equal", "equal to Buy &amp; Hold (0.481)"],
        "Annual volatility %": ["equal", "equal to Buy &amp; Hold (18.40)"]}
    b = badges(better)
    assert b["Max DD %"] == ["better", "shallower than Buy &amp; Hold (-20.50)"]
    assert b["Return %"] == ["worse", "below Buy &amp; Hold (13.96)"]
    assert b["Annual volatility %"] == ["better", "lower than Buy &amp; Hold (18.40)"]
    assert not set(b) & {"Buy&amp;Hold %", "Trades", "Win rate %", "Data"}, "only the metrics that Buy & Hold has"
    assert not same["bt-bench-note"]["hidden"]
    assert "over the tested period" in re.search(r'<div class="bt-note" id="bt-bench-note" hidden>(.*?)</div>', HTML).group(1)
    assert badges(old) == {} and old["bt-bench-note"]["hidden"]


def test_badge_colours_have_enough_contrast():
    tile = re.search(r"\.metric \{ background:(#[0-9a-f]{6})", HTML).group(1)
    for kind in ("better", "worse"):
        colour = re.search(rf"\.metric \.vs\.{kind} \{{ color:(#[0-9a-f]{{6}})", HTML).group(1)
        assert _contrast(colour, tile) >= 4.5, (kind, colour)


# ------------------------------------------- The essentials first
def test_page_shows_four_metrics_first_and_the_rest_on_request(page):
    first, opened, kept, failed = page("""
      const p = await loaded();
      const first = await p.backtested(BT({}, { benchmark_metrics: { total_return_pct: 1, cagr_pct: 1, annual_volatility_pct: 1, sharpe_ratio: 1, max_drawdown_pct: -1 } }));
      p.el("metrics-more").click(); await p.settle();
      const opened = p.bt();
      p.run("backtest()"); await p.settle();
      const kept = await p.backtested(BT());
      p.run("backtest()"); await p.settle();
      const failed = await p.backtested({ detail: "no" }, 422);
      return [first, opened, kept, failed];
    """)
    assert [t for t, _ in folded_tiles(first)] == ["CAGR %", "Sharpe", "Annual volatility %", "Win rate %", "Data"]
    assert all(hidden for _, hidden in folded_tiles(first)), "behind «Show more» the metrics are hidden"
    assert set(tiles(first)) - {t for t, _ in folded_tiles(first)} == {"Return %", "Buy&amp;Hold %", "Max DD %", "Trades"}
    more = first["metrics-more"]
    assert not more["hidden"] and more["text"] == "Show 5 more metrics" and more["expanded"] == "false"
    assert not any(hidden for _, hidden in folded_tiles(opened))
    assert opened["metrics-more"]["text"] == "Show only the main metrics" and opened["metrics-more"]["expanded"] == "true"
    assert not any(hidden for _, hidden in folded_tiles(kept)), "the choice stays for the next backtest"
    assert failed["metrics-more"]["hidden"] and failed["bt-assumptions"]["hidden"]
    assert re.search(r'<button id="metrics-more"[^>]*aria-controls="metrics"[^>]*aria-expanded="false"[^>]*hidden', HTML)


@needs_node
def test_folds_are_open_on_wide_screens_and_closed_on_phones():
    assert run_js("[foldOpen(null, true), foldOpen(null, false), foldOpen('open', false), foldOpen('closed', true), foldOpen('bogus', false)]") == \
        [True, False, True, False, False]


def test_page_costs_and_logs_fold_and_remember_the_choice(page):
    wide, phone, saved, choice, auto = page("""
      const open = (p) => ({ costs: p.el("costs-box").open, logs: p.el("logs-box").open });
      const out = [open(makePage({ wide: true })), open(makePage({ wide: false })),
                   open(makePage({ wide: true, saved: { "qts_fold_costs-box": "closed", "qts_fold_logs-box": "open" } }))];
      // Click on the title (Enter or Space on the keyboard also make a click): the opening is remembered.
      const p = makePage({ wide: false });
      const toggle = (id) => (p.el(id).listeners.toggle || []).forEach(f => f({}));
      p.el("costs-summary").click(); p.el("costs-box").open = true; toggle("costs-box");
      out.push(Object.fromEntries(p.memory));
      // A change made by the page, without a click, is not remembered.
      p.el("logs-box").open = true; toggle("logs-box");
      out.push(Object.fromEntries(p.memory));
      return out;
    """)
    assert wide == {"costs": True, "logs": True} and phone == {"costs": False, "logs": False}
    assert saved == {"costs": False, "logs": True}
    assert choice == {"qts_fold_costs-box": "open"} and auto == choice
    for box, summary, content in (("costs-box", "costs-summary", "costs"), ("logs-box", "logs-summary", "logs")):
        assert re.search(rf'<details id="{box}" class="fold"[^>]*>\s*<summary id="{summary}"><h2>', HTML), box
        inner = re.search(rf'<details id="{box}".*?</details>', HTML, re.S).group(0)
        assert f'id="{content}"' in inner
    # The logs notice (with «Retry») stays outside the box: it is visible even with the logs closed.
    assert 'id="logs-note"' not in re.search(r'<details id="logs-box".*?</details>', HTML, re.S).group(0)


def test_page_retry_of_closed_logs_opens_them(page):
    u = page("""
      const p = await loaded({ wide: false });
      const closed = p.el("logs-box").open;
      await p.tick();
      await p.respond("/api/status", 200, STATUS());
      await p.respond("/api/logs", 500, {});
      await p.click("logs");
      await p.respond("/api/logs", 200, LOGS("second"));
      return { closed, open: p.el("logs-box").open, focus: p.look().focus, saved: Object.fromEntries(p.memory) };
    """)
    assert u["closed"] is False and u["open"] is True and u["focus"] == "logs"
    assert u["saved"] == {}, "an opening made by the page is not a choice to remember"


# ------------------------------------------- Backtest assumptions
ASSUMPTIONS = {"data_source": "mock", "data_warning": True, "period_start": "2025-03-03", "period_end": "2026-11-27",
               "data_start": "2024-12-24", "warmup_bars": 49, "bars": 455,
               "execution": {"mode": "next_open", "rule": "Signal computed at the bar's close; order executed at the next bar's open (no look-ahead), with commission and slippage on every position change."},
               "fee_bps": 5.0, "slippage_bps": 0.0, "sizing": {"position_size_pct": 40.0, "trade_quantity_modeled": False},
               "stops": {"stop_loss_pct": 3.0, "take_profit_pct": None, "trailing_pct": None},
               "annualization": {"bars_per_year": 252, "method": "market"}, "initial_capital": 10000.0, "engine": "vectorized",
               "dataset_sha256": "f42741c8714810ccf7d6fab085c7c0b4d14962abe7dde40203be9c44483fdda5", "dataset_rows": 504}


def test_page_shows_the_assumptions_next_to_the_results(page):
    shown, missing, hostile, warned = page(f"""
      const p = await loaded();
      const a = {json.dumps(ASSUMPTIONS)};
      const out = [await p.backtested(BT({{}}, {{ assumptions: a }}))];
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT()));
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT({{}}, {{ assumptions: {{ ...a, data_source: "<img src=x>", dataset_sha256: "<b>x</b>", engine: "<i>" }} }})));
      // Fallback data flagged only by data_warning: the red warning is there all the same.
      p.run("backtest()"); await p.settle();
      out.push(await p.backtested(BT({{}}, {{ data_source: "yahoo", assumptions: {{ ...a, data_source: "yahoo" }} }})));
      return out;
    """)
    assert not shown["bt-assumptions"]["hidden"]
    body = shown["bt-assumptions-body"]["html"]
    rows = dict(re.findall(r'<span>(.*?)</span><span data-field="([\w_]+)">', body))
    assert list(rows.values()) == ["data_source", "period", "data_start", "execution", "fee_bps", "slippage_bps", "sizing", "stops",
                                   "annualization", "initial_capital", "engine", "dataset_sha256"]
    text = html.unescape(text_of(body))
    for needle in ("mock: simulated data, not market data", "from 2025-03-03 to 2026-11-27: 455 bars",
                   "from 2024-12-24 (the first 49 bars are used to compute the indicators and are not evaluated)", "next bar's open", "5 bps on every position change",
                   "40% of cash on each purchase; a fixed quantity (TRADE_QUANTITY) is not modelled in this backtest", "stop loss 3%",
                   "252 bars per year (from the market and the candles)", "10,000", "vectorized backtest",
                   ASSUMPTIONS["dataset_sha256"]):
        assert needle in text, (needle, text)
    assert f"<code>{ASSUMPTIONS['dataset_sha256']}</code> · 504 bars" in body
    assert missing["bt-assumptions"]["hidden"], "an older API has no assumptions: no empty box"
    assert "<img" not in hostile["bt-assumptions-body"]["html"] and "&lt;img src=x&gt;" in hostile["bt-assumptions-body"]["html"]
    assert "<b>" not in hostile["bt-assumptions-body"]["html"] and "<i>" not in hostile["bt-assumptions-body"]["html"]
    assert not warned["bt-mock"]["hidden"], "data_warning turns on the red warning even if the source is not called mock"
    assert re.search(r'<details id="bt-assumptions" class="more" hidden>\s*<summary>Backtest assumptions</summary>', HTML)
    assert 'class="bt-alert danger" id="bt-mock"' in HTML


# ------------------------------------------- Double-tap-proof commands
@needs_node
def test_idempotency_key_is_always_one_the_api_accepts():
    keys = run_js("""[newIdempotencyKey({ randomUUID: () => "3f2b8c1e-6a0d-4c7e-9b1a-2d4e6f8a0b1c" }),
      newIdempotencyKey({ getRandomValues: (a) => a.fill(171) }),
      newIdempotencyKey({ randomUUID() { throw new Error("insecure context"); }, getRandomValues: (a) => a.fill(1) }),
      newIdempotencyKey(undefined, () => 0.5), newIdempotencyKey(null, () => 0.999999)]""")
    assert keys == ["3f2b8c1e-6a0d-4c7e-9b1a-2d4e6f8a0b1c", "ab" * 16, "01" * 16, "80" * 16, "ff" * 16]
    assert all(re.fullmatch(r"[A-Za-z0-9-]{1,64}", k) for k in keys)
    assert run_js("newIdempotencyKey(undefined) !== newIdempotencyKey(undefined)") is True


@needs_node
def test_stop_confirmation_lists_the_open_positions():
    one, none, unknown = run_js("""[stopConfirmText({ account: { positions: { SPY: 12.5, QQQ: 0, "BTC-USD": 0.0123 } } }),
      stopConfirmText({ account: { positions: {} } }), stopConfirmText(null)]""")
    assert one.startswith("Stop the bot?") and "SPY 12.5" in one and "BTC-USD 0.0123" in one and "QQQ" not in one
    # A small position is written with all the digits, never «0».
    assert "ETH-USD 0.00001234" in run_js("stopConfirmText({ account: { positions: { 'ETH-USD': 0.00001234 } } })")
    assert "They stay open" in one
    assert "no open positions" in none
    assert "are not known" in unknown and "does not close positions" in unknown


def test_page_run_once_double_tap_sends_one_request_with_a_key(page):
    u = page("""
      const p = await loaded({ crypto: { randomUUID: (() => { let n = 0; return () => `key-${++n}`; })() } });
      // The fake DOM does not read the HTML: the button texts are written here, as on the page.
      for (const [id, label] of [["ctl-start", "▶ Start"], ["ctl-stop", "■ Stop"], ["ctl-run-once", "⟳ Run a cycle"]]) p.el(id).textContent = label;
      const sent = () => p.calls.filter(c => c.url.includes("/api/bot/")).map(c => ({ url: c.url, key: c.opts.headers["Idempotency-Key"] ?? null }));
      const busy = () => Object.fromEntries(["ctl-start", "ctl-stop", "ctl-run-once"].map(id => [id, [p.el(id).getAttribute("aria-disabled"), p.el(id).textContent]]));
      // Human tap: the second arrives 150 ms after the first.
      p.run('control("run-once")'); await p.settle(); p.advance(0.15); p.run('control("run-once")'); await p.settle();
      const during = { sent: sent(), busy: busy(), controls: p.el("controls").getAttribute("aria-busy") };
      // The cycle answers at once (a mock cycle lasts a few milliseconds) and status and logs arrive too:
      // up to 800 ms from the tap the button stays disabled, and another tap at 300 ms does not start.
      await p.respond("/api/bot/run-once", 200, { action: "HOLD", close: 101 });
      await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      p.advance(0.15); p.run('control("run-once")'); await p.settle();
      const after = { busy: busy(), msg: p.el("msg").textContent, sent: sent().length, timers: p.timers().filter(ms => ms < 100000) };
      p.advance(0.6); await p.fireTimers();
      const released = busy();
      p.run('control("run-once")'); await p.settle();
      return { during, after, released, sent: sent() };
    """)
    d = u["during"]
    assert d["sent"] == [{"url": "/api/bot/run-once", "key": "key-1"}], "two taps 150 ms apart: a single request"
    assert d["busy"]["ctl-run-once"] == ["true", "Cycle running…"]
    # Only the pressed button is blocked: Start and Stop stay pressable.
    assert d["busy"]["ctl-start"] == [None, "▶ Start"] and d["busy"]["ctl-stop"] == [None, "■ Stop"]
    assert d["controls"] == "true"
    a = u["after"]
    assert a["msg"] == "Run a cycle: HOLD @ 101" and a["sent"] == 1, "a tap 300 ms after the first does not start"
    assert a["busy"]["ctl-run-once"] == ["true", "Cycle running…"] and a["timers"] == [650]
    assert u["released"] == {"ctl-start": [None, "▶ Start"], "ctl-stop": [None, "■ Stop"], "ctl-run-once": [None, "⟳ Run a cycle"]}
    # Each command has its own key.
    assert u["sent"] == [{"url": "/api/bot/run-once", "key": "key-1"}, {"url": "/api/bot/run-once", "key": "key-2"}]


def test_page_slow_refresh_keeps_the_button_busy_until_it_ends(page):
    u = page("""
      const p = await loaded();
      p.run('control("run-once")'); await p.settle();
      await p.respond("/api/bot/run-once", 200, { action: "HOLD", close: 101 });
      p.advance(2);                                  // beyond the 800 ms, but status and logs have not arrived yet
      const waiting = p.el("ctl-run-once").getAttribute("aria-disabled");
      await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      return { waiting, done: p.el("ctl-run-once").getAttribute("aria-disabled"), timers: p.timers().filter(ms => ms < 100000) };
    """)
    assert u == {"waiting": "true", "done": None, "timers": []}


def test_page_stop_stays_available_while_a_cycle_is_running(page):
    u = page("""
      const status = STATUS({ running: true, account: { broker: "paper", cash: 5000, equity: 10000, positions: { SPY: 10 }, orders: [] } });
      const p = await loaded({}, status);
      p.run('control("run-once")'); await p.settle();            // the cycle is still running
      p.run('control("stop")'); await p.settle();
      p.run('control("stop")'); await p.settle();                // repetition of the same command: it does not start
      return { asked: p.asked.length, run: p.sentTo("/api/bot/run-once"), stop: p.sentTo("/api/bot/stop"),
               busy: ["ctl-start", "ctl-stop", "ctl-run-once"].map(id => p.el(id).getAttribute("aria-disabled")) };
    """)
    assert u == {"asked": 1, "run": 1, "stop": 1, "busy": [None, "true", "true"]}


def test_page_stop_asks_first_and_does_nothing_if_cancelled(page):
    cancelled, confirmed = page("""
      const status = STATUS({ running: true, account: { broker: "paper", cash: 5000, equity: 10000, positions: { SPY: 10 }, orders: [] } });
      const p = await loaded({ confirmAnswer: false }, status);
      p.run('control("stop")'); await p.settle();
      const cancelled = { asked: [...p.asked], sent: p.sentTo("/api/bot/stop"), busy: p.el("ctl-stop").getAttribute("aria-disabled"), msg: p.el("msg").textContent };
      p.net.confirm = true;
      p.run('control("stop")'); await p.settle();
      const confirmed = { asked: p.asked.length, sent: p.sentTo("/api/bot/stop"), busy: p.el("ctl-stop").textContent };
      return [cancelled, confirmed];
    """)
    assert len(cancelled["asked"]) == 1 and "SPY 10" in cancelled["asked"][0]
    assert cancelled["sent"] == 0 and cancelled["busy"] is None and cancelled["msg"] == ""
    assert confirmed == {"asked": 2, "sent": 1, "busy": "Stopping…"}


def test_control_buttons_have_ids_and_the_api_accepts_the_header():
    for action in ("start", "stop", "run-once"):
        assert re.search(rf'<button id="ctl-{action}" type="button"[^>]*onclick="control\(\'{action}\'\)"', HTML), action
    body = function_body("control")
    assert body.index("if (controlBusy[action]) return;") < body.index("fetch("), "the second tap stops before the request"
    assert "CONTROL_MIN_MS" in body and re.search(r"const CONTROL_MIN_MS = 800;", SCRIPT)
    assert '"Idempotency-Key"' in body and "newIdempotencyKey(window.crypto)" in body
    assert "window.confirm(stopConfirmText(lastStatus))" in body


def test_page_two_commands_at_once_show_the_last_one_pressed(page):
    # «Stop» pressed while «Run a cycle» waits for its cycle: the line states the command's name, and
    # the outcome of the cycle that arrives afterwards does not overwrite «Stop: Bot stopped» (the last command pressed).
    u = page("""
      const p = await loaded({}, STATUS({ running: true }));
      p.run('control("run-once")'); await p.settle();
      const waiting = p.el("msg").textContent;
      p.run('control("stop")'); await p.settle();
      const stopping = p.el("msg").textContent;
      await p.respond("/api/bot/stop", 200, { stopped: true, running: false, detail: "Bot stopped" });
      const stopped = p.el("msg").textContent;
      await p.respond("/api/bot/run-once", 200, { action: "BUY", close: 101 });
      const late = p.el("msg").textContent;
      // The cycle that arrives afterwards does not even reopen a stale «Command not sent».
      return { waiting, stopping, stopped, late };
    """)
    assert u == {"waiting": "Run a cycle: …", "stopping": "Stop: …", "stopped": "Stop: Bot stopped",
                 "late": "Stop: Bot stopped"}


def test_page_a_failed_older_command_does_not_mark_the_newer_one(page):
    u = page("""
      const p = await loaded({}, STATUS({ running: true }));
      p.run('control("run-once")'); await p.settle();
      p.run('control("stop")'); await p.settle();
      await p.respond("/api/bot/stop", 200, { detail: "Bot stopped" });
      await p.fail("/api/bot/run-once");                       // the cycle, later, loses the network
      return p.el("msg").textContent;
    """)
    assert u == "Stop: Bot stopped"


# ------------------------------------------------- Event engine in the page
def test_engine_and_fixed_quantity_are_in_the_advanced_block():
    advanced = re.search(r'<details id="bt-advanced".*?</details>', HTML, re.S).group(0)
    for element_id in ("bt-engine", "bt-qty", "bt-engine-help"):
        assert f'id="{element_id}"' in advanced, element_id
    help_text = re.search(r'id="bt-engine-help">(.*?)</div>', HTML).group(1)
    assert "real PaperBroker orders" in help_text and "always use the vectorized engine" in help_text
    assert re.search(r'id="costs-engine-note"[^>]*>Always with the vectorized engine', HTML)


def test_events_engine_goes_only_to_the_backtest_request(page):
    first, sent, costs, static = page("""
      const p = await loaded();
      const first = p.query("/api/backtest?");
      await p.backtested(BT());
      p.change("bt-engine", "events"); p.el("bt-qty").value = "2,5";
      p.el("bt-run").click(); await p.settle();
      const sent = p.query("/api/backtest?");
      await p.respond("/api/backtest", 200, BT());
      const costs = p.query("/api/backtest/costs");
      const s = makePage({ staticSite: true }); await s.settle();
      let got = null;
      s.ctx.__seen = (path, q) => { if (path === "/api/backtest") got = Object.fromEntries(q.entries()); };
      s.run("staticGet = async (path, q) => { __seen(path, q); return new Promise(() => {}); }");
      s.el("bt-engine").value = "events"; s.el("bt-qty").value = "";
      s.run("backtest()"); await s.settle();
      return [first, sent, costs, got];
    """)
    assert "engine" not in first and "trade_quantity" not in first, "with the default engine the request is the usual one"
    # With the event engine the sizing is always explicit (fixed with the quantity, otherwise percent):
    # without it, the API would use the bot's (SIZER=volatility) and the numbers would not be the form's.
    assert sent == {**FIRST_QUERY, "engine": "events", "trade_quantity": "2.5", "sizer": "fixed"}
    assert costs == FIRST_QUERY, "costs (and studies) stay vectorized: no engine or quantity"
    assert static == {**FIRST_QUERY, "engine": "events", "trade_quantity": "0", "sizer": "percent"}, "empty quantity = 0, stated explicitly"


def test_fixed_quantity_with_the_vectorized_engine_is_stopped_in_the_browser(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      p.el("bt-advanced").open = false; p.el("bt-qty").value = "3";
      const before = p.sentTo("/api/backtest");
      p.el("bt-run").click(); await p.settle();
      return { ...p.bt(), sent: p.sentTo("/api/backtest") - before, invalid: p.invalid(), focus: p.look().focus,
               advanced: p.el("bt-advanced").open };
    """)
    assert u["sent"] == 0 and u["invalid"] == ["trade_quantity"] and u["focus"] == "bt-qty" and u["advanced"] is True
    assert u["bt-params"]["text"] == ("Error: Fixed quantity: only applies with the events engine. Choose “Events” in Backtest engine, or enter 0.")


@needs_node
def test_fixed_quantity_is_checked_like_the_api():
    one = lambda **c: [(e["field"], e["text"]) for e in check_form(**c)["errors"]]
    assert check_form(trade_quantity="2,5", engine="events")["values"]["trade_quantity"] == "2.5"
    assert check_form(trade_quantity="0")["errors"] == [] and check_form(trade_quantity="")["errors"] == []
    for bad in ("-1", "x", "1e3", "1000000000001"):
        assert one(trade_quantity=bad, engine="events") == [("trade_quantity", "Fixed quantity: enter a number between 0 and 1000000000000, or leave the field empty "
            "to turn the fixed quantity (the invested share remains) off.")], bad


def test_events_answer_says_how_it_bought_and_the_orders_it_skipped(page):
    u = page("""
      const p = await loaded();
      p.change("bt-engine", "events"); p.el("bt-qty").value = "3";
      p.el("bt-run").click(); await p.settle();
      const ev = BT({ engine: "events", sizing: "fixed", trade_quantity: 3, position_size_pct: null, strict: false },
        { rejected: [{ date: "2025-03-04", side: "BUY", price: 1, quantity: 3, reason: "cash" }], skipped: [],
          assumptions: { engine: "events", sizing: { position_size_pct: null, trade_quantity: 3, trade_quantity_modeled: true },
                         execution: { mode: "next_open", rule: "r" } } });
      const fixed = await p.backtested(ev);
      p.change("bt-qty", "0"); p.el("bt-run").click(); await p.settle();
      const share = await p.backtested(BT({ engine: "events", sizing: "percent", trade_quantity: 0, position_size_pct: 40 },
        { rejected: [], skipped: [{}, {}], assumptions: { engine: "events", sizing: { position_size_pct: 40, trade_quantity: 0,
          trade_quantity_modeled: true } } }));
      p.change("bt-engine", "vectorized"); p.el("bt-run").click(); await p.settle();
      const vec = await p.backtested(BT());
      return { fixed, share, vec };
    """)
    assert not u["fixed"]["bt-engine-used"]["hidden"]
    assert u["fixed"]["bt-engine-used"]["text"] == ("Events engine: real PaperBroker orders, fixed quantity 3 at every purchase; orders rejected 1, skipped 0. The cost sensitivity remains that of the vectorized engine.")
    rows = dict(re.findall(r'data-field="(\w+)">([^<]*)<', u["fixed"]["bt-assumptions-body"]["html"]))
    assert rows["engine"] == "event-driven backtest: real PaperBroker orders, bar by bar like the bot"
    assert rows["sizing"] == "fixed quantity 3 on each purchase (TRADE_QUANTITY)"
    assert u["share"]["bt-engine-used"]["text"].startswith("Events engine: real PaperBroker orders, 40% of cash at every purchase; orders rejected 0, skipped 2.")
    assert u["vec"]["bt-engine-used"]["hidden"] and u["vec"]["bt-engine-used"]["text"] == ""


# ------------------------------------------------------ Price chart
@needs_node
def test_api_dates_become_utc_seconds():
    assert run_js('[utcSeconds("2025-03-03"), utcSeconds("2026-11-27T13:35:00"), utcSeconds("2026-11-27T13:35"),'
                  ' utcSeconds("2026-11-27T09:35:00-04:00"), utcSeconds("2026-11-27T13:35:00Z"), utcSeconds("bogus"), utcSeconds(null)]') == \
        [1740960000, 1795786500, 1795786500, 1795786500, 1795786500, None, None]


@needs_node
def test_drawdown_is_computed_from_the_equity():
    assert run_js("drawdownPct([100, 110, 99, 120, null, 90])") == [0, 0, pytest.approx(-10), 0, None, -25]


@needs_node
def test_price_series_and_markers():
    u = run_js("""(() => {
      const bars = [{ date: "2025-03-03", open: 1, high: 2, low: 0.5, close: 1.5, sma_short: 1.2, sma_long: null },
                    { date: "2025-03-04", open: null, high: null, low: null, close: 1.6, sma_short: 1.3, sma_long: 1.1 },
                    { date: "2025-03-04", open: 1, high: 2, low: 1, close: 1.7 },        // same date: skipped
                    { date: "bogus", close: 1 },
                    { date: "2025-03-05", open: 1.6, high: 1.9, low: 1.4, close: 1.8, sma_short: 1.4, sma_long: 1.2 }];
      const s = priceSeries(bars);
      const m = priceMarkers([{ date: "2025-03-05", side: "SELL" }, { date: "2025-03-04", side: "BUY" },
                              { date: "2025-03-05", side: "BUY" }, { date: "2024-01-01", side: "BUY" }, { date: "2025-03-04", side: "X" }], s.index);
      return { s, m, w: tripWindow({ entry_time: "2025-03-04", exit_time: "2025-03-05", status: "closed" }, s.candles.map(c => c.time)),
               open: tripWindow({ entry_time: "2025-03-03", exit_time: null, status: "open" }, s.candles.map(c => c.time)),
               none: tripWindow({ entry_time: "2020-01-01" }, s.candles.map(c => c.time)) };
    })()""")
    s, m = u["s"], u["m"]
    assert [c["time"] for c in s["candles"]] == [1740960000, 1741046400, 1741132800] and s["skipped"] == 2
    assert s["candles"][1] == {"time": 1741046400, "open": 1.6, "high": 1.6, "low": 1.6, "close": 1.6}
    assert [x["time"] for x in s["short"]] == [1740960000, 1741046400, 1741132800] and len(s["long"]) == 2
    assert [(x["time"], x["text"], x["position"], x["shape"]) for x in m["markers"]] == [
        (1741046400, "BUY", "belowBar", "arrowUp"), (1741132800, "SELL", "aboveBar", "arrowDown"),
        (1741132800, "BUY", "belowBar", "arrowUp")]
    assert m["missing"] == 2
    assert u["w"] == {"from": 1740960000, "to": 1741132800} and u["open"]["to"] == 1741132800 and u["none"] is None


def _curve(n=40, start="2025-03-03"):
    import datetime
    d0 = datetime.date.fromisoformat(start)
    return [{"date": (d0 + datetime.timedelta(days=i)).isoformat(), "equity": 10000 + (i % 7) * 50 - i * 3,
             "benchmark": 10000 + i, "in_market": i % 2} for i in range(n)]


def test_price_chart_draws_candles_averages_markers_and_drawdown(page):
    curve = _curve()
    trades = [{"date": curve[5]["date"], "side": "BUY", "price": 1}, {"date": curve[9]["date"], "side": "SELL", "price": 1},
              {"date": curve[20]["date"], "side": "BUY", "price": 1}, {"date": curve[20]["date"], "side": "SELL", "price": 1},
              {"date": curve[30]["date"], "side": "BUY", "price": 1}]
    trips = [{"entry_time": curve[5]["date"], "exit_time": curve[9]["date"], "status": "closed", "bars": 4},
             {"entry_time": curve[20]["date"], "exit_time": curve[20]["date"], "status": "closed", "bars": 0},
             {"entry_time": curve[30]["date"], "exit_time": curve[39]["date"], "status": "open", "bars": 9}]
    u = page(f"""
      const p = await loaded();
      const curve = {json.dumps(curve)};
      const body = BT({{}}, {{ equity_curve: curve, trades: {json.dumps(trades)}, round_trips: {json.dumps(trips)}, bars: BARS(curve) }});
      const view = await p.backtested(body);
      const g = p.lwc();
      p.run("showTrip(0)"); const first = p.lwc().range;
      p.run("showTrip(2)"); const open = p.lwc().range;
      const rows = (view.trades.html.match(/<tr[^>]*data-trip="(\\d+)"/g) || []).map(r => r.match(/data-trip="(\\d+)"/)[1]);
      // A new backtest removes the previous chart.
      p.el("bt-run").click(); await p.settle();
      const during = p.lwc();
      const utcHidden = p.el("price-utc").hidden;
      return {{ g, first, open, rows, view, during, utcHidden }};
    """)
    g = u["g"]
    assert g["live"] == 1 and g["opts"]["autoSize"] is True and g["opts"]["layout"]["attributionLogo"] is True
    assert len(g["candles"]) == len(curve) and g["fitted"] == 1
    times = [c["time"] for c in g["candles"]]
    assert times == sorted(set(times)) and times[0] == 1740960000, "UTC seconds, strictly increasing"
    assert [(x["title"], x["pane"], len(x["data"])) for x in g["lines"]] == [("Short SMA", 0, 40), ("Long SMA", 0, 40)]
    assert len(g["markers"]) == len(trades), "one mark per executed order"
    assert [m["text"] for m in g["markers"]] == ["BUY", "SELL", "BUY", "SELL", "BUY"]
    (dd,) = g["area"]
    assert dd["pane"] == 1 and dd.get("title") is None and dd["tick"] == "-12.35%" and len(dd["data"]) == len(curve)
    assert dd["data"][0]["value"] == 0 and min(x["value"] for x in dd["data"]) < 0 and g["factors"] == [3, 1]
    assert "3 orders" not in g["aria"] and "5 orders executed" in g["aria"] and "SPY" in g["aria"]
    # Click on the rows: the trade's segment with margin; the open one reaches the last candle.
    assert u["first"] == {"from": times[2], "to": times[12]} and u["open"]["to"] == times[-1]
    assert u["rows"] == ["2", "1", "0"], "data-trip: position in round_trips (the table starts most recent first)"
    assert not u["view"]["trades-hint"]["hidden"] and u["view"]["price-note"]["hidden"]
    assert u["during"]["live"] == 0, "during the new calculation the previous chart does not remain"
    assert u["utcHidden"] is True, "with daily candles the legend does not mention UTC"


# ------------------------------------------------------ Stop and target lines of every trade
@needs_node
def test_level_segments_go_from_entry_to_exit_of_each_trade():
    u = run_js("""(() => {
      const at = priceSeries([0, 1, 2, "x", 4, 5].map(d => ({ date: d === "x" ? "bogus" : `2025-03-0${d + 1}`, close: 1 }))).at;
      const s = levelSegments([{ first: 0, last: 2, stop: [[0, 90], [2, 95]], target: 120 },
                               { first: 4, last: 4, stop: [[4, 80]], target: null },     // one bar, after the skipped one
                               { first: 3, last: 3, stop: [[3, 70]], target: 130 },      // only the skipped bar
                               { first: 1, last: 9, stop: [[1, "x"]], target: NaN },     // bad values
                               null], at);
      return { at, s, none: [levelSegments(undefined, at), levelSegments({}, at)] };
    })()""")
    assert u["at"] == [0, 1, 2, 3, 3, 4, 5]
    s = u["s"]
    assert s["stops"] == [{"from": 0, "to": 1, "price": 90, "trade": 0}, {"from": 2, "to": 2, "price": 95, "trade": 0},
                          {"from": 3, "to": 3, "price": 80, "trade": 1}]
    assert s["targets"] == [{"from": 0, "to": 2, "price": 120, "trade": 0}] and s["trades"] == 5
    assert u["none"] == [{"stops": [], "targets": [], "trades": 0}] * 2


def test_price_chart_draws_the_stop_and_target_of_every_trade(page):
    curve = _curve()
    levels = [{"first": 5, "last": 9, "stop": [[5, 90], [7, 95]], "target": 140},
              {"first": 20, "last": 20, "stop": [[20, 100]], "target": 150},
              {"first": 30, "last": 39, "stop": [[30, 110]], "target": 160}]
    u = page(f"""
      const p = await loaded();
      const curve = {json.dumps(curve)};
      const body = BT({{}}, {{ equity_curve: curve, trades: [], bars: BARS(curve), trade_levels: {json.dumps(levels)} }});
      await p.backtested(body);
      const g = p.lwc(), drawn = p.drawLevels(), narrow = p.drawLevels(60);
      delete body.trade_levels;
      p.el("bt-run").click(); await p.settle(); await p.backtested(body);
      return {{ g, drawn, narrow, plain: p.lwc() }};
    """)
    g, drawn = u["g"], u["drawn"]
    assert g["primitives"] == 1 and not g["autoscale"] and g["legend"]
    assert [x["title"] for x in g["lines"]] == ["Short SMA", "Long SMA"], "no extra series"
    assert "stop and target lines of 3 trades" in g["aria"]
    stop, target = drawn["paths"]
    assert (stop["color"], target["color"], stop["width"]) == ("#f472b6", "#2dd4bf", 1.5) and drawn["painted"] == 7
    # Each level covers its own bars (bar k is at x = 10k + 5); the second step of a trade joins with a vertical.
    assert stop["path"] == [["M", 50, 910], ["L", 70, 910], ["L", 70, 905], ["L", 100, 905],
                            ["M", 200, 900], ["L", 210, 900], ["M", 300, 890], ["L", 400, 890]]
    assert target["path"] == [["M", 50, 860], ["L", 100, 860], ["M", 200, 850], ["L", 210, 850], ["M", 300, 840], ["L", 400, 840]]
    assert u["narrow"]["painted"] == 2, "segments outside the width are skipped"
    plain = u["plain"]
    assert plain["primitives"] == 0 and not plain["legend"] and "stop and target" not in plain["aria"]


def test_price_chart_says_why_it_is_missing(page):
    u = page("""
      const out = {};
      const curve = BT().equity_curve;
      let p = await loaded({ lwcLib: false });
      out.nolib = { ...(await p.backtested(BT({}, { bars: BARS(curve) }))), lwc: p.lwc() };
      p = await loaded();
      out.old = { ...(await p.backtested(BT())), lwc: p.lwc() };
      return out;
    """)
    for key, why in (("nolib", "the Lightweight Charts library did not load (CDN unreachable or file rejected by the integrity check)"),
                     ("old", "the API response has no candles (earlier version)")):
        v = u[key]
        assert v["price-note"]["text"] == f"Price chart not available: {why}." and not v["price-note"]["hidden"], v["price-note"]
        assert v["price-wrap"]["hidden"] and v["lwc"]["live"] == 0 and v["trades-hint"]["hidden"]
        assert "data-trip" not in v["trades"]["html"], "without a chart the rows do not promise to show anything"


def test_intraday_price_chart_shows_the_time_in_utc(page):
    curve = [{"date": f"2026-11-27T{9 + i // 12:02d}:{(i % 12) * 5:02d}:00", "equity": 10000 - i, "benchmark": 10000, "in_market": 1}
             for i in range(30)]
    u = page(f"""
      const p = await loaded();
      const curve = {json.dumps(curve)};
      await p.backtested(BT({{ end: curve[29].date, start: curve[0].date }}, {{ equity_curve: curve, trades: [], round_trips: [],
        bars: BARS(curve), interval: "5m" }}));
      return {{ ...p.lwc(), utcHidden: p.el("price-utc").hidden }};
    """)
    assert u["opts"]["timeScale"]["timeVisible"] is True and u["candles"][1]["time"] - u["candles"][0]["time"] == 300
    assert u["candles"][0]["time"] == 1795770000 and "(UTC time)" in u["aria"] and u["markers"] == []
    assert u["utcHidden"] is False


def test_price_chart_legend_credits_tradingview():
    legend = re.search(r'<div id="price-wrap">.*?</small>', HTML, re.S).group(0)
    assert 'href="https://www.tradingview.com/"' in legend and "Lightweight Charts" in legend and "UTC" in legend
    assert "attributionLogo: true" in function_body("drawPriceChart")


# ------------------------------------------------------ Subresource Integrity
def test_every_external_script_has_subresource_integrity():
    tags = re.findall(r"<script\b[^>]*>", HTML)
    external = [t for t in tags if re.search(r'\bsrc="https?://', t)]
    assert len(external) == 2, external
    for tag in external:
        assert re.search(r'\bintegrity="sha384-[A-Za-z0-9+/]{64}"', tag), tag
        assert 'crossorigin="anonymous"' in tag, tag
        assert re.search(r'src="https://cdn\.jsdelivr\.net/npm/[a-z.-]+@\d+\.\d+\.\d+/dist/[\w.-]+\.js"', tag), \
            "exact version, npm package file as it is (the hash is valid for those bytes)"
    # The page's script stays the only <script> without attributes (SCRIPT looks for it that way).
    assert tags.count("<script>") == 1
    assert 'src="https://cdn.jsdelivr.net/npm/lightweight-charts@5.3.0/dist/lightweight-charts.standalone.production.js"' in HTML


def test_cdn_hashes_match_the_npm_files_when_they_are_at_hand():
    # With the npm packages downloaded (see .claude/references/cdn-libraries.md) the hash is recomputed from the files.
    import base64
    import hashlib
    import os

    checked = 0
    for env, name in (("CHARTJS_FILE", "chart.js"), ("LWC_FILE", "lightweight-charts")):
        path = os.environ.get(env)
        if not path or not Path(path).is_file():
            continue
        digest = base64.b64encode(hashlib.sha384(Path(path).read_bytes()).digest()).decode()
        # the tags also have `defer` (and other attributes) before src
        m = re.search(rf'<script[^>]*\bsrc="[^"]*/npm/{re.escape(name)}@[^"]*"[^>]*>', HTML)
        assert m, f"<script> tag of {name} from the CDN not found"
        assert f'integrity="sha384-{digest}"' in m.group(0), (env, digest)
        checked += 1
    if not checked:
        pytest.skip("CHARTJS_FILE and LWC_FILE not set")


def test_every_id_in_the_page_is_unique():
    ids = re.findall(r'\bid="([^"]+)"', HTML)
    assert sorted({i for i in ids if ids.count(i) > 1}) == []


def test_price_markers_drop_the_words_on_phones(page):
    curve = _curve(12)
    trades = [{"date": curve[3]["date"], "side": "BUY", "price": 1}, {"date": curve[6]["date"], "side": "SELL", "price": 1}]
    u = page(f"""
      const out = {{}};
      for (const wide of [true, false]) {{
        const p = await loaded({{ wide }});
        await p.backtested(BT({{}}, {{ equity_curve: {json.dumps(curve)}, trades: {json.dumps(trades)}, round_trips: [], bars: BARS({json.dumps(curve)}) }}));
        out[wide ? "wide" : "phone"] = p.lwc().markers.map(m => [m.text, m.shape, m.color]);
      }}
      return out;
    """)
    assert u["wide"] == [["BUY", "arrowUp", "#22c55e"], ["SELL", "arrowDown", "#ef4444"]]
    assert u["phone"] == [["", "arrowUp", "#22c55e"], ["", "arrowDown", "#ef4444"]]


# ------------------------------------------- Studies: response formats
TAIL = {"symbol": "SPY", "interval": "1d", "period": "2y", "data_source": "mock"}
_TRAIN = {"bars": 254, "total_return_pct": 7.06, "cagr_pct": 7.0, "sharpe_ratio": 0.493, "sortino_ratio": 0.746, "calmar_ratio": 0.516,
          "max_drawdown_pct": -13.57, "round_trips": 5, "num_trades": 10, "buy_and_hold_return_pct": 18.55}
HOLDOUT = {"objective": "jesse", "optimal_trades": 30, "jesse_ratio": "sharpe",
           "split": {"train_start": "2024-12-26", "training_evaluated_from": "2025-05-14", "train_end": "2026-05-04",
                     "test_start": "2026-05-05", "test_end": "2026-12-01", "train_bars": 353, "training_evaluated_bars": 254, "test_bars": 151},
           "candidates": [{"parameters": {"short_window": 5, "long_window": 50}, "score": 0.0001, "usable": False, "training": _TRAIN},
                          {"parameters": {"short_window": 20, "long_window": 100}, "score": 0.0001, "usable": False,
                           "training": {**_TRAIN, "total_return_pct": -0.3, "sharpe_ratio": 0.06}}],
           "usable": False, "usable_candidates": 0, "chosen_index": 0, "chosen_reason": "first_by_order",
           "chosen": {"short_window": 5, "long_window": 50}, "training": _TRAIN,
           "test": {**_TRAIN, "bars": 151, "total_return_pct": 8.63, "sharpe_ratio": 0.99}, "degraded": True,
           "degrade_reason": "below_threshold", "degrade_threshold": 0.5, "candidates_count": 2,
           "note": "a single training/test split: rerunning it after seeing the test amounts to choosing on the test", **TAIL}
MC = {"method": "shuffle", "simulations": 200, "seed": 12345, "exposure": 1.0, "trades": 2, "level": "closed_trades", "sample_warning": True,
      "actual": {"final_return_pct": -4.0965, "max_drawdown_pct": -5.1045},
      "final_return_pct": {"p5": -4.0965, "p25": -4.0965, "p50": -4.0965, "p75": -4.0965, "p95": -4.0965},
      "max_drawdown_pct": {"p5": -9.0865, "p25": -9.0865, "p50": -9.0865, "p75": -5.2234, "p95": -5.1045},
      "note": "drawdown on the equity at trade end: underestimates the per-bar one", "bands_note": None,
      "bands": {"step": [0, 1, 2], "p5": [0.0, -4.1962, -8.1012], "p25": [0.0, -4.0, -5.2], "p50": [0.0, -4.0, -5.1],
                "p75": [0.0, -1.0, 1.1], "p95": [0.0, 5.4888, 4.3577], "actual": [0.0, -4.076, -5.1045]}, **TAIL}
SIGNAL = {"entry": "next_open", "warmup_bars": 49, "bars": 504,
          "horizons": [{"horizon": 1, "events": 5, "excluded_events": 0, "positive_pct": 0.0, "mean_pct": -0.5187, "median_pct": -0.4331,
                        "worst_pct": -1.1215, "fragility_ratio": None, "baseline": {"bars": 454, "positive_pct": 48.24, "mean_pct": 0.0272,
                        "median_pct": -0.0373}, "excess_mean_pct": -0.5458}],
          "events": [{"date": "2025-05-21", "returns_pct": {"1": -0.4}}] * 5,
          "note": "quality of the signal, not an achievable return: no costs, exits or overlaps", **TAIL}


def test_study_panels_are_closed_and_say_they_use_the_vectorized_engine():
    for box in ("study-holdout", "study-mc", "study-signal"):
        tag = re.search(rf'<details id="{box}"[^>]*>', HTML).group(0)
        assert " open" not in tag, tag
    assert "always with the vectorized engine" in re.search(r'id="studies-note">(.*?)</div>', HTML).group(1)


def test_studies_run_only_when_opened_with_the_backtest_parameters(page):
    u = page(f"""
      const p = await loaded();
      p.change("bt-engine", "events"); p.el("bt-qty").value = "2";
      p.el("bt-run").click(); await p.settle();
      await p.backtested(BT());
      const before = ["holdout", "monte-carlo", "signal-study"].map(x => p.sentTo("/api/backtest/" + x));
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-holdout"); await p.settle();
      const ho = p.query("/api/backtest/holdout");
      const busy = p.el("study-holdout").getAttribute("aria-busy");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      p.el("sig-horizons").value = " 1, 5 ,20 "; open("study-signal"); await p.settle();
      const sig = p.query("/api/backtest/signal-study");
      await p.respond("/api/backtest/signal-study", 200, {json.dumps(SIGNAL)});
      // Closed and reopened: already computed for this backtest, no new request.
      p.el("study-holdout").open = false; open("study-holdout"); await p.settle();
      return {{ before, ho, busy, sig, again: p.sentTo("/api/backtest/holdout"),
               holdout: p.el("study-holdout-body").innerHTML, signal: p.el("study-signal-body").innerHTML,
               idle: p.el("study-holdout").getAttribute("aria-busy") }};
    """)
    assert u["before"] == [0, 0, 0], "no study until its box opens"
    assert u["ho"] == FIRST_QUERY, "studies on the backtest's parameters, without engine or quantity"
    assert u["sig"] == {**FIRST_QUERY, "horizons": "1,5,20"} and u["again"] == 1
    assert u["busy"] == "true" and u["idle"] == "false"
    h = text_of(u["holdout"])
    assert "Training from 2025-05-14 to 2026-05-04 (254 bars evaluated), test from 2026-05-05 to 2026-12-01 (151 bars)" in h
    assert "chose SMA 5/50 on the training set only" in h and "Candidates: 2" in h
    assert "not usable" in h and "No candidate is usable on the training set (0 of 2)" in h
    assert "degraded" in h and "Test Sharpe below the threshold relative to the training Sharpe (threshold 50%)" in h
    assert "Do not choose again after seeing the test" in h
    assert 'class="chosen"' in u["holdout"] and u["holdout"].count("<tr") == 3 + 8, "candidates and training versus test"
    s = text_of(u["signal"])
    assert "without costs" in s and "5 signal crossings from 0 to 1" in s and "Baseline: mean %" in s and "-0.55" in s


CONFUSION = {"fee_bps": 5.0, "threshold_pct": 0.1, "warmup_bars": 49, "bars": 504, "rule": "rule",
             "horizons": [{"horizon": 5, "bars": 450, "hits": 120, "false_alarms": 80, "misses": 100, "correct_flat": 150,
                           "precision_pct": 60.0, "recall_pct": 54.55, "rise_share_pct": 48.89}]}


def _signal_body(page, body: dict) -> str:
    return page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-signal"); await p.settle();
      await p.respond("/api/backtest/signal-study", 200, {json.dumps(body)});
      return p.el("study-signal-body").innerHTML;
    """)


def test_signal_study_shows_the_confusion_tables(page):
    html = _signal_body(page, {**SIGNAL, "confusion": CONFUSION})
    s = text_of(html)
    assert "Horizon 5 bars" in s and "Rise beyond costs" in s and "No rise" in s
    assert "Long signal (1)" in s and "Flat signal (0)" in s
    assert html.count('<table class="study">') == 2
    for n in ("120", "80", "100", "150"):
        assert n in s
    assert "Precision 60.00%" in s and "Recall 54.55%" in s and "Rises 48.89%" in s and "threshold 0.1%" in s
    assert "2 × commission" in s
    # Earlier response (without confusion) or malformed: no extra table, no error, no markup.
    assert _signal_body(page, SIGNAL).count('<table class="study">') == 1
    odd = _signal_body(page, {**SIGNAL, "confusion": {**CONFUSION, "horizons": "<img src=x>"}})
    assert odd.count('<table class="study">') == 1 and "<img" not in odd
    evil = _signal_body(page, {**SIGNAL, "confusion": {**CONFUSION, "horizons": [{"horizon": "<b>x", "hits": "<i>"}]}})
    assert "<b>" not in evil and "<i>" not in evil


def test_superseded_study_answers_are_dropped(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-mc"); await p.settle();
      p.change("mc-method", "bootstrap"); await p.settle();          // second calculation of the same study: queued
      const queued = p.open("/api/backtest/monte-carlo").length;
      await p.respond("/api/backtest/monte-carlo", 200, {{ ...{json.dumps(MC)}, simulations: 111 }});
      const afterOld = p.el("study-mc-body").textContent;
      const methods = [0, 1].map(i => p.query("/api/backtest/monte-carlo", i).method);
      await p.respond("/api/backtest/monte-carlo", 200, {{ ...{json.dumps(MC)}, method: "bootstrap", simulations: 222 }});
      const afterNew = p.el("study-mc-body").textContent;
      // New backtest while the study calculates: the stale response is not shown, and the study restarts (it is open).
      p.change("mc-method", "shuffle"); await p.settle();
      p.el("bt-run").click(); await p.settle();
      await p.respond("/api/backtest/monte-carlo", 200, {{ ...{json.dumps(MC)}, simulations: 333 }});
      const during = p.el("study-mc-body").textContent;
      await p.backtested(BT());
      await p.settle();
      const restarted = p.open("/api/backtest/monte-carlo").length;
      return {{ methods, queued, afterOld, afterNew, during, restarted }};
    """)
    assert u["methods"] == ["shuffle", "bootstrap"] and u["queued"] == 1, "one study at a time"
    assert u["afterOld"] == "Computing…" and "222 scenarios" in u["afterNew"] and "resampled" in u["afterNew"]
    assert "333" not in u["during"] and u["restarted"] == 1


def test_monte_carlo_band_on_the_equity_chart_at_the_exit_instants(page):
    curve = _curve(12)
    trips = [{"entry_time": curve[2]["date"], "exit_time": curve[4]["date"], "status": "closed", "bars": 2},
             {"entry_time": curve[6]["date"], "exit_time": curve[9]["date"], "status": "closed", "bars": 3},
             {"entry_time": curve[10]["date"], "exit_time": curve[11]["date"], "status": "open", "bars": 1}]
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT({{}}, {{ equity_curve: {json.dumps(curve)}, round_trips: {json.dumps(trips)}, trades: [],
                                     assumptions: {{ engine: "vectorized" }} }}));
      p.el("study-mc").open = true; p.el("study-mc").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/monte-carlo", 200, {json.dumps(MC)});
      const ds = p.run("chart.config.data.datasets.map(d => [d.label, d.data])");
      const text = p.el("study-mc-body").textContent;
      p.el("bt-run").click(); await p.settle(); await p.backtested(BT());
      return {{ ds, text, after: p.run("chart.config.data.datasets.map(d => d.label)") }};
    """)
    labels = [d[0] for d in u["ds"]]
    assert labels == ["Strategy SPY", "Buy & Hold", "Monte Carlo p95", "Monte Carlo p5"]
    hi, lo = u["ds"][2][1], u["ds"][3][1]
    assert [i for i, v in enumerate(hi) if v is not None] == [0, 4, 9], "start of the curve and exits of the closed trades"
    assert hi[4] == pytest.approx(10000 * 1.054888) and lo[9] == pytest.approx(10000 * (1 - 0.081012))
    t = html.unescape(u["text"])
    assert "200 scenarios (trade order shuffled, seed 12345) on 2 closed trades, exposure 100%" in t
    assert "small sample" in t and "P5–p95 band on the equity chart" in t and "-9.09" in t
    assert u["after"] == ["Strategy SPY", "Buy & Hold"], "a new backtest redraws the chart without the stale band"


@needs_node
@pytest.mark.parametrize("minimum, select, detail, field", [
    ("400", "score", "No combination has at least 400 closed trades in the training", "ho-min-trades"),
    ("", "eb", "No combination has at least 2 closed trades in the training", "ho-select"),
    ("0", "eb", "No combination has at least 2 closed trades in the training", "ho-select"),
    ("", "score", "strategies: unknown strategy", "ho-strategies"),
])
def test_holdout_422_marks_the_field_to_change(page, minimum, select, detail, field):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.el("ho-min-trades").value = "{minimum}"; p.el("ho-select").value = "{select}";
      p.el("study-holdout").open = true; p.el("study-holdout").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/holdout", 422, {{ detail: {json.dumps(detail)} }});
      return {{ text: p.el("study-holdout-body").textContent,
               marked: ["ho-seed", "ho-min-trades", "ho-strategies", "ho-select"].filter(id => p.el(id).getAttribute("aria-invalid")) }};
    """)
    assert u["marked"] == [field]
    assert u["text"].startswith("Error: ")
    assert ". Fix the marked field: the study restarts by itself." in u["text"] and ".." not in u["text"]


def test_study_errors_are_said_in_the_panel_with_a_retry_and_on_the_right_field(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      // Wrong horizons: stopped in the browser, on the right field, no request.
      p.el("sig-horizons").value = "1,2,3,4,5,6"; open("study-signal"); await p.settle();
      const local = {{ text: p.el("study-signal-body").textContent, invalid: p.el("sig-horizons").getAttribute("aria-invalid"),
                      sent: p.sentTo("/api/backtest/signal-study") }};
      // A server 422 on the horizons marks the same field; no «Retry» (it would resend the same request):
      // the field is corrected and the study restarts. The study is not «done».
      p.el("sig-horizons").value = "1, 5"; p.change("sig-horizons", "1, 5"); await p.settle();
      const fixed = p.el("sig-horizons").getAttribute("aria-invalid");
      await p.respond("/api/backtest/signal-study", 422, {{ detail: "horizons: each value must be between 1 and 250" }});
      const body = p.el("study-signal-body");
      const server = {{ text: body.textContent, invalid: p.el("sig-horizons").getAttribute("aria-invalid"),
                       button: body.querySelector("button") && body.querySelector("button").attrs["aria-label"] }};
      p.change("sig-horizons", "1, 5"); await p.settle();
      const retried = p.open("/api/backtest/signal-study").length;
      await p.respond("/api/backtest/signal-study", 200, {json.dumps(SIGNAL)});
      // Closed and reopened after an error: it is recomputed (it was not «done»).
      open("study-holdout"); await p.settle();
      await p.respond("/api/backtest/holdout", 500, {{ detail: "broken" }});
      p.el("study-holdout").open = false; open("study-holdout"); await p.settle();
      return {{ local, fixed, server, retried, again: p.open("/api/backtest/holdout").length,
               ok: p.el("study-signal-body").textContent.includes("crossings") }};
    """)
    assert u["local"] == {"text": "Error: Horizons: at most 5 values (now 6).", "invalid": "true", "sent": 0}
    assert u["fixed"] is None, "once the field is corrected, the sign goes away"
    assert u["server"] == {"text": "Error: “Horizons”: each value must be between 1 and 250. Fix the marked field: the study "
                                   "restarts by itself. ", "invalid": "true", "button": None}
    assert u["retried"] == 1 and u["ok"] and u["again"] == 1


@needs_node
def test_horizons_are_checked_like_the_api():
    assert run_js('["1,5,20", " 1 , 5 ", "1,2,3,4,5,6", "0", "251", "1,1", "a", "", "1,,2"].map(checkHorizons)') == [
        {"value": "1,5,20"}, {"value": "1,5"}, {"error": "Horizons: at most 5 values (now 6)."},
        {"error": "Horizons: each value between 1 and 250 bars."}, {"error": "Horizons: each value between 1 and 250 bars."},
        {"error": "Horizons: no repetitions."}] + [{"error": "Horizons: enter whole numbers separated by commas, for example 1,5,20."}] * 3


def test_open_studies_run_one_at_a_time(page):
    u = page(f"""
      const p = await loaded();
      for (const id of ["study-holdout", "study-mc", "study-signal"]) p.el(id).open = true;
      await p.backtested(BT());
      const open = () => ["holdout", "monte-carlo", "signal-study"].map(x => p.open("/api/backtest/" + x).length);
      const steps = [open()];
      const waiting = p.el("study-mc-body").textContent;
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)}); steps.push(open());
      await p.respond("/api/backtest/monte-carlo", 200, {json.dumps(MC)}); steps.push(open());
      await p.respond("/api/backtest/signal-study", 200, {json.dumps(SIGNAL)}); steps.push(open());
      return {{ steps, waiting }};
    """)
    assert u["steps"] == [[1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, 0]]
    assert u["waiting"] == "Waiting for the other studies…"


def test_busy_server_503_is_retried_once_by_itself(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      p.el("study-holdout").open = true; p.el("study-holdout").listeners.toggle.forEach(f => f({}));  await p.settle();
      await p.respond("/api/backtest/holdout", 503, { detail: "Another study is running: try again shortly." });
      const first = { text: p.el("study-holdout-body").textContent, timers: p.timers() };
      await p.fireTimers();
      const again = p.open("/api/backtest/holdout").length;
      await p.respond("/api/backtest/holdout", 503, { detail: "Another study is running: try again shortly." });
      return { first, again, second: p.el("study-holdout-body").textContent, timers: p.timers() };
    """)
    assert u["first"]["text"] == "Server busy with another computation: new attempt in 5 seconds…" and 5000 in u["first"]["timers"]
    assert u["again"] == 1
    assert u["second"] == "Error: Another study is running: try again shortly. Retry", "the second time: error with «Retry»"
    assert 5000 not in u["timers"], "a single automatic attempt"


def test_monte_carlo_band_is_not_drawn_on_the_event_engine_and_follows_the_execution_rule(page):
    curve = _curve(12)
    trips = [{"entry_time": curve[2]["date"], "exit_time": curve[4]["date"], "status": "closed", "bars": 2},
             {"entry_time": curve[6]["date"], "exit_time": curve[9]["date"], "status": "closed", "bars": 3}]
    u = page(f"""
      const out = {{}};
      for (const [name, engine, execution] of [["events", "events", "next_open"], ["close", "vectorized", "close"]]) {{
        const p = await loaded();
        if (engine === "events") {{ p.change("bt-engine", "events"); p.el("bt-run").click(); await p.settle(); }}
        await p.backtested(BT({{ params: {{ ...BT().metrics.params, execution }} }}, {{ equity_curve: {json.dumps(curve)},
          round_trips: {json.dumps(trips)}, trades: [], assumptions: {{ engine }} }}));
        p.el("study-mc").open = true; p.el("study-mc").listeners.toggle.forEach(f => f({{}})); await p.settle();
        await p.respond("/api/backtest/monte-carlo", 200, {json.dumps(MC)});
        out[name] = {{ ds: p.run("chart.config.data.datasets.map(d => [d.label, d.data])"), text: p.el("study-mc-body").textContent }};
      }}
      return out;
    """)
    assert [d[0] for d in u["events"]["ds"]] == ["Strategy SPY", "Buy & Hold"]
    assert "Band not drawn: the backtest above uses the events engine." in u["events"]["text"]
    hi = u["close"]["ds"][2][1]
    assert [i for i, v in enumerate(hi) if v is not None] == [0, 5, 10], "with close: the bar after the exit"


def test_signal_study_says_when_the_event_list_is_cut(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.el("study-signal").open = true; p.el("study-signal").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/signal-study", 200, {{ ...{json.dumps(SIGNAL)}, events_total: 550, events_truncated: true }});
      return p.el("study-signal-body").textContent;
    """)
    assert "550 signal crossings from 0 to 1, showing the last 5 · without costs." in u


def test_study_notes_are_sentences():
    esc = re.search(r"^const esc = .*$", SCRIPT, re.M).group(0).replace("const esc", "globalThis.esc")
    out = run_js("""(() => { %s; return [sentence("quality of the signal: no costs"), sentence("Already a sentence."), sentence(null),
      holdoutHtml({ note: "a single training/test split: rerunning it amounts to choosing on the test", usable: false, degraded: false, candidates: [] })]; })()""" % esc)
    assert out[:3] == ["Quality of the signal: no costs.", "Already a sentence.", "—"]
    h = out[3]
    assert "<strong>Do not choose again after seeing the test.</strong>" in h
    assert "not usable" in h and "kept" not in h, "never «not usable» and «kept» together"


def test_static_site_runs_the_studies_in_python_or_says_they_are_missing(page):
    u = page("""
      const out = {};
      for (const has of [true, false]) {
        const s = makePage({ staticSite: true }); await s.settle();
        s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
          api: { snapshot_name: () => { throw new Error("no"); } }, index: { symbols: {} },
          studies: ${has} ? { holdout: (p, csv) => ({ got: p, csv }) } : null })`);
        out[has] = await s.run(`staticGet("/api/backtest/holdout", new URLSearchParams({ symbol: "SPY", train_frac: "0.7" }))`);
      }
      return out;
    """)
    assert u["true"] == {"ok": True, "status": 200, "body": {"got": {"symbol": "SPY", "train_frac": "0.7"}, "csv": None}}
    assert u["false"] == {"ok": False, "status": 404, "body": {"detail": "study not available without a server: module missing"}}


def test_static_studies_module_that_fails_to_import_leaves_the_backtest_working():
    body = function_body("loadPython")
    assert "try { studies = py.pyimport(\"web.studies\"); }" in body and "studiesWhy" in body
    assert "studiesWhy" in function_body("staticGet")


# ------------------------------------------------- Form, charts, CDN, keyboard
@needs_node
def test_stops_with_the_event_engine_are_sent_now_that_the_engine_models_them():
    # The event engine has the stops: the form no longer stops them.
    assert check_form(stop_loss_pct="2", engine="events")["errors"] == []
    assert check_form(stop_loss_pct="2", take_profit_pct="5", trailing_pct="3", engine="events")["errors"] == []
    assert "const EVENTS_MODEL_STOPS = true;" in SCRIPT


def test_event_engine_with_stops_shows_the_exit_reasons(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      p.el("bt-advanced").open = true; p.change("bt-engine", "events"); p.el("bt-stop").value = "2"; p.el("bt-trailing").value = "4";
      p.el("bt-run").click(); await p.settle();
      const sent = p.query("/api/backtest?");
      const view = await p.backtested(BT({ engine: "events", exit_reasons: { signal: 1, stop_loss: 2, take_profit: 0, trailing_stop: 1, risk_stop_loss: 1 },
        params: { ...BT().metrics.params, stop_loss_pct: 2, trailing_pct: 4 } },
        { round_trips: [TRIP({ exit_reason: "risk_stop_loss" }), TRIP({ exit_reason: "stop_loss" })], assumptions: { engine: "events" } }));
      return { sent, view, rows: p.el("trades").innerHTML };
    """)
    assert u["sent"]["engine"] == "events" and u["sent"]["stop_loss_pct"] == "2" and u["sent"]["trailing_pct"] == "4"
    stats = text_of(u["view"]["more-stats-body"]["html"])
    assert "signal 1 · stop loss 2 · trailing stop 1 · protection stop 1" in stats
    assert "protection stop" in text_of(u["rows"]) and u["view"]["bt-stops"]["text"].startswith("Active stops: stop loss 2% · trailing stop 4%.")


def test_fixed_quantity_answer_does_not_talk_about_the_share(page):
    u = page("""
      const p = await loaded();
      p.change("bt-engine", "events"); p.el("bt-qty").value = "3"; p.el("bt-size").value = "50";
      p.el("bt-run").click(); await p.settle();
      return (await p.backtested(BT({ engine: "events", trade_quantity: 3, sizing: "fixed",
        params: { ...BT().metrics.params, position_size_pct: 50 } }, { rejected: [], skipped: [{}], skipped_total: 120, rejected_total: 7 })));
    """)
    assert "share invested" not in u["bt-params"]["text"], u["bt-params"]["text"]
    assert "orders rejected 7, skipped 120" in u["bt-engine-used"]["text"], "the counts come from the totals"


def test_price_chart_error_does_not_stop_costs_and_studies(page):
    u = page("""
      const p = await loaded();
      p.ctx.LightweightCharts.LineSeries = "Broken";
      const orig = p.ctx.LightweightCharts.createChart;
      p.ctx.LightweightCharts.createChart = (el, o) => { const c = orig(el, o), add = c.addSeries;
        c.addSeries = (t, ...a) => { if (t === "Broken") throw new Error("broken"); return add(t, ...a); }; return c; };
      p.el("study-mc").open = true;
      await p.respond("/api/backtest", 200, BT({}, { bars: BARS(BT().equity_curve) }));
      return { ...p.bt(), costs: p.open("/api/backtest/costs").length, mc: p.open("/api/backtest/monte-carlo").length, lwc: p.lwc() };
    """)
    assert u["price-note"]["text"] == "Price chart not available: error drawing the chart." and not u["price-note"]["hidden"]
    assert u["costs"] == 1 and u["mc"] == 1 and u["lwc"]["live"] == 0 and u["price-wrap"]["hidden"]


def test_drawdown_skips_repeated_dates(page):
    u = page("""
      const p = await loaded();
      const curve = [...BT().equity_curve, { ...BT().equity_curve[3] }];
      await p.backtested(BT({}, { equity_curve: curve, bars: BARS(BT().equity_curve) }));
      return { lwc: p.lwc(), note: p.el("price-note").textContent };
    """)
    assert u["lwc"]["live"] == 1 and len(u["lwc"]["area"][0]["data"]) == 4


def test_price_chart_options_after_review(page):
    u = page("""
      const out = {};
      for (const wide of [true, false]) {
        const p = await loaded({ wide });
        const curve = BT().equity_curve;
        await p.backtested(BT({}, { equity_curve: curve, bars: BARS(curve) }));
        out[wide ? "wide" : "phone"] = p.lwc();
      }
      return out;
    """)
    g = u["wide"]
    assert g["opts"]["timeScale"]["minBarSpacing"] <= 0.01, "fitContent must show the whole period of the aria-label"
    sizes = [m.get("size") for m in u["phone"]["markers"]]
    assert sizes and set(sizes) == {2}, "on the phone larger arrows"
    assert all("size" not in m for m in g["markers"])
    assert "lastValueVisible: false, invertFilledArea" in function_body("drawPriceChart")
    assert "Math.min(r.priceRange.minValue, -1)" in function_body("drawPriceChart")


def test_equity_chart_says_why_it_is_missing(page):
    note = page("""const p = await loaded({ chartLib: false }); await p.backtested(BT());
      return { text: p.el("chart-note").textContent, hidden: p.el("chart-note").hidden };""")
    assert note == {"text": "Equity chart not available: the Chart.js library did not load (CDN unreachable "
                            "or file rejected by the integrity check).", "hidden": False}
    ok = page("""const p = await loaded(); await p.backtested(BT()); return p.el("chart-note").hidden;""")
    assert ok is True


def test_cdn_scripts_are_deferred_and_the_page_waits_for_them():
    for tag in re.findall(r'<script\b[^>]*src="https://[^"]*"[^>]*>', HTML):
        assert re.match(r"<script defer ", tag), tag
    body = function_body("backtest")
    assert body.index("await waitLibs()") < body.index("drawChart(body)")
    assert 'addEventListener("DOMContentLoaded"' in SCRIPT


def test_trade_rows_answer_to_enter_and_space(page):
    curve = _curve(30)
    trips = [{"entry_time": curve[5]["date"], "exit_time": curve[9]["date"], "status": "closed", "bars": 4},
             {"entry_time": curve[20]["date"], "exit_time": curve[25]["date"], "status": "closed", "bars": 5}]
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT({{}}, {{ equity_curve: {json.dumps(curve)}, trades: [], round_trips: {json.dumps(trips)}, bars: BARS({json.dumps(curve)}) }}));
      const press = (key, trip) => {{ let prevented = false;
        const target = {{ closest: (sel) => sel === "tr[data-trip]" ? {{ dataset: {{ trip: String(trip) }} }} : null }};
        p.el("trades").listeners.keydown.forEach(f => f({{ key, target, preventDefault: () => {{ prevented = true; }} }}));
        return {{ range: p.lwc().range, prevented }}; }};
      const enter = press("Enter", 0), space = press(" ", 1), other = press("a", 0);
      const click = (() => {{ p.el("trades").listeners.click.forEach(f => f({{ target: {{ closest: () => ({{ dataset: {{ trip: "0" }} }}) }} }}));
        return p.lwc().range; }})();
      return {{ enter, space, other, click, times: p.lwc().candles.map(c => c.time) }};
    """)
    t = u["times"]
    assert u["enter"] == {"range": {"from": t[2], "to": t[12]}, "prevented": True}
    assert u["space"]["prevented"] is True and u["space"]["range"] == {"from": t[17], "to": t[28]}
    assert u["other"] == {"range": u["space"]["range"], "prevented": False}, "other keys: nothing"
    assert u["click"] == {"from": t[2], "to": t[12]}


def test_chart_legend_explains_the_monte_carlo_band():
    legend = re.search(r"<small[^>]*>Blue = invested.*?</small>", HTML, re.S).group(0)
    assert "Monte Carlo p5–p95 band" in legend and "vectorized engine" in legend and "at the exit times" in legend


# ------------------------------------------- Protections and archive
RISK = {"max_drawdown_pct": 10.0, "cooldown_bars": 12, "stop_loss_pct": 5.0, "peak_equity": 10500.0, "drawdown_pct": -3.25,
        "paused": False, "pause_reason": None, "pause_bars_left": 0, "stopped_out": False, "last_note": None}


@needs_node
def test_risk_text_says_off_on_or_paused_and_why():
    out = run_js("""[riskText(null), riskText(undefined), riskText(%s),
      riskText({ ...%s, paused: true, pause_reason: "drawdown", pause_bars_left: 7, drawdown_pct: -11.2 }),
      riskText({ ...%s, paused: true, pause_reason: "loss", pause_bars_left: 1 }),
      riskText({ ...%s, stopped_out: true, drawdown_pct: null, max_drawdown_pct: null })]""" % ((json.dumps(RISK),) * 4))
    assert out[0] == out[1] == "off"
    assert out[2] == "active: current drawdown -3.25% (pause beyond -10%), pause 12 candles after a loss, stop 5% from the entry price"
    assert out[3].startswith("paused because of drawdown (7 candles left): current drawdown -11.20%")
    assert out[4].startswith("paused after a losing close (1 candle left)")
    assert out[5] == ("active: pause 12 candles after a loss, stop 5% from the entry price; position closed by the stop, "
                      "no re-entry until the signal goes back to 0")


@needs_node
def test_risk_text_shows_the_daily_limits_only_when_the_keys_are_there():
    daily = {"daily_loss_pct": 2.0, "daily_profit_pct": 0.0, "day": "2024-01-02", "day_start_equity": 10000.0,
             "day_return_pct": -1.5, "daily_hit": None, "daily_budget": "BUY skipped (risk_daily_budget): x"}
    out = run_js("""[riskText(%s), riskText({ ...%s, ...%s, daily_hit: "loss", day_return_pct: -2.1 }),
      riskText({ ...%s, daily_loss_pct: 0, daily_profit_pct: 4, day_return_pct: 4.5, daily_hit: "profit",
                 daily_budget: null })]""" % ((json.dumps(RISK), json.dumps(RISK), json.dumps(daily), json.dumps(RISK))))
    assert out[0] == "active: current drawdown -3.25% (pause beyond -10%), pause 12 candles after a loss, stop 5% from the entry price"
    assert "daily loss limit -2%" in out[1] and "day -2.10%" in out[1]
    assert "budget: BUY skipped (risk_daily_budget): x" in out[1]
    assert out[1].endswith("daily loss limit reached, no BUY until the next day")
    assert "daily profit limit +4%" in out[2] and "day +4.50%" in out[2]
    assert "daily loss limit" not in out[2].split(";")[0] and out[2].endswith("no BUY until the next day")


def test_status_shows_protections_and_the_last_risk_note(page):
    u = page(f"""
      const out = {{}};
      for (const [name, extra] of [["off", {{ risk: null }}], ["missing", {{}}],
                                   ["on", {{ risk: {{ ...{json.dumps(RISK)}, paused: true, pause_reason: "drawdown", pause_bars_left: 3 }},
                                            last_signal: {{ action: "HOLD", close: 100, risk_note: "BUY not sent: pause for drawdown" }} }}],
                                   ["no_note", {{ risk: {json.dumps(RISK)}, last_signal: {{ action: "HOLD", close: 100 }} }}]]) {{
        const p = await loaded({{}}, STATUS(extra));
        out[name] = p.look().status;
      }}
      return out;
    """)
    assert "Protectionsoff" in u["off"] and "Protectionsoff" in u["missing"]
    assert "Protectionspaused because of drawdown (3 candles left)" in u["on"]
    assert "Protections noteBUY not sent: pause for drawdown" in u["on"]
    assert "Protections note" not in u["no_note"] and "Protections note" not in u["off"], "risk_note absent = null"


def test_account_shows_the_archive_and_why_it_is_suspended(page):
    u = page("""
      const out = {};
      const cases = {
        suspended: { account: { broker: "paper", detail: "account not available: archive unreadable", archive_suspended: true },
                     state_db: { enabled: true, path: "state.db", loaded: false, writes: 0, failed_writes: 2, last_error: "disk full",
                                 suspended: true, warning: null } },
        off: { state_db: { enabled: false, path: "state.db", reason: "STATE_DB_PATH in a folder that does not exist" } },
        ok: { state_db: { enabled: true, path: "state.db", loaded: true, loaded_cycles: 40, writes: 12, failed_writes: 0,
                          last_write_at: "2026-11-28T10:00:00+00:00", last_error: null, suspended: false, warning: null } },
        none: {} };
      for (const [name, extra] of Object.entries(cases)) { const p = await loaded({}, STATUS(extra)); out[name] = p.look().account; }
      return out;
    """)
    assert "Noticeaccount not available: archive unreadable" in u["suspended"]
    assert "Archivestate.db: suspended, 0 writes, 2 failed (last error: disk full)" in u["suspended"]
    assert "Archiveoff: STATE_DB_PATH in a folder that does not exist" in u["off"]
    assert "Archivestate.db: loaded (40 cycles), 12 writes" in u["ok"]
    assert "Archive" not in u["none"] and "Notice" not in u["none"]


def test_slow_cdn_draws_without_charts_after_ten_seconds():
    body = function_body("waitLibs")
    assert "LIBS_WAIT_MS" in body and "Promise.race" in body and "clearTimeout" in body
    assert re.search(r"const LIBS_WAIT_MS = 10000;", SCRIPT)
    assert "await waitLibs()" in function_body("backtest")


def test_static_python_errors_lose_their_class_name_like_the_api(page):
    # After the merge: InsufficientDataError (subclass of ValueError) arrives from Pyodide with the module name;
    # the API says only the message (str(exc)), and so must the serverless site.
    u = page("""
      const out = [];
      for (const msg of ["Traceback\\nstrategy.quant_model.InsufficientDataError: Insufficient data: need at least 50 bars, received 1.",
                         "Traceback\\nValueError: fee_bps must be between 0 and 500", "PythonError: bogus",
                         "Traceback\\nValueError: Stop: level: 3"]) {
        const s = makePage({ staticSite: true }); await s.settle();
        s.ctx.__msg = msg;
        s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
          api: { snapshot_name: () => { throw new Error("no"); }, backtest: () => { throw new Error(__msg); } }, index: { symbols: {} } })`);
        out.push((await s.run(`staticGet("/api/backtest", new URLSearchParams({ symbol: "SPY" }))`)).body.detail);
      }
      return out;
    """)
    assert u == ["Insufficient data: need at least 50 bars, received 1.", "fee_bps must be between 0 and 500", "bogus",
                 "Stop: level: 3"]


# ------------------------------------------------- Cost breakdown
CB = ('{ method: "Sequential breakdown", initial_capital: 10000, fee_bps: 7, slippage_bps: 3, gross_pnl: 310.4, '
      'fees: 140.25, slippage: 64.15, net_pnl: 106.0, gross_return_pct: 3.104, fees_pct: 1.4025, slippage_pct: 0.6415, '
      'net_return_pct: 1.06 }')


@needs_node
def test_cost_rows_say_gross_fees_slippage_and_net():
    rows = run_js(f"costRows({CB})")
    assert rows == [["Gross, without costs", "+310.40", "+3.10", "pos"], ["Commissions (7 bps)", "-140.25", "-1.40", "neg"],
                    ["Slippage (3 bps)", "-64.15", "-0.64", "neg"], ["Net", "+106.00", "+1.06", "pos"]]
    # Without slippage the line stays, at zero and without color; a response without the breakdown (older API) has none.
    zero = run_js(f"costRows({{ ...{CB}, slippage: 0, slippage_pct: 0 }})[2]")
    assert zero == ["Slippage (3 bps)", "0.00", "0.00", ""]
    assert run_js(f'[costRows(null), costRows({{}}), costRows({{ ...{CB}, fees: null }}), costRows({{ ...{CB}, net_pnl: "1" }})]') == [None] * 4


def test_page_shows_the_net_return_and_the_cost_detail_on_request(page):
    first, opened, kept, old_api = page(f"""
      const p = await loaded();
      const cb = {CB};
      const look = () => ({{ ...p.bt(), more: {{ text: p.el("bt-costs-more").textContent, hidden: p.el("bt-costs-more").hidden,
        expanded: p.el("bt-costs-more").getAttribute("aria-expanded") }},
        detail: {{ hidden: p.el("bt-costs-detail").hidden, html: p.el("bt-costs-detail").innerHTML }} }});
      await p.backtested(BT({{}}, {{ costs_breakdown: cb }}));
      const first = look();
      p.el("bt-costs-more").click();
      const opened = look();
      p.run("backtest()"); await p.settle();
      await p.backtested(BT({{}}, {{ costs_breakdown: cb }}));
      const kept = look();
      p.run("backtest()"); await p.settle();
      await p.backtested(BT());
      return [first, opened, kept, look()];
    """)
    # Net return highlighted, with the gross below; the detail is closed until it is asked for.
    assert tiles(first)["Return %"] == ["1.06", "net of costs · gross +3.10%"]
    assert first["more"] == {"text": "Show cost detail", "hidden": False, "expanded": "false"} and first["detail"]["hidden"]
    assert opened["more"] == {"text": "Hide cost detail", "hidden": False, "expanded": "true"}
    assert not opened["detail"]["hidden"]
    cells = [text_of(c).strip() for c in re.findall(r"<td[^>]*>.*?</td>", opened["detail"]["html"])]
    assert cells == ["Gross, without costs", "+310.40", "+3.10%", "Commissions (7 bps)", "-140.25", "-1.40%",
                     "Slippage (3 bps)", "-64.15", "-0.64%", "Net", "+106.00", "+1.06%"]
    assert "10,000.00" in opened["detail"]["html"] and "Sequential breakdown" in opened["detail"]["html"]
    assert '<tr class="net">' in opened["detail"]["html"]
    assert kept["more"]["expanded"] == "true" and not kept["detail"]["hidden"], "open, it stays open for the next backtest"
    # Response without costs_breakdown: no button, no box, the return does not say «net».
    assert old_api["more"]["hidden"] and old_api["detail"]["hidden"] and tiles(old_api)["Return %"] == ["1.06", ""]
    assert re.search(r'<button id="bt-costs-more"[^>]*aria-controls="bt-costs-detail"', HTML)


# ------------------------------------------- Sortable trades table
TRIPS_JS = """[
  { entry_time: "2025-01-02", exit_time: "2025-01-09", bars: 5, net_pct: 2.5, pnl: 250, fees: 9.8, status: "closed", exit_reason: "signal" },
  { entry_time: "2025-02-03", exit_time: "2025-02-20", bars: 13, net_pct: -4.1, pnl: -410, fees: 9.1, status: "closed", exit_reason: "stop_loss" },
  { entry_time: "2025-03-03", exit_time: "2025-03-04", bars: 1, net_pct: null, pnl: null, fees: 9.5, status: "closed", exit_reason: "take_profit" },
  { entry_time: "2025-04-01", exit_time: "2025-05-30", bars: 40, net_pct: 7.0, pnl: 700, fees: 10.2, status: "open", exit_reason: null } ]"""


@needs_node
def test_sort_trips_orders_by_any_column_with_missing_values_last():
    got = run_js(f"""(() => {{ const t = {TRIPS_JS};
      return [sortTrips(t, "entry_time", "desc"), sortTrips(t, "entry_time", "asc"), sortTrips(t, "net_pct", "desc"),
              sortTrips(t, "net_pct", "asc"), sortTrips(t, "pnl", "desc"), sortTrips(t, "exit_time", "desc"),
              sortTrips(t, "exit_reason", "asc"), sortTrips(t, "status", "asc"), sortTrips(t, "bars", "asc"),
              sortTrips([], "pnl", "asc"), sortTrips([null, {{}}], "pnl", "asc"),
              sortText("entry_time", "desc"), sortText("net_pct", "asc"), sortText("exit_reason", "asc"), sortText("pnl", "desc")]; }})()""")
    assert got[:11] == [[3, 2, 1, 0], [0, 1, 2, 3], [3, 0, 1, 2], [1, 0, 3, 2], [3, 0, 1, 2],
                        # The open trade has no exit, nor a reason: at the bottom, in both directions.
                        [2, 1, 0, 3], [0, 1, 2, 3],   # signal, stop loss, take profit (reason texts), open
                        [2, 1, 0, 3],                 # «open» before «closed»; on a tie the most recent
                        [2, 0, 1, 3], [], [1, 0]]
    assert got[11:] == ["Sorted by entry, most recent first.", "Sorted by net %, lowest first.",
                        "Sorted by reason, A to Z.", "Sorted by P&L, highest first."]


def test_page_trade_table_sorts_from_the_headers(page):
    first, by_pnl, flipped, by_reason, kept = page(f"""
      const p = await loaded();
      const body = BT({{}}, {{ round_trips: {TRIPS_JS} }});
      const look = () => ({{ ...p.bt(), sort: {{ text: p.el("trades-sort").textContent, hidden: p.el("trades-sort").hidden }} }});
      await p.backtested(body);
      const first = look();
      // A click on the header reaches the box (delegated) with the button as target.
      const press = (key) => p.el("trades").listeners.click.forEach(f => f({{ target: {{ closest: (sel) =>
        sel === "button[data-sort]" ? {{ dataset: {{ sort: key }} }} : null }} }}));
      press("pnl"); const by_pnl = look();
      press("pnl"); const flipped = look();
      press("exit_reason"); const by_reason = look();
      p.run("backtest()"); await p.settle();
      await p.backtested(body);
      return [first, by_pnl, flipped, by_reason, look()];
    """)
    entries = lambda v: [cells(r)[0] for r in trade_rows(v)]
    head = lambda v: re.findall(r'<th scope="col"( aria-sort="\w+")?><button type="button" class="sort" data-sort="(\w+)">(.*?)</button></th>',
                                v["trades"]["html"])
    # On opening as before: most recent first, with aria-sort on the entry and the usual headers.
    assert entries(first) == ["2025-04-01", "2025-03-03", "2025-02-03", "2025-01-02"]
    assert [h[2] for h in head(first)] == ["Entry", "Exit", "Bars", "Net %", "P&amp;L", "Commissions", "Status", "Reason"]
    assert [h[0] for h in head(first)] == [' aria-sort="descending"'] + [""] * 7
    assert first["sort"] == {"text": "Sorted by entry, most recent first. The headers sort the table.", "hidden": False}
    # P&L: highest first, the trade without P&L at the bottom; again: lowest first, always with the empty one at the bottom.
    assert entries(by_pnl) == ["2025-04-01", "2025-01-02", "2025-02-03", "2025-03-03"]
    assert dict((h[1], h[0]) for h in head(by_pnl))["pnl"] == ' aria-sort="descending"'
    assert dict((h[1], h[0]) for h in head(by_pnl))["entry_time"] == ""
    assert entries(flipped) == ["2025-02-03", "2025-01-02", "2025-04-01", "2025-03-03"]
    assert dict((h[1], h[0]) for h in head(flipped))["pnl"] == ' aria-sort="ascending"'
    assert flipped["sort"]["text"].startswith("Sorted by P&L, lowest first.")
    # A text starts from A: signal, stop loss, take profit; the open trade (without a reason) at the bottom.
    assert [cells(r)[7] for r in trade_rows(by_reason)] == ["signal", "stop loss", "take profit", "—"]
    # The chosen order stays for the next backtest.
    assert entries(kept) == entries(by_reason)
    assert 'aria-sort="ascending"' in kept["trades"]["html"]


def test_trade_sort_buttons_are_real_buttons_and_keep_the_header_text():
    body = function_body("drawTrades")
    assert '<button type="button" class="sort" data-sort=' in body and "aria-sort" in body
    # The arrow is drawn by the CSS: the header text (which the browser tests read) does not change.
    assert re.search(r'th\[aria-sort="ascending"\] button\.sort::after \{ content:" ▲"; \}', HTML)
    assert re.search(r"table\.trades th button\.sort:focus-visible \{ outline:2px", HTML)
    assert "again.focus()" in function_body("sortTrades")
    assert re.search(r'<div class="bt-note" id="trades-sort" hidden></div>', HTML)


def test_trade_table_cut_follows_the_chosen_order(page):
    u = page("""
      const p = await loaded();
      const trips = Array.from({ length: 14 }, (_, i) => TRIP({ entry_time: "2025-01-" + String(i + 1).padStart(2, "0"), pnl: i % 2 ? i : -i }));
      await p.backtested(BT({}, { round_trips: trips }));
      p.run('sortTrades("pnl")');
      p.el("trades-more").click();
      return p.bt();
    """)
    assert u["trades-more"]["text"] == "Show only the first 10 rows"
    assert [cells(r)[4] for r in trade_rows(u)][:3] == ["+13.00", "+11.00", "+9.00"]


# ------------------------------------------- Monthly returns
MONTHS_JS = """[{ month: "2024-11", return_pct: 1.5, benchmark_pct: -2 }, { month: "2024-12", return_pct: -0.004, benchmark_pct: 3 },
  { month: "2025-01", return_pct: 10, benchmark_pct: 10 }, { month: "2025-03", return_pct: -10, benchmark_pct: null }]"""


@needs_node
def test_monthly_grid_puts_each_month_under_its_year():
    g = run_js(f"monthlyGrid({MONTHS_JS})")
    assert [y["year"] for y in g] == [2024, 2025]
    assert g[0]["strat"][:10] == [None] * 10 and g[0]["strat"][10:] == [{"text": "+1.50", "cls": "pos"}, {"text": "0.00", "cls": ""}]
    assert g[0]["bench"][10:] == [{"text": "-2.00", "cls": "neg"}, {"text": "+3.00", "cls": "pos"}]
    # Year = compound of the months with bars: (1 + 0.10) × (1 − 0.10) − 1 = −1%. February without bars stays empty.
    assert g[1]["strat"][1] is None and g[1]["total"] == {"text": "-1.00", "cls": "neg"}
    assert g[0]["total"]["text"] == "+1.50" and g[0]["benchTotal"]["text"] == "+0.94"
    # A Buy & Hold month without a number: the Buy & Hold year cannot be compounded.
    assert g[1]["bench"][2] == {"text": "—", "cls": ""} and g[1]["benchTotal"] == {"text": "—", "cls": ""}
    assert run_js('[monthlyGrid(undefined), monthlyGrid(null), monthlyGrid([]), monthlyGrid([{ month: "2025-13" }, { month: 3 }])]') == \
        [None, None, [], []]


def test_page_shows_the_monthly_returns_table(page):
    u, old_api, empty = page(f"""
      const p = await loaded();
      const look = () => ({{ html: p.el("monthly").innerHTML, text: p.el("monthly").textContent,
        hidden: ["monthly-title", "monthly-note", "monthly"].map(id => p.el(id).hidden) }});
      await p.backtested(BT({{}}, {{ monthly_returns: {MONTHS_JS} }}));
      const u = look();
      p.run("backtest()"); await p.settle();
      await p.backtested(BT());
      const old = look();
      p.run("backtest()"); await p.settle();
      await p.backtested(BT({{}}, {{ monthly_returns: [] }}));
      return [u, old, look()];
    """)
    assert u["hidden"] == [False, False, False]
    heads = [text_of(h).strip() for h in re.findall(r"<th[^>]*>.*?</th>", re.search(r"<thead>.*?</thead>", u["html"]).group(0))]
    assert heads == ["Year", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Year %"]
    rows = re.findall(r"<tr[^>]*>.*?</tr>", re.search(r"<tbody>.*?</tbody>", u["html"]).group(0))
    assert len(rows) == 4 and 'class="bench"' in rows[1] and 'class="bench"' in rows[3]
    first = [text_of(c).strip() for c in re.findall(r"<t[hd][^>]*>.*?</t[hd]>", rows[0])]
    assert first == ["2024"] + ["·"] * 10 + ["+1.50", "0.00", "+1.50"]
    assert '<td class="neg year">-1.00</td>' in rows[2] and '<th scope="row">B&amp;H</th>' in rows[1]
    assert old_api["hidden"] == [True, True, True], "an API without monthly_returns does not show the section"
    assert empty["hidden"] == [False, False, False] and empty["text"] == "No months in the period."
    assert re.search(r'<div id="monthly" class="scroll" tabindex="0" role="region" aria-labelledby="monthly-title" hidden>', HTML)


# ------------------------------------------- Relay: merge reviews
def test_page_waking_badge_only_while_render_may_be_asleep(page):
    # Merge review: «Waking Render…» flashed on every refresh. Now only until Render has
    # answered, or after 15 minutes without answers (Render Free goes to sleep after 15 minutes without requests).
    u = page(VM_DOWN + f"""
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps(STANDBY)} }}));
      await p.respond("render.test/api/logs", 200, LOGS());
      const badge = () => p.el("server").textContent;
      p.advance(10); await p.tick();
      const awake = badge(), opened = p.open("render.test/api/status").length;
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps(STANDBY)} }}));
      await p.respond("render.test/api/logs", 200, LOGS());
      p.advance(16 * 60); await p.tick();
      if (p.open("vm.test/health").length) await p.fail("vm.test/health");   // after 5 minutes: the VM is retried
      const asleep = badge();
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps(STANDBY)} }}));
      await p.respond("render.test/api/logs", 200, LOGS());
      return {{ waking, awake, opened, asleep, after: badge() }};
    """)
    assert u["waking"].startswith("Waking Render"), "first answer from Render: the badge says so"
    assert u["opened"] == 1 and u["awake"] == "Backup server (Render): the VM does not respond", u
    assert u["asleep"].startswith("Waking Render"), "after 15 minutes without answers Render may sleep again"
    assert u["after"] == "Backup server (Render): the VM does not respond"


def test_page_run_once_is_off_on_a_waiting_reserve(page):
    # Merge review: on the waiting backup server a cycle would place orders on Render's account while
    # the bot is on the VM (the API answers 409). The button stays reachable (aria-disabled) and the line says why.
    waiting, pressed, active, vm = page(VM_DOWN + f"""
      const look = () => ({{ disabled: p.el("ctl-run-once").getAttribute("aria-disabled"),
        described: p.el("ctl-run-once").getAttribute("aria-describedby"), note: p.el("ctl-run-once-note").textContent,
        noteHidden: p.el("ctl-run-once-note").hidden, msg: p.el("msg").textContent,
        sent: p.calls.filter(c => c.url.includes("/api/bot/")).length }});
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps({**STANDBY, "active": False})} }}));
      await p.respond("render.test/api/logs", 200, LOGS());
      const waiting = look();
      p.run('control("run-once")'); await p.settle();
      const pressed = look();
      p.advance(10); await p.tick();
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps(STANDBY)} }}));
      await p.respond("render.test/api/logs", 200, LOGS());
      const active = look();
      p.run("useServer(0)"); p.advance(10); await p.tick();
      await p.respond("vm.test/api/status", 200, STATUS());
      return [waiting, pressed, active, look()];
    """)
    assert waiting["disabled"] == "true" and waiting["described"] == "ctl-run-once-note" and not waiting["noteHidden"]
    assert waiting["note"].startswith("“Run a cycle” is off on this backup server")
    assert pressed["sent"] == 0 and pressed["msg"] == waiting["note"], "pressed all the same: no request, the reason"
    # The relay has taken over the bot (VM down): the cycle can run on Render. Back on the VM, no standby.
    assert active["disabled"] is None and active["noteHidden"] and active["described"] is None
    assert vm["disabled"] is None and vm["noteHidden"]
    assert re.search(r'<div class="bt-note" id="ctl-run-once-note" hidden></div>', HTML)


def test_page_run_once_stays_off_after_another_command_on_a_waiting_reserve(page):
    u = page(VM_DOWN + f"""
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps({**STANDBY, "active": False})} }}));
      await p.respond("render.test/api/logs", 200, LOGS());
      p.run('setControlBusy("run-once", true)'); p.run('setControlBusy("run-once", false)');
      return p.el("ctl-run-once").getAttribute("aria-disabled");
    """)
    assert u == "true"


def test_page_overall_limit_aborts_without_health_check_or_server_change(page):
    # signal.aborted branch of apiFetch: with several servers, if the overall limit of request() expires (not the
    # attempt time) the request ends there, without asking /health and without switching to Render.
    u = page(TWO + """
      const p = makePage({ apis: APIS });
      await p.settle();
      await p.respond("vm.test/api/status", 200, STATUS()); await p.respond("vm.test/api/logs", 200, LOGS());
      const got = p.run('apiGet("/api/logs", new URLSearchParams({ limit: 5 }), 15000).then(r => ({ ok: r }), e => ({ kind: e.kind, msg: e.message }))');
      await p.settle();
      const overall = p.run("overallMs(15000)");
      await p.fireTimersOf(overall);
      return { r: await got, overall, health: p.sentTo("vm.test/health"), render: p.sentTo("render.test"), idx: p.run("apiIdx"),
               aborted: p.calls.filter(c => c.url.includes("vm.test/api/logs?limit=5")).map(c => c.done) };
    """)
    assert u["overall"] == 15000 + 2 * 12000 + 150000
    assert u["r"] == {"kind": "timeout", "msg": f"no response within {u['overall'] // 1000} seconds"}
    assert u["health"] == 0 and u["render"] == 0 and u["idx"] == 0 and u["aborted"] == [True]


# ------------------------------------------- Server JSON shapes in the page
@needs_node
def test_standby_text_with_the_round_five_keys():
    got = run_js("""[
      standbyText({ active: false, primary_ok: false, take_in_seconds: 95 }),
      standbyText({ active: false, primary_ok: false, take_in_seconds: 20 }),
      standbyText({ active: false, primary_ok: false, take_in_seconds: null }),
      standbyText({ active: true, primary_ok: false, manual_stop: true }),
      standbyText({ active: false, primary_ok: true, gate_skips: 3, last_gate_at: "2026-12-04T10:00:00" }),
      standbyText({ active: false, primary_ok: true, gate_skips: 0, last_gate_at: null, manual_stop: false })]""")
    assert got == [
        "backup waiting: the VM does not respond, the bot starts here in about 2 minutes",
        "backup waiting: the VM does not respond, the bot starts here in about 1 minute",
        "backup waiting: the VM does not respond, the bot starts here after a few minutes",
        "bot on this backup server: the VM does not respond; stopped by hand: the relay does not restart it until you press Start or the VM comes back",
        "backup waiting: the bot is on the VM; orders not sent because the VM was responding: 3 (last probe 2026-12-04 10:00)",
        "backup waiting: the bot is on the VM"]


@needs_node
def test_quality_and_warmup_texts():
    got = run_js("""[
      qualityText({ ok: true, bars: 504, errors: [], warnings: [] }),
      qualityText({ ok: false, bars: 50, errors: ["1 candles with high < low (first: 2025-01-02)"], warnings: ["2 gaps in the series"] }),
      qualityText({ ok: true, bars: 50, errors: [], warnings: ["3 candles with volume 0"] }),
      qualityText(null), qualityText("x"),
      warmupText({ indicators: { sma_short: { nan_bars: 9, first_valid: 9, first_valid_time: "2025-01-14" },
                                 sma_long: { nan_bars: 29, first_valid: 29, first_valid_time: "2025-02-11" } }, ready_bar: 29 }),
      warmupText({ indicators: { rsi: { nan_bars: 60, first_valid: null, first_valid_time: null } }, ready_bar: null }),
      warmupText({ indicators: {}, ready_bar: 0 }), warmupText(undefined)]""")
    assert got == ["no problems over 504 candles",
                   "errors: 1 candles with high < low (first: 2025-01-02) · warnings: 2 gaps in the series (wrong data)",
                   "warnings: 3 candles with volume 0", None, None,
                   "Short SMA: from 2025-01-14 (9 empty bars) · Long SMA: from 2025-02-11 (29 empty bars)",
                   "RSI: never defined; not all indicators are ever ready", "no indicator to compute", None]


@needs_node
def test_grid_and_symbol_checks_follow_the_api_limits():
    got = run_js("""[checkGrid("5, 10,20", "50,100"), checkGrid("5,x", "50"), checkGrid("5", "1"), checkGrid("5,5", "50"),
      checkGrid("60", "50"), checkGrid(Array.from({ length: 21 }, (_, i) => i + 1).join(","), Array.from({ length: 20 }, (_, i) => i + 30).join(",")),
      checkSymbols(" spy, QQQ "), checkSymbols(""), checkSymbols("SPY,,QQQ"), checkSymbols("A,B,C,D,E,F,G"), checkSymbols("SPY,spy"),
      checkSymbols("X".repeat(21))]""")
    assert got[0] == {"value": {"short_windows": "5,10,20", "long_windows": "50,100"}}
    assert got[1]["field"] == "grid-short" and "whole numbers" in got[1]["error"]
    assert got[2]["field"] == "grid-long" and "between 2 and 500" in got[2]["error"]
    assert "repetitions" in got[3]["error"] and "at least one pair" in got[4]["error"]
    assert "420 pairs, at most 400" in got[5]["error"]
    assert got[6] == {"value": "spy,QQQ"}
    assert all("error" in g for g in got[7:]), got[7:]


@needs_node
def test_heat_colors_equity_view_and_equity_csv():
    got = run_js("""[heatColor(1, 0, 1), heatColor(0, 0, 1), heatColor(0.5, 0, 1), heatColor(null, 0, 1), heatColor(3, 3, 3),
      equityView([{ timestamp: "a", price: 100, equity: 10000 }, { timestamp: "b", price: null, equity: 1 },
                  { timestamp: "c", price: 110, equity: 10500, order_reason: "risk_stop_loss" }], 9000),
      equityView([], 1), parseEquityCsv('timestamp,price,cash,equity,position,action,data_source,orders_blocked,order_reason\\n' +
        '2026-12-01T10:00:00,100.5,10000,10000,0,HOLD,yahoo,False,\\n2026-12-01T11:00:00,"101,5",0,10100,9.9,BUY,yahoo,True,"x ""b"" y"\\n'),
      sparkPoints([[1, 2], [2, 3]], 100, 20)]""")
    assert got[:5] == ["background:rgba(34,197,94,0.45)", "background:rgba(239,68,68,0.45)", "", "", ""]
    v = got[5]
    assert {k: v[k] for k in ("rows", "from", "to", "first", "last", "orders")} == \
        {"rows": 2, "from": "a", "to": "c", "first": 10000, "last": 10500, "orders": 1}
    assert v["bh"] == [10000, 11000] and abs(v["botPct"] - 5) < 1e-9 and abs(v["bhPct"] - 10) < 1e-9
    assert abs(v["capitalPct"] - (10500 / 9000 - 1) * 100) < 1e-9 and got[6] is None
    rows = got[7]
    assert rows[0] == {"timestamp": "2026-12-01T10:00:00", "price": 100.5, "cash": 10000, "equity": 10000, "position": 0,
                       "action": "HOLD", "data_source": "yahoo", "orders_blocked": False, "order_reason": None}
    assert rows[1]["price"] is None and rows[1]["orders_blocked"] is True and rows[1]["order_reason"] == 'x "b" y'
    assert got[8] == ["0,16 100,10", "0,10 100,4"]


def test_page_assumptions_show_candle_quality_and_warmup(page):
    u = page(f"""
      const p = await loaded();
      const a = {{ ...{json.dumps(ASSUMPTIONS)}, candle_quality: {{ ok: true, bars: 504, errors: [], warnings: ["2 gaps in the series"] }} }};
      return p.backtested(BT({{}}, {{ assumptions: a, warmup: {{ indicators: {{ sma_short: {{ nan_bars: 19, first_valid: 19,
        first_valid_time: "2025-01-22" }} }}, ready_bar: 19 }} }}));
    """)
    rows = dict(re.findall(r'<span data-field="([\w_]+)">(.*?)</span>', u["bt-assumptions-body"]["html"]))
    assert rows["candle_quality"] == "warnings: 2 gaps in the series"
    assert rows["warmup"] == "Short SMA: from 2025-01-22 (19 empty bars)"
    assert list(rows)[-2:] == ["candle_quality", "warmup"]


def test_page_bot_status_shows_the_candle_quality_and_the_gate(page):
    u = page("""
      const p = await loaded({}, STATUS({ data: { quality: { ok: false, bars: 120, errors: ["1 candles with high < low"], warnings: [] } } }));
      return p.look().status;
    """)
    assert "Candle qualityerrors: 1 candles with high < low (wrong data)" in html.unescape(u)


def test_page_bot_status_shows_the_alpaca_source(page):
    # The source «alpaca-iex» comes from the status and the page writes it as it is (no new key).
    u = page("""
      const p = await loaded({}, STATUS({ data_source: "alpaca", last_data_source_used: "alpaca-iex" }));
      return p.look().status;
    """)
    assert "Data sourcealpaca (last: alpaca-iex)" in html.unescape(u)


GRID = {"metric": "sharpe", "metric_key": "sharpe_ratio", "short_windows": [5, 10, 60], "long_windows": [50, 100],
        "cells_count": 5, "evaluated_count": 5,
        "cells": [{"short_window": 5, "long_window": 50, "total_return_pct": 3.1, "cagr_pct": 1.5, "sharpe_ratio": 0.2,
                   "max_drawdown_pct": -9.0, "num_trades": 12, "value": 0.2},
                  {"short_window": 5, "long_window": 100, "total_return_pct": 8.0, "cagr_pct": 4.0, "sharpe_ratio": 0.9,
                   "max_drawdown_pct": -7.0, "num_trades": 6, "value": 0.9},
                  {"short_window": 10, "long_window": 50, "total_return_pct": -2.0, "cagr_pct": -1.0, "sharpe_ratio": -0.1,
                   "max_drawdown_pct": -12.0, "num_trades": 10, "value": -0.1},
                  {"short_window": 10, "long_window": 100, "total_return_pct": 1.0, "cagr_pct": 0.5, "sharpe_ratio": 0.1,
                   "max_drawdown_pct": -8.0, "num_trades": 4, "value": 0.1},
                  {"short_window": 60, "long_window": 100, "total_return_pct": None, "cagr_pct": None, "sharpe_ratio": None,
                   "max_drawdown_pct": None, "num_trades": None, "value": None}],
        "best": {"short_window": 5, "long_window": 100, "value": 0.9}, "start": "2025-03-03", "end": "2026-11-27", "bars": 400,
        "bars_per_year": 252, "buy_and_hold": {"total_return_pct": 13.96, "cagr_pct": 7.0, "annual_volatility_pct": 15.0,
                                               "sharpe_ratio": 0.55, "max_drawdown_pct": -20.5},
        "params": {}, "note": 'in-sample choice: verify it in "Training and test"', "symbol": "SPY", "interval": "1d",
        "period": "2y", "data_source": "mock"}
MULTI = {"symbols": ["SPY", "XXX"], "failed_count": 1, "params": {}, "interval": "1d", "period": "2y",
         "note": "simple average of the successful rows: the average is not a portfolio",
         "rows": [{"symbol": "SPY", "data_source": "mock", "error": None, "total_return_pct": 1.06, "sharpe_ratio": 0.112,
                   "max_drawdown_pct": -14.48, "num_trades": 9, "win_rate_pct": 25.0,
                   "buy_and_hold": {"total_return_pct": 13.96}, "excess_return_pct": -12.9},
                  {"symbol": "XXX", "data_source": None, "error": "Insufficient data <b>", "total_return_pct": None,
                   "buy_and_hold": None, "excess_return_pct": None}],
         "average": {"symbol": "average", "count": 1, "total_return_pct": 1.06, "sharpe_ratio": 0.112, "max_drawdown_pct": -14.48,
                     "num_trades": 9.0, "win_rate_pct": 25.0, "buy_and_hold": {"total_return_pct": 13.96}, "excess_return_pct": -12.9}}


def test_page_grid_study_draws_a_heat_map(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      p.el("grid-short").value = "5,10,60"; p.el("grid-long").value = "50,100"; p.el("grid-metric").value = "sharpe";
      open("study-grid"); await p.settle();
      const q = p.query("/api/backtest/grid");
      await p.respond("/api/backtest/grid", 200, {json.dumps(GRID)});
      const html = p.el("study-grid-body").innerHTML;
      // Wrong value: no request, the field marked.
      p.el("grid-long").value = "50,50"; p.change("grid-long", "50,50"); await p.settle();
      return {{ q, html, sent: p.sentTo("/api/backtest/grid"), invalid: p.el("grid-long").getAttribute("aria-invalid"),
               error: p.el("study-grid-body").textContent }};
    """)
    assert u["q"] == {**FIRST_QUERY, "short_windows": "5,10,60", "long_windows": "50,100", "metric": "sharpe"}
    h = u["html"]
    assert '<td class="cell best" style="background:rgba(34,197,94,0.45)" title="SMA 5/100: return +8.00%, Sharpe 0.900, max DD -7.00%, 6 orders">★ 0.900</td>' in h
    assert 'style="background:rgba(239,68,68,0.45)"' in h and "-0.100" in h
    assert '<td class="cell" title="SMA 60/100: insufficient data for the long SMA">—</td>' in h, "cell without data: dash, without color"
    assert h.count('title="short not smaller than long">·</td>') == 1     # 60/50
    t = text_of(h)
    assert "Best: ★ SMA 5/100 (0.900)" in t and "Buy &amp; Hold over the same period: 0.550" in t
    assert "in-sample" in t and "In-sample choice: verify it in &quot;Training and test&quot;." in t
    assert u["sent"] == 1 and u["invalid"] == "true" and "Long SMAs: no repetitions." in u["error"]


def test_page_multi_study_has_one_row_per_symbol_and_the_average(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.el("multi-symbols").value = "SPY, XXX";
      p.el("study-multi").open = true; p.el("study-multi").listeners.toggle.forEach(f => f({{}})); await p.settle();
      const q = p.query("/api/backtest/multi");
      await p.respond("/api/backtest/multi", 200, {json.dumps(MULTI)});
      return {{ q, html: p.el("study-multi-body").innerHTML }};
    """)
    assert u["q"] == {**FIRST_QUERY, "symbols": "SPY,XXX"}
    rows = re.findall(r"<tr[^>]*>.*?</tr>", re.search(r"<tbody>.*?</tbody>", u["html"]).group(0))
    assert [text_of(c).strip() for c in re.findall(r"<t[hd][^>]*>.*?</t[hd]>", rows[0])] == \
        ["SPY", "mock", "+1.06", "+13.96", "-12.90", "0.112", "-14.48", "9", "25.00"]
    assert "Error: Insufficient data &lt;b&gt;" in rows[1] and "<b>" not in rows[1]
    assert 'class="chosen"' in rows[2] and "average (1)" in rows[2] and "9.00" in rows[2]
    assert "1 failed." in text_of(u["html"])


def test_page_multi_marks_the_rows_on_simulated_data(page):
    body = {**MULTI, "mock_count": 1, "rows": [{**MULTI["rows"][0], "data_warning": True},
                                               {**MULTI["rows"][0], "symbol": "QQQ", "data_source": "snapshot", "data_warning": False}],
            "average": {**MULTI["average"], "mock_excluded": 1}}
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.el("study-multi").open = true; p.el("study-multi").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/multi", 200, {json.dumps(body)});
      return p.el("study-multi-body").innerHTML;
    """)
    rows = re.findall(r"<tr[^>]*>.*?</tr>", re.search(r"<tbody>.*?</tbody>", u).group(0))
    assert '<span class="badge danger">simulated data</span>' in rows[0] and "simulated data" not in rows[1]
    assert "average (1; 1 simulated excluded)" in rows[2] and "1 on simulated data, not market data." in text_of(u)


def test_page_static_multi_loads_one_snapshot_per_symbol(page):
    u = page("""
      const s = makePage({ staticSite: true }); await s.settle();
      s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
        api: { snapshot_name: (sym) => sym + ".csv" },
        studies: { multi_symbols: (params) => params.symbols.split(",").map(x => x.trim().toUpperCase()),
                   multi: (params, texts) => ({ seen: texts, rows: Object.keys(texts).map(k => ({ symbol: k, data_source: texts[k] ? "snapshot" : "mock" })) }) },
        index: { symbols: { SPY: { file: "SPY.csv", last: "2026-12-03" } } } })`);
      const got = s.run('staticGet("/api/backtest/multi", new URLSearchParams({ symbol: "SPY", symbols: "spy,QQQ" }))');
      await s.settle();
      const call = s.calls.find(c => c.url.includes("data/SPY.csv"));
      if (call) { call.done = true; call.resolve({ ok: true, status: 200, text: async () => "csv of SPY" }); }
      await s.settle();
      return await got;
    """)
    assert u["status"] == 200, u
    assert u["body"]["seen"] == {"SPY": "csv of SPY", "QQQ": None}, "one snapshot per symbol; without a snapshot null (mock series)"
    assert u["body"]["rows"] == [{"symbol": "SPY", "data_source": "snapshot", "data_as_of": "2026-12-03"},
                                 {"symbol": "QQQ", "data_source": "mock"}]


GAP_ROWS = [{"threshold": 2, "direction": "down", "events": 12, "positive_pct": 58.33, "mean_pct": 0.41, "median_pct": 0.3,
             "worst_pct": -2.5, "mean_ci95_pct": [-0.1, 0.92], "excess_mean_pct": 0.5, "sample_warning": True},
            {"threshold": 2, "direction": "up", "events": 40, "positive_pct": 45.0, "mean_pct": -0.25, "median_pct": -0.1,
             "worst_pct": -3.0, "mean_ci95_pct": None, "excess_mean_pct": -0.2, "sample_warning": False}]
GAP_BASE = {"days": 250, "positive_pct": 51.2, "mean_pct": 0.05, "median_pct": 0.04}
GAP = {"symbols": ["SPY", "XXX"], "thresholds": [2, 4, 6], "fee_bps": 5.0, "slippage_bps": 0.0, "failed_count": 1, "mock_count": 1,
       "interval": "1d", "period": "2y", "note": "numbers to verify, not to use; fixed thresholds",
       "rows": [{"symbol": "SPY", "data_source": "mock", "data_warning": True, "error": None, "days": 250, "start": "2025-01-02",
                 "end": "2025-12-31", "baseline": GAP_BASE, "rows": GAP_ROWS, "events": []},
                {"symbol": "XXX", "data_source": None, "data_warning": None, "error": "Insufficient data <b>", "days": None,
                 "start": None, "end": None, "baseline": None, "rows": None, "events": None}],
        "pooled": {"count": 1, "mock_excluded": 0, "thresholds": [2, 4, 6], "fee_bps": 5.0, "slippage_bps": 0.0, "days": 250,
                   "baseline": GAP_BASE, "rows": GAP_ROWS, "note": "x"}}


def test_gap_study_box_is_in_the_page_once_and_has_no_job_kind():
    for element_id in ("study-gap", "study-gap-summary", "study-gap-body", "study-gap-lock", "gap-symbols"):
        assert HTML.count(f'id="{element_id}"') == 1, element_id
    assert re.search(r'const JOB_KINDS = \{[^}]*\}', HTML).group(0).count("gap") == 0
    assert HTML.index('id="study-multi"') < HTML.index('id="study-gap"')


@needs_node
def test_page_gap_study_shows_the_tables_the_small_sample_warning_and_the_note(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.el("gap-symbols").value = "spy, XXX";
      p.el("study-gap").open = true; p.el("study-gap").listeners.toggle.forEach(f => f({{}})); await p.settle();
      const q = p.query("/api/backtest/gap-study");
      await p.respond("/api/backtest/gap-study", 200, {json.dumps(GAP)});
      return {{ q, html: p.el("study-gap-body").innerHTML, summary: p.el("study-gap-summary").attrs["aria-disabled"] || null }};
    """)
    assert u["q"] == {**FIRST_QUERY, "symbols": "spy,XXX"} and u["summary"] is None
    h, t = u["html"], text_of(u["html"])
    assert "All together (1 symbol)" in t and "SPY" in t and "Error: Insufficient data &lt;b&gt;" in h and "<b>" not in h
    assert '<span class="badge warn">small sample</span>' in h and "With fewer than 30 events" in t
    assert "Numbers to verify, not to use; fixed thresholds." in t
    assert "Outcome = open" in t and "±2%" in t and "58.33" in t and "-0.10 … +0.92" in t
    assert "1 failed." in t and "1 on simulated data, not market data." in t
    assert '<span class="badge danger">simulated data</span>' in h


@needs_node
def test_page_gap_study_without_symbols_asks_for_the_backtest_symbol_and_never_uses_a_job(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      await openBox(p, "study-gap");
      const q = p.query("/api/backtest/gap-study");
      const jobs = p.sentTo("/api/jobs/stats") + p.sentTo("/api/jobs?");     // not even the jobs status request
      const bad = (p.el("gap-symbols").value = "A,A", p.change("gap-symbols", "A,A"), await p.settle(), p.el("study-gap-body").textContent);
      return {{ q, jobs, bad, invalid: p.el("gap-symbols").getAttribute("aria-invalid") }};
    """)
    assert u["q"] == FIRST_QUERY and u["jobs"] == 0
    assert "Symbols: no repetitions." in u["bad"] and u["invalid"] == "true"


@needs_node
def test_page_gap_study_is_not_locked_for_a_strategy_without_moving_averages(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => { p.el(id).open = true; (p.el(id).listeners.toggle || []).forEach(f => f({})); };
      """ + RSI_PICK + """
      p.el("bt-run").click(); await p.settle();
      await p.backtested(BT({ strategy: "rsi_macd_fuzzy", params: %s }));
      open("study-gap"); await p.settle();
      return { disabled: p.el("study-gap-summary").attrs["aria-disabled"] || null, lock: p.el("study-gap-lock").hidden,
               sent: p.sentTo("/api/backtest/gap-study"), q: p.query("/api/backtest/gap-study") };
    """ % json.dumps(RSI_PARAMS))
    assert u["disabled"] is None and u["lock"] is True and u["sent"] == 1 and u["q"]["strategy"] == "rsi_macd_fuzzy"


@needs_node
def test_page_static_gap_study_loads_the_snapshots_and_defaults_to_the_backtest_symbol(page):
    u = page("""
      const s = makePage({ staticSite: true }); await s.settle();
      s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
        api: { snapshot_name: (sym) => sym + ".csv" },
        studies: { gap_symbols: (params) => (params.symbols || params.symbol).split(",").map(x => x.trim().toUpperCase()),
                   gap_study: (params, texts) => ({ seen: texts, rows: Object.keys(texts).map(k => ({ symbol: k, data_source: texts[k] ? "snapshot" : "mock" })) }) },
        index: { symbols: { SPY: { file: "SPY.csv", last: "2026-12-03" } } } })`);
      const got = s.run('staticGet("/api/backtest/gap-study", new URLSearchParams({ symbol: "SPY", interval: "1d" }))');
      await s.settle();
      const call = s.calls.find(c => c.url.includes("data/SPY.csv"));
      if (call) { call.done = true; call.resolve({ ok: true, status: 200, text: async () => "csv of SPY" }); }
      await s.settle();
      return await got;
    """)
    assert u["status"] == 200, u
    assert u["body"]["seen"] == {"SPY": "csv of SPY"}
    assert u["body"]["rows"] == [{"symbol": "SPY", "data_source": "snapshot", "data_as_of": "2026-12-03"}]


def test_page_bot_equity_loads_only_when_opened_and_refreshes_while_open(page):
    u = page("""
      const p = await loaded();
      await p.tick(); await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      const closed = p.sentTo("/api/bot/equity");
      p.el("boteq-box").open = true; p.el("boteq-box").listeners.toggle.forEach(f => f({})); await p.settle();
      const q = p.query("/api/bot/equity");
      await p.respond("/api/bot/equity", 200, { symbol: "SPY", initial_capital: 10000, source: "memory", rows: [
        { timestamp: "2026-12-01T10:00:00", price: 100, equity: 10000, cash: 10000, position: 0, action: "HOLD" },
        { timestamp: "2026-12-01T11:00:00", price: 102, equity: 10100, cash: 0, position: 99, action: "BUY", order_reason: null }] });
      const html = p.el("boteq").innerHTML, note = p.el("boteq-note").textContent;
      await p.tick();
      // «/api/bot/equity?»: the trend also starts /api/bot/equity/monthly, which contains the same text.
      const again = p.sentTo("/api/bot/equity?");
      await p.respond("/api/bot/equity?", 500, {});
      return { closed, q, html, note, again, kept: p.el("boteq").innerHTML === html, after: p.el("boteq-note").textContent };
    """)
    assert u["closed"] == 0 and u["q"] == {"limit": "1000"} and u["again"] == 2
    t = text_of(u["html"])
    assert "Bot +1.00% (equity from 10,000.00 to 10,100.00)" in re.sub(r"\s+", " ", t).replace("Bot ", "Bot ")
    assert "Buy &amp; Hold +2.00%" in re.sub(r"\s+", " ", t) and "From the initial capital +1.00%" in re.sub(r"\s+", " ", t)
    assert '<svg viewBox="0 0 600 160"' in u["html"] and 'role="img" aria-label="2 cycles from 2026-12-01 10:00' in u["html"]
    assert "from the server memory" in u["note"]
    assert u["kept"] and u["after"].startswith("Equity curve not available (error 500). Data shown: the previous ones.")


def test_page_static_bot_equity_reads_the_csv(page):
    u = page("""
      const s = makePage({ staticSite: true }); await s.settle();
      const got = s.run('staticGet("/api/bot/equity", new URLSearchParams({ limit: 1 }))');
      await s.settle();
      const call = s.calls.find(c => c.url.includes("state/equity.csv"));
      call.done = true;
      call.resolve({ ok: true, status: 200, text: async () => "timestamp,price,equity\\n2026-12-01,100,10000\\n2026-12-02,101,10050\\n" });
      return got;
    """)
    assert u["status"] == 200 and u["body"]["source"] == "equity.csv"
    assert u["body"]["rows"] == [{"timestamp": "2026-12-02", "price": 101, "equity": 10050}]


def test_page_static_multi_never_builds_a_path_from_an_unchecked_symbol(page):
    # The symbols of studies.multi_symbols go through static_api.snapshot_name (which rejects «../X») before data/<SIM>.csv.
    u = page("""
      const s = makePage({ staticSite: true }); await s.settle();
      s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
        api: { snapshot_name: (sym) => { if (!/^[A-Z0-9^=.-]{1,20}$/.test(sym) || sym.includes("..")) throw new Error("Invalid symbol"); return sym + ".csv"; } },
        studies: { multi_symbols: (params) => params.symbols.split(",").map(x => x.trim().toUpperCase()),
                   multi: (params, texts) => ({ seen: texts, rows: [] }) },
        index: { symbols: { "../X": { file: "../X.csv", last: "2026-12-03" } } } })`);
      const got = await s.run('staticGet("/api/backtest/multi", new URLSearchParams({ symbol: "SPY", symbols: "../x,QQQ" }))');
      return { got, urls: s.calls.map(c => c.url) };
    """)
    assert u["got"]["body"]["seen"] == {"../X": None, "QQQ": None}
    assert not any("data/" in url for url in u["urls"]), u["urls"]
    snap = function_body("snapshotFor")
    assert snap.index("ctx.api.snapshot_name(symbol)") < snap.index('siteFile("data/" + name)')


# ------------------------------------- Cost breakdown only on request
def test_page_asks_for_the_cost_detail_only_when_the_button_is_pressed(page):
    u = page(f"""
      const p = await loaded();
      const cb = {CB};
      await p.backtested(BT({{}}, {{ costs_breakdown: null }}));
      const first = p.query("/api/backtest?");
      const before = {{ hidden: p.el("bt-costs-more").hidden, detail: p.el("bt-costs-detail").hidden, sent: p.sentTo("costs_breakdown=true") }};
      p.el("bt-costs-more").click(); await p.settle();
      const asked = p.query("costs_breakdown=true");
      const loading = p.el("bt-costs-detail").textContent;
      await p.respond("costs_breakdown=true", 200, BT({{}}, {{ costs_breakdown: cb }}));
      const html = p.el("bt-costs-detail").innerHTML, tile = p.el("metrics").innerHTML;
      // Open, the next backtest asks for the detail at once, in a single request.
      p.run("backtest()"); await p.settle();
      const next = p.query("/api/backtest?");
      return {{ first, before, asked, loading, html, tile, next }};
    """)
    assert "costs_breakdown" not in u["first"]
    assert u["before"] == {"hidden": False, "detail": True, "sent": 0}, "the button is there even with costs_breakdown null"
    assert u["asked"] == {**u["first"], "costs_breakdown": "true"} and u["loading"] == "Computing the cost detail…"
    assert "Commissions (7 bps)" in u["html"] and "depend on the path" in u["html"]
    assert "net of costs · gross +3.10%" in u["tile"]
    assert u["next"]["costs_breakdown"] == "true"


def test_page_cost_detail_from_an_old_backtest_is_dropped(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT({{}}, {{ costs_breakdown: null }}));
      p.el("bt-costs-more").click(); await p.settle();
      p.run("backtest()"); await p.settle();          // new backtest before the detail arrives
      await p.respond("/api/backtest?", 200, BT({{ total_return_pct: 9.99 }}, {{ costs_breakdown: {CB} }}), {{ nth: 0 }});
      return {{ tile: p.el("metrics").innerHTML, open: p.open("/api/backtest?").length }};
    """)
    assert u["open"] == 1, "only the new backtest stays open"
    assert "gross" not in u["tile"] and "9.99" not in u["tile"]


@needs_node
def test_cost_rows_say_in_words_when_a_cost_helped():
    rows = run_js(f"costRows({{ ...{CB}, slippage: -12.5, slippage_pct: -0.125, net_pnl: 118.5, net_return_pct: 1.185 }})")
    assert rows[2] == ["Slippage (3 bps), in your favour: it changed the path", "+12.50", "+0.13", "pos"]


# ------------------------------------- Studies: values pinned in the queue and errors that beat the results
def test_page_study_error_is_not_replaced_by_an_older_result(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.el("grid-short").value = "5,10,60"; p.el("grid-long").value = "50,100";
      p.el("study-grid").open = true; p.el("study-grid").listeners.toggle.forEach(f => f({{}})); await p.settle();
      p.change("grid-long", "50,50"); await p.settle();          // wrong value while the request is in progress
      const error = p.el("study-grid-body").textContent;
      await p.respond("/api/backtest/grid", 200, {json.dumps(GRID)});
      return {{ error, after: p.el("study-grid-body").textContent, busy: p.el("study-grid").getAttribute("aria-busy") }};
    """)
    assert u["error"] == "Error: Long SMAs: no repetitions."
    assert u["after"] == u["error"], "the stale result must not replace the error"
    assert u["busy"] == "false"


def test_page_study_options_are_fixed_when_the_study_is_queued(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-holdout"); await p.settle();                   // the first study occupies the queue
      p.el("grid-short").value = "5,10"; p.el("grid-long").value = "50,100"; p.el("grid-metric").value = "cagr";
      open("study-grid"); await p.settle();                      // queued with these values
      p.el("grid-long").value = "bogus"; p.el("grid-metric").value = "sharpe";   // changed without an event before the start
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      return p.query("/api/backtest/grid");
    """)
    assert u["short_windows"] == "5,10" and u["long_windows"] == "50,100" and u["metric"] == "cagr"


# ------------------------------------- Slow grid (share or stop): 40 cells like the API
@needs_node
def test_check_grid_applies_the_slow_limit_like_the_api():
    shorts, longs = "5,10,20,30,50,60,70", "100,200,300,400,450,500"     # 42 pairs
    got = run_js(f'[checkGrid("{shorts}", "{longs}"), checkGrid("{shorts}", "{longs}", true), checkGrid("5,10", "50,100", true)]')
    assert "value" in got[0] and got[2] == {"value": {"short_windows": "5,10", "long_windows": "50,100"}}
    assert got[1]["field"] == "grid-short"
    # The API's text, with the form's names instead of the query's.
    assert got[1]["error"] == ("Grid too slow: with “Share invested” other than 100 or with “Stop loss”, “Take profit” or “Trailing stop” every cell is a backtest of its own, so at most 40 cells (at most 40 cells and 800000 cells × bars); 42 cells requested. Reduce “Short SMAs” or “Long SMAs”, or remove the share and the exits.")


def test_api_slow_grid_message_matches_the_page():
    # The same API text, without «with N bars» (the page does not know how many bars will arrive).
    from web import studies

    src = (ROOT / "web" / "studies.py").read_text(encoding="utf-8")
    assert "Grid too slow: with position_size_pct other than 100 or with stop_loss_pct, take_profit_pct" in src
    assert studies.GRID_SLOW_MAX_CELLS == 40 and studies.GRID_SLOW_MAX_MATRIX == 800000
    assert "${GRID_SLOW_CELLS} cells (at most ${GRID_SLOW_CELLS} cells and 800000 cells × bars)" in SCRIPT


def test_page_grid_with_a_stop_stops_at_forty_cells(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      p.el("bt-stop").value = "5";
      p.el("bt-run").click(); await p.settle();
      await p.backtested(BT());
      p.el("grid-short").value = "5,10,20,30,50,60,70"; p.el("grid-long").value = "100,200,300,400,450,500";
      p.el("study-grid").open = true; p.el("study-grid").listeners.toggle.forEach(f => f({})); await p.settle();
      return { sent: p.sentTo("/api/backtest/grid"), text: p.el("study-grid-body").textContent };
    """)
    assert u["sent"] == 0 and u["text"].startswith("Error: Grid too slow") and "42 cells requested" in u["text"]


def test_page_bot_equity_says_reserve_account_and_warns_on_simulated_rows(page):
    u = page(VM_DOWN + f"""
      await p.respond("render.test/api/status", 200, STATUS({{ standby: {json.dumps(STANDBY)} }}));
      await p.respond("render.test/api/logs", 200, LOGS());
      p.el("boteq-box").open = true; p.el("boteq-box").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("render.test/api/bot/equity", 200, {{ symbol: "SPY", initial_capital: 10000, source: "state_db+memory", rows: [
        {{ timestamp: "2026-12-01T10:00:00", price: 100, equity: 10000, data_source: "mock" }},
        {{ timestamp: "2026-12-01T11:00:00", price: 101, equity: 10010, data_source: "yahoo" }}] }});
      return {{ note: p.el("boteq-note").textContent, html: p.el("boteq").innerHTML }};
    """)
    assert "backup account (Render), separate from the VM's" in u["note"]
    assert "from the archive and the server memory" in u["note"] and "on real data" not in u["note"]
    assert '<span class="badge danger">simulated data</span>' in u["html"] and "1 cycles on simulated data" in text_of(u["html"])


def test_page_bot_equity_on_real_data_says_so(page):
    u = page("""
      const p = await loaded();
      p.el("boteq-box").open = true; p.el("boteq-box").listeners.toggle.forEach(f => f({})); await p.settle();
      await p.respond("/api/bot/equity", 200, { symbol: "SPY", initial_capital: 10000, source: "state_db", rows: [
        { timestamp: "2026-12-01T10:00:00", price: 100, equity: 10000, data_source: "yahoo" }] });
      return { note: p.el("boteq-note").textContent, html: p.el("boteq").innerHTML };
    """)
    assert "on real data, from the archive" in u["note"] and "reserve" not in u["note"] and "simulated data" not in u["html"]


def test_monthly_table_keeps_the_year_column_on_phones():
    assert re.search(r"@media \(max-width:600px\) \{ table\.monthly th:first-child, table\.monthly td:first-child "
                     r"\{ position:sticky; left:0;[^}]*background:var\(--card\)", HTML)


def test_page_grid_dates_say_utc_with_intraday_candles(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.el("study-grid").open = true; p.el("study-grid").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/grid", 200, {{ ...{json.dumps(GRID)}, start: "2026-11-27T13:35:00", end: "2026-11-28T15:00:00" }});
      return p.el("study-grid-body").textContent;
    """)
    assert "from 2026-11-27 13:35 to 2026-11-28 15:00 (UTC time)" in u


def test_page_cost_detail_on_different_data_is_refused(page):
    # The detail is a second backtest: if the data changed in the meantime (different fingerprint) it does not hold for the numbers shown.
    u = page(f"""
      const p = await loaded();
      const a = {json.dumps(ASSUMPTIONS)};
      await p.backtested(BT({{}}, {{ costs_breakdown: null, assumptions: a }}));
      p.el("bt-costs-more").click(); await p.settle();
      await p.respond("costs_breakdown=true", 200, BT({{}}, {{ costs_breakdown: {CB}, assumptions: {{ ...a, dataset_sha256: "0".repeat(64) }} }}));
      const changed = {{ text: p.el("bt-costs-detail").textContent, tile: p.el("metrics").innerHTML }};
      p.el("bt-costs-more").click(); p.el("bt-costs-more").click(); await p.settle();      // closed and reopened: it is retried
      await p.respond("costs_breakdown=true", 200, BT({{}}, {{ costs_breakdown: {CB}, assumptions: a }}));
      return {{ changed, same: p.el("bt-costs-detail").innerHTML }};
    """)
    assert u["changed"]["text"] == "Cost detail not available: data changed: run the backtest again."
    assert "gross" not in u["changed"]["tile"]
    assert "Commissions (7 bps)" in u["same"]


# ------------------------------------- Polish after the integration
def test_page_study_validation_error_has_no_retry_and_uses_the_form_names(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-grid"); await p.settle();
      await p.respond("/api/backtest/grid", 422, {{ detail: "Grid too slow: with position_size_pct other than 100 or with stop_loss_pct, take_profit_pct or trailing_pct every cell is a backtest of its own, so at most 40 cells with 504 bars; requested 100 cells. Reduce short_windows or long_windows, or remove the share and the exits." }});
      const grid = {{ text: p.el("study-grid-body").textContent, button: !!p.el("study-grid-body").querySelector("button"),
                     invalid: p.el("grid-short").getAttribute("aria-invalid") }};
      open("study-multi"); await p.settle();
      await p.respond("/api/backtest/multi", 500, {{ detail: "symbols: failure" }});
      const multi = {{ text: p.el("study-multi-body").textContent, button: !!p.el("study-multi-body").querySelector("button") }};
      return {{ grid, multi }};
    """)
    g = u["grid"]
    assert not g["button"], "a 422 is not retried identically: the field is corrected"
    assert g["text"].startswith("Error: Grid too slow: with “Share invested” other than 100 or with “Stop loss”, “Take profit” or “Trailing stop”")
    assert "Reduce “Short SMAs” or “Long SMAs”" in g["text"] and "position_size_pct" not in g["text"]
    assert "Fix" in g["text"] and g["invalid"] == "true"
    assert u["multi"]["button"] and u["multi"]["text"].startswith("Error: “Symbols”: failure"), "a 500 can be retried"


@needs_node
def test_user_names_replace_the_api_parameter_names():
    got = run_js('[userNames("short_windows: each value"), userNames("symbols must not have repetitions"), '
                 'userNames("position_size_pct must be"), userNames("long_windows and trailing_pct"), userNames("nothing to change")]')
    assert got == ["“Short SMAs”: each value", "“Symbols” must not have repetitions", "“Share invested” must be",
                   "“Long SMAs” and “Trailing stop”", "nothing to change"]
    slow = run_js('checkGrid("5,10,20,30,50,60,70", "100,200,300,400,450,500", true).error')
    assert slow.startswith("Grid too slow: with “Share invested” other than 100 or with “Stop loss”, “Take profit” or “Trailing stop”")
    assert "Reduce “Short SMAs” or “Long SMAs”, or remove the share and the exits." in slow


def test_page_cost_detail_says_the_path_sentence_once(page):
    u = page(f"""
      const p = await loaded();
      const method = "Sequential breakdown. With stops or rejected orders the parts depend on the path (costs can change exits and orders) and an item can turn out negative, that is, in your favor.";
      await p.backtested(BT({{}}, {{ costs_breakdown: {{ ...{CB}, method }} }}));
      p.el("bt-costs-more").click(); await p.settle();
      return p.el("bt-costs-detail").innerHTML;
    """)
    assert u.count("depend on the path") == 1


@needs_node
def test_warmup_text_uses_the_names_of_the_form():
    got = run_js("""[warmupText({ indicators: { sma_short: { nan_bars: 9, first_valid: 9, first_valid_time: "2025-01-14" },
                                               sma_long: { nan_bars: 29, first_valid: 29, first_valid_time: "2025-02-11" } }, ready_bar: 29 }),
      warmupText({ indicators: { rsi: { nan_bars: 60, first_valid: null, first_valid_time: null } }, ready_bar: null })]""")
    assert got == ["Short SMA: from 2025-01-14 (9 empty bars) · Long SMA: from 2025-02-11 (29 empty bars)",
                   "RSI: never defined; not all indicators are ever ready"]


@needs_node
def test_positions_text():
    assert run_js("""[positionsText({ "BTC-USD": 97.866812 }), positionsText({ SPY: 10, QQQ: 0 }), positionsText({}),
                      positionsText(null), positionsText([1])]""") == ["BTC-USD: 97.8668", "SPY: 10", "none", None, None]


def test_page_account_shows_positions_as_text(page):
    u = page("""
      const p = await loaded({}, STATUS({ account: { broker: "paper", cash: 1, equity: 2, positions: { "BTC-USD": 97.866812 }, orders: [] } }));
      return p.look().account;
    """)
    assert "PositionsBTC-USD: 97.8668" in u and "{" not in u


def test_page_static_bot_equity_empty_says_github_actions(page):
    u = page("""
      const s = makePage({ staticSite: true }); await s.settle();
      s.run('drawBotEquity({ symbol: null, initial_capital: null, source: "equity.csv", rows: [] })');
      return s.el("boteq").textContent;
    """)
    assert u == "No cycle in state/equity.csv: the curve appears after the bot's first cycle on GitHub Actions."


@needs_node
def test_spark_points_center_a_flat_scale():
    assert run_js("sparkPoints([[5, 5], [5, 5]], 100, 20)") == ["0,10 100,10", "0,10 100,10"]
    assert run_js("sparkPoints([[1, 2], [2, 3]], 100, 20)") == ["0,16 100,10", "0,10 100,4"]


# ------------------------------------- Order markers on the bot's equity
@needs_node
def test_equity_view_marks_the_orders():
    got = run_js("""(() => {
      const row = (action, position, cash, extra = {}) => ({ timestamp: "t", price: 100, equity: 10000, action, position, cash, ...extra });
      const marks = (rows) => equityView(rows).marks;
      return [
        marks([row("BUY", 10, 0), row("HOLD", 10, 0), row("SELL", 0, 1000), row("HOLD", 0, 1000)]),
        // closed or opened between two cycles («Close everything and stop», a cycle without a row)
        marks([row("HOLD", 10, 0), row("HOLD", 0, 1000), row("HOLD", 5, 500)]),
        marks([row("HOLD", 10, 0), row("HOLD", 0, 0)]),                       // the bot's symbol changed: cash did not move
        marks([row("HOLD", 10, 0), row("HOLD", 0, 500, { price: null }), row("HOLD", 0, 1000)]),   // invalid row skipped
        marks([row("HOLD", null, 0), row("HOLD", 0, 1000), row("HOLD", 0, null), row("HOLD", 5, 500), row(null, undefined, 1)]),
        marks([row("HOLD", 10, 0)]),
      ];
    })()""")
    m = lambda i, side, between=False: {"i": i, "side": side, "between": between}
    assert got == [[m(0, "BUY"), m(2, "SELL")], [m(1, "SELL", True), m(2, "BUY", True)], [], [m(1, "SELL", True)], [], []]


@needs_node
def test_equity_view_marks_a_sale_hidden_under_a_buy_and_not_a_paper_reset():
    got = run_js("""(() => {
      const row = (action, position, cash) => ({ timestamp: "t", price: 100, equity: cash + 100 * position, action, position, cash });
      const marks = (rows, initial) => equityView(rows, initial).marks;
      return [
        marks([row("HOLD", 10, 0), row("BUY", 8, 199)]),            // closed between two cycles, then bought: the SELL too
        marks([row("HOLD", 10, 50), row("BUY", 10, 49)]),           // the same, the same quantity bought back
        marks([row("HOLD", 10, 1000), row("BUY", 15, 499.5)]),      // added buy: cash paid the difference and the fee
        marks([row("HOLD", 10, 1000), row("BUY", 8, 199.5)]),       // the bot's symbol changed: paid in full, nothing sold
        marks([row("HOLD", 0, 1000), row("BUY", 9, 99)]),           // nothing was held
        marks([row("HOLD", 10, 5), row("HOLD", 0, 1500)], 1500),    // paper account reset while holding: not a sale
        marks([row("HOLD", 10, 5), row("HOLD", 0, 1400)], 1500),    // a sale
        marks([row("HOLD", 10, 5), row("HOLD", 0, 1500)]),          // without the initial capital it cannot be told apart
      ];
    })()""")
    m = lambda i, side, between=False: {"i": i, "side": side, "between": between}
    both = [m(1, "SELL", True), m(1, "BUY")]
    assert got == [both, both, [m(1, "BUY")], [m(1, "BUY")], [m(1, "BUY")], [], [m(1, "SELL", True)], [m(1, "SELL", True)]]


EQUITY_MARKS = [{"timestamp": "2026-12-01T10:00:00", "price": 100, "cash": 10000, "equity": 10000, "position": 0, "action": "HOLD"},
                {"timestamp": "2026-12-01T11:00:00", "price": 102, "cash": 0, "equity": 10100, "position": 99, "action": "BUY"},
                {"timestamp": "<b>x", "price": 101, "cash": 9990, "equity": 9990, "position": 0, "action": "HOLD"}]


def test_page_bot_equity_marks_sit_on_the_points_of_the_curve(page):
    csv = "timestamp,price,cash,equity,position,action\n" + "".join(
        f'{r["timestamp"]},{r["price"]},{r["cash"]},{r["equity"]},{r["position"]},{r["action"]}\n' for r in EQUITY_MARKS)
    u = page(f"""
      const p = await loaded();
      const rows = {json.dumps(EQUITY_MARKS)};
      const draw = (rows) => {{ p.ctx.__body = {{ source: "memory", initial_capital: 10000, rows }};
        p.run("drawBotEquity(__body)"); return p.el("boteq").innerHTML; }};
      p.ctx.__csv = {json.dumps(csv)};
      return {{ api: draw(rows), csv: draw(p.run("parseEquityCsv(__csv)")), none: draw(rows.slice(0, 1)) }};
    """)
    html = u["api"]
    points = re.search(r'stroke="#60a5fa"[^>]*points="([^"]*)"', html).group(1).split()
    marks = re.findall(r'<span class="boteq-mark (\w+)" data-i="(\d+)" data-side="(\w+)" aria-hidden="true" '
                       r'style="left:([\d.]+)%;top:([\d.]+)%" title="([^"]*)"></span>', html)
    assert [(m[0], m[1], m[2]) for m in marks] == [("buy", "1", "BUY"), ("sell", "2", "SELL")]
    for _, i, _, left, top, _ in marks:
        x, y = map(float, points[int(i)].split(","))
        assert (float(left), float(top)) == (pytest.approx(x / 6, abs=1e-3), pytest.approx(y / 1.6, abs=1e-3))
    assert marks[0][5].startswith("BUY · 2026-12-01 11:00") and marks[1][5] == "SELL · &lt;b&gt;x (between two cycles)"
    assert "; 2 orders: 1 BUY, 1 SELL." in html and "BUY / " in html and "on the cycle of the order" in html
    assert u["csv"] == html, "the same from the API and from state/equity.csv"
    assert "boteq-mark" not in u["none"] and "orders:" not in u["none"] and "on the cycle of the order" not in u["none"]


def test_page_bot_equity_flat_lines_stay_distinguishable(page):
    u = page("""
      const p = await loaded();
      p.el("boteq-box").open = true; p.el("boteq-box").listeners.toggle.forEach(f => f({})); await p.settle();
      await p.respond("/api/bot/equity", 200, { symbol: "SPY", initial_capital: 10000, source: "memory", rows: [
        { timestamp: "2026-12-01T10:00:00", price: 100, equity: 10000, data_source: "yahoo" },
        { timestamp: "2026-12-01T11:00:00", price: 100, equity: 10000, data_source: "yahoo" }] });
      return p.el("boteq").innerHTML;
    """)
    lines = re.findall(r"<polyline ([^>]*)/>", u)
    assert len(lines) == 2 and all('points="0,80 600,80"' in l for l in lines), "flat scale: the lines in the middle"
    assert 'stroke="#60a5fa" stroke-width="3"' in lines[0] and 'stroke-dasharray' in lines[1], "the dashed Buy & Hold on top"
    assert "the two lines coincide" in text_of(u)


def test_page_wide_study_tables_say_they_scroll(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-grid"); await p.settle();
      await p.respond("/api/backtest/grid", 200, {json.dumps(GRID)});
      open("study-multi"); await p.settle();
      await p.respond("/api/backtest/multi", 200, {json.dumps(MULTI)});
      return [p.el("study-grid-body").innerHTML, p.el("study-multi-body").innerHTML];
    """)
    for h in u:
        assert '<p class="scroll-hint" aria-hidden="true">Scroll the table sideways →</p>' in h
    assert re.search(r"\.scroll-hint \{ display:none;[^}]*\}\s*@media \(max-width:600px\) \{ \.scroll-hint \{ display:block; \} \}", HTML)


# ------------------------------------------- Backtest history in the browser
# The browser's localStorage with an in-memory fallback: the data read are not trusted (the origin lorenzomp7.github.io is shared).
SHA_A, SHA_B = "a" * 64, "b" * 64
HPARAMS = {"short_window": 20, "long_window": 50, "initial_capital": 10000.0, "fee_bps": 5.0, "risk_free_rate": 0.0,
           "execution": "next_open", "slippage_bps": 0.0, "position_size_pct": 100.0, "stop_loss_pct": None,
           "take_profit_pct": None, "trailing_pct": None}
HASSUME = {"data_source": "mock", "data_warning": True, "period_start": "2025-03-03", "period_end": "2026-11-27",
           "data_start": "2024-12-24", "warmup_bars": 49, "bars": 455, "sizing": {"position_size_pct": 100.0, "trade_quantity_modeled": False},
           "annualization": {"bars_per_year": 252, "method": "market"}, "initial_capital": 10000.0, "engine": "vectorized",
           "dataset_sha256": SHA_A, "dataset_rows": 504}
HBENCH = {"total_return_pct": 13.96, "cagr_pct": 7.51, "annual_volatility_pct": 20.23, "sharpe_ratio": 0.459, "max_drawdown_pct": -22.25}
HCURVE = [{"date": "2025-03-03", "equity": 10000.0, "benchmark": 10000.0, "in_market": 0},
          {"date": "2025-03-04", "equity": 9882.91, "benchmark": 9999.46, "in_market": 1},
          {"date": "2025-03-05", "equity": 10106.37, "benchmark": 11396.0, "in_market": 0}]
HBODY = {"symbol": "SPY", "interval": "1d", "period": "2y", "data_source": "mock",
         "metrics": {"initial_capital": 10000.0, "final_equity": 10106.37, "total_return_pct": 1.06, "cagr_pct": 0.59,
                     "annual_volatility_pct": 13.87, "sharpe_ratio": 0.112, "sortino_ratio": 0.161, "max_drawdown_pct": -14.48,
                     "exposure_pct": 49.01, "win_rate_pct": 25.0, "round_trips": 4, "num_trades": 9, "buy_and_hold_return_pct": 13.96,
                     "start": "2025-03-03", "end": "2026-11-27", "bars": 455, "bars_per_year": 252, "params": HPARAMS},
         "assumptions": HASSUME, "benchmark_metrics": HBENCH, "equity_curve": HCURVE}


def hb(short=20, long=50, sha=SHA_A, curve=None, total=1.06, warn=True, **extra):
    """Response of /api/backtest (in JavaScript) with assumptions, Buy & Hold and curve, for the history."""
    params = {**HPARAMS, "short_window": short, "long_window": long}
    assume = {**HASSUME, "dataset_sha256": sha, "data_warning": warn}
    return (f"BT({{ params: {json.dumps(params)}, total_return_pct: {json.dumps(total)}, final_equity: 10106.37 }}, "
            f"{{ assumptions: {json.dumps(assume)}, benchmark_metrics: {json.dumps(HBENCH)}, "
            f"equity_curve: {json.dumps(curve or HCURVE)}, ...{json.dumps(extra)} }})")


def hist_entry(i, **changes):
    """History entry already saved (v1 shape), with different id and time for each `i`."""
    e = {"v": 1, "id": f"k{i}-x", "saved_at": f"2026-12-0{1 + i % 8}T10:{i:02d}:00.000Z", "symbol": "SPY", "interval": "1d", "period": "2y",
         "data_source": "mock", "engine": "vectorized",
         "params": {**{k: v for k, v in HPARAMS.items() if k != "risk_free_rate"}, "short_window": 5 + i},
         "assumptions": {"period_start": "2025-03-03", "period_end": "2026-11-27", "bars": 455, "warmup_bars": 49, "data_warning": True,
                         "bars_per_year": 252, "annualization_method": "market", "dataset_sha256": SHA_A, "dataset_rows": 504},
         "metrics": {k: 1.0 for k in ("total_return_pct", "cagr_pct", "sharpe_ratio", "sortino_ratio", "max_drawdown_pct",
                                      "annual_volatility_pct", "win_rate_pct", "round_trips", "num_trades", "exposure_pct", "final_equity")},
         "benchmark": {"total_return_pct": 13.96, "cagr_pct": 7.51, "sharpe_ratio": 0.459, "max_drawdown_pct": -22.25},
         "curve": [["2025-03-03", 0, 0], ["2025-03-04", -1.17, -0.01]]}
    for k, v in changes.items():
        if isinstance(v, dict) and isinstance(e.get(k), dict):
            e[k] = {**e[k], **v}
        else:
            e[k] = v
    return e


HKEY = "qts_backtest_history_v1"
OPEN_HISTORY = 'p.el("history-box").open = true; (p.el("history-box").listeners.toggle || []).forEach(f => f({})); await p.settle();'
# Ticks (or unticks) a run: the change reaches the table box (delegated) with the checkbox as target.
PICK = """const pick = (id, on = true) => p.el("history-table").listeners.change.forEach(f => f({ target: { closest: (sel) =>
  sel === "input[data-hid]" ? { dataset: { hid: id }, checked: on } : null } }));"""
SAVED = "const saved = () => { const v = p.localMap.get(\"qts_backtest_history_v1\"); return v === undefined ? null : JSON.parse(v); };"


@needs_node
def test_reduce_curve_keeps_the_ends_and_at_most_120_points():
    u = run_js("""(() => { const pts = (n) => Array.from({ length: n }, (_, i) => ["d" + i, i, -i]);
      const long = reduceCurve(pts(500)), edge = reduceCurve(pts(121)), short = reduceCurve(pts(50));
      const idx = (l) => l.map(p => p[1]);
      return { long: long.length, first: long[0], last: long.at(-1), up: idx(long).every((v, i, a) => !i || v > a[i - 1]),
               edge: edge.length, edgeLast: edge.at(-1)[1], short: short.length, same: JSON.stringify(short) === JSON.stringify(pts(50)),
               tiny: reduceCurve(pts(3), 2).map(p => p[1]), none: reduceCurve([]) }; })()""")
    assert u["long"] == 120 and u["first"] == ["d0", 0, 0] and u["last"] == ["d499", 499, -499] and u["up"]
    assert u["edge"] == 120 and u["edgeLast"] == 120
    assert u["short"] == 50 and u["same"]
    assert u["tiny"] == [0, 2] and u["none"] == []


@needs_node
def test_history_entry_takes_parameters_assumptions_metrics_and_a_percent_curve():
    e = run_js(f"historyEntry({json.dumps(HBODY)}, Date.parse('2026-12-08T10:00:00Z'), 'abc-1')")
    assert e["v"] == 1 and e["id"] == "abc-1" and e["saved_at"] == "2026-12-08T10:00:00.000Z"
    assert (e["symbol"], e["interval"], e["period"], e["data_source"], e["engine"]) == ("SPY", "1d", "2y", "mock", "vectorized")
    assert e["params"] == {"short_window": 20, "long_window": 50, "initial_capital": 10000, "fee_bps": 5, "slippage_bps": 0,
                           "execution": "next_open", "position_size_pct": 100, "stop_loss_pct": None, "take_profit_pct": None,
                           "trailing_pct": None}, "from metrics.params, without risk_free_rate; fixed quantity only if modeled"
    assert e["assumptions"] == {"period_start": "2025-03-03", "period_end": "2026-11-27", "bars": 455, "warmup_bars": 49,
                                "data_warning": True, "bars_per_year": 252, "annualization_method": "market",
                                "dataset_sha256": SHA_A, "dataset_rows": 504}
    assert e["metrics"]["total_return_pct"] == 1.06 and e["metrics"]["round_trips"] == 4 and e["metrics"]["final_equity"] == 10106.37
    assert e["benchmark"] == {"total_return_pct": 13.96, "cagr_pct": 7.51, "sharpe_ratio": 0.459, "max_drawdown_pct": -22.25}
    assert e["curve"] == [["2025-03-03", 0, 0], ["2025-03-04", -1.17, -0.01], ["2025-03-05", 1.06, 13.96]], "% of capital, 2 decimals"
    # Event engine with fixed quantity: the quantity is there; symbol cut to 20 characters; long curve reduced.
    events = {**HBODY, "symbol": "X" * 30, "assumptions": {**HASSUME, "engine": "events",
              "sizing": {"position_size_pct": None, "trade_quantity": 2.0, "trade_quantity_modeled": True}},
              "equity_curve": [{"date": f"2025-01-{i:03d}", "equity": 10000 + i, "benchmark": 10000} for i in range(300)]}
    e2 = run_js(f"historyEntry({json.dumps(events)}, 0, 'b')")
    assert e2["params"]["trade_quantity"] == 2 and e2["engine"] == "events" and e2["symbol"] == "X" * 20
    assert len(e2["curve"]) == 120 and e2["curve"][0][0] == "2025-01-000" and e2["curve"][-1] == ["2025-01-299", 2.99, 0]
    # Without capital the curve cannot be expressed in %; a response without metrics is not saved.
    no_capital = {**HBODY, "metrics": {**HBODY["metrics"], "initial_capital": None, "params": {}}, "assumptions": {**HASSUME, "initial_capital": None}}
    assert run_js(f"historyEntry({json.dumps(no_capital)}, 0, 'c').curve[1]") == ["2025-03-04", None, None]
    assert run_js("[historyEntry(null), historyEntry({}), historyEntry({ metrics: null })]") == [None, None, None]


@needs_node
def test_history_add_keeps_twenty_newest_replaces_a_repeated_test_and_stays_under_the_size_limit():
    u = run_js(f"""(() => {{
      const body = {json.dumps(HBODY)};
      const make = (s, sha = "{SHA_A}", t = 0) => historyEntry({{ ...body, metrics: {{ ...body.metrics, params: {{ ...body.metrics.params, short_window: s }} }},
        assumptions: {{ ...body.assumptions, dataset_sha256: sha }} }}, t, "id" + s + "-" + t);
      let list = [];
      for (let s = 1; s <= 25; s++) list = historyAdd(list, make(s));
      const twenty = list.map(e => e.params.short_window);
      const again = historyAdd(list, make(10, "{SHA_A}", 99));
      const other = historyAdd(list, make(10, "{SHA_B}", 99));
      // Byte limit: with 2000 bytes only the entries that fit remain, the newest ones.
      const small = historyAdd(list, make(30), {{ bytes: 2000 }});
      // Twenty entries of the maximum size (120 points with long dates) fit in the 256 KB.
      const big = (s) => historyEntry({{ ...body, symbol: "S".repeat(20), equity_curve: Array.from({{ length: 400 }}, (_, i) =>
        ({{ date: "2026-11-27T13:35:00.000000+00:00".slice(0, 26) + i, equity: 12345.678 + i, benchmark: 9876.543 - i }})),
        metrics: {{ ...body.metrics, params: {{ ...body.metrics.params, short_window: s }} }} }}, 0, "big" + s);
      let full = []; for (let s = 1; s <= 20; s++) full = historyAdd(full, big(s));
      return {{ twenty, again: [again.length, again[0].id, again.filter(e => e.params.short_window === 10).length],
               other: [other.length, other[0].assumptions.dataset_sha256], small: [small.length, JSON.stringify(small).length <= 2000, small[0].params.short_window],
               keys: [historyKey(make(3)) === historyKey(make(3, "{SHA_A}", 5)), historyKey(make(3)) === historyKey(make(4))],
               full: [full.length, JSON.stringify(full).length <= 256 * 1024, full[0].curve.length] }}; }})()""")
    assert u["twenty"] == list(range(25, 5, -1)), "the 20 newest, from the most recent"
    assert u["again"] == [20, "id10-99", 1], "same run: replaced and brought to the top"
    assert u["other"] == [20, SHA_B], "different data: it is another run (the oldest is removed)"
    assert u["small"][0] >= 1 and u["small"][1] and u["small"][2] == 30
    assert u["keys"] == [True, False]
    assert u["full"] == [20, True, 120]


@needs_node
def test_history_sanitize_rebuilds_every_entry_from_untrusted_data():
    good = hist_entry(1)
    raw = [good,
           hist_entry(2, v=2), hist_entry(3, id="<img src=x>"), hist_entry(4, saved_at="yesterday"), "text", None, [1, 2],
           hist_entry(5, symbol="<script>alert(1)</script>-------", extra="via",
                      params={"short_window": "20", "fee_bps": "1e999", "execution": "<b>x</b>", "trade_quantity": -3},
                      metrics={"total_return_pct": {"valueOf": 1}, "sharpe_ratio": True},
                      assumptions={"dataset_sha256": "ZZ", "data_warning": "yes", "period_start": "<i>" * 20},
                      curve=[["2025-01-01", 1, 2], "x", [3, 4, 5], ["2025-01-02", "7", None]] + [[f"d{i}", i, i] for i in range(200)]),
           hist_entry(1)]   # same id: only once
    code = f"""(() => {{ const raw = JSON.parse({json.dumps(json.dumps(raw))}.replace('"fee_bps":"1e999"', '"fee_bps":1e999'));
      const out = historySanitize(raw);
      return {{ n: out.entries.length, ids: out.entries.map(e => e.id), dropped: out.dropped, five: out.entries[1],
               keys: Object.keys(out.entries[1]).sort(), notArray: [historySanitize({{}}), historySanitize("x"), historySanitize(null)],
               many: historySanitize(Array.from({{ length: 30 }}, (_, i) => ({{ ...raw[0], id: "m" + i }}))).entries.length }}; }})()"""
    u = run_js(code)
    assert u["ids"] == ["k1-x", "k5-x"] and u["dropped"] == 7
    five = u["five"]
    assert u["keys"] == sorted(["v", "id", "saved_at", "symbol", "interval", "period", "data_source", "engine", "params",
                                "assumptions", "metrics", "benchmark", "curve"]), "no extra key"
    assert five["symbol"] == "<script>alert(1)</sc" and len(five["symbol"]) == 20, "text cut, not interpreted (esc() does it)"
    assert five["params"]["short_window"] is None and five["params"]["fee_bps"] is None, "only finite numbers"
    assert five["params"]["execution"] == "<b>x</b>" and "trade_quantity" not in five["params"]
    assert five["metrics"]["total_return_pct"] is None and five["metrics"]["sharpe_ratio"] is None
    assert five["assumptions"]["dataset_sha256"] is None and five["assumptions"]["data_warning"] is None
    assert len(five["assumptions"]["period_start"]) == 32
    assert five["curve"][0] == ["2025-01-01", 1, 2] and len(five["curve"]) == 120
    assert all(len(q) == 3 and isinstance(q[0], str) and all(x is None or isinstance(x, (int, float)) for x in q[1:]) for q in five["curve"])
    short = {**good, "curve": [["a", 1, 2], "x", [3, 4, 5], ["b", "7", None], ["c" * 40, 1e308, -1]]}
    assert run_js(f"historySanitize([{json.dumps(short)}]).entries[0].curve") == [["a", 1, 2], ["b", None, None], ["c" * 32, 1e308, -1]]
    assert u["notArray"] == [None, None, None], "not a list: unreadable"
    assert u["many"] == 20


@needs_node
def test_history_compare_rows_warnings_and_chart_data():
    a = hist_entry(1, curve=[["2025-03-03", 0, 0], ["2025-03-05", 2.5, 1]])
    b = hist_entry(2, curve=[["2025-03-04", -1, 0.5], ["2025-03-05", -2, 1]], metrics={"total_return_pct": -2, "sharpe_ratio": 0.1234})
    c = hist_entry(3, assumptions={"dataset_sha256": SHA_B, "data_warning": False}, symbol="QQQ")
    u = run_js(f"[historyCompare({json.dumps([a, b])}), historyCompare({json.dumps([a, b, c])})]")
    same, mixed = u
    rows = {r["label"]: r["cells"] for g in same["groups"] for r in g["rows"]}
    assert [g["title"] for g in same["groups"]] == ["Metrics", "Buy & Hold", "Parameters", "Assumptions"]
    assert [h["title"] for h in same["heads"]] == ["Run 1", "Run 2"]
    assert [x["text"] for x in rows["Return %"]] == ["+1.00", "-2.00"] and [x["cls"] for x in rows["Return %"]] == ["pos", "neg"]
    assert [x["text"] for x in rows["Gap from Buy & Hold (points)"]] == ["-12.96", "-15.96"]
    assert [x["text"] for x in rows["Sharpe"]] == ["1.000", "0.123"]
    assert [x["text"] for x in rows["Short / long SMA"]] == ["6 / 50", "7 / 50"]
    assert [x["text"] for x in rows["Data fingerprint"]] == ["aaaaaaaa", "aaaaaaaa"] and rows["Data fingerprint"][0]["title"] == SHA_A
    assert [w["badge"] for w in same["warnings"]] == ["simulated data"]
    assert [w["badge"] for w in mixed["warnings"]] == ["different data", "simulated data"]
    assert "comparison between non-homogeneous runs" in mixed["warnings"][0]["text"]
    assert "Run 1 and 2" in mixed["warnings"][1]["text"]
    ch = same["chart"]
    assert ch["labels"] == ["2025-03-03", "2025-03-04", "2025-03-05"], "sorted union of the dates"
    lines = ch["lines"]
    assert [l["data"] for l in lines] == [[0, None, 2.5], [None, -1, -2], [0, 0.5, 1]]
    assert [l["bench"] for l in lines] == [False, False, True], "one Buy & Hold per fingerprint"
    assert len({json.dumps(l["dash"]) for l in lines[:2]}) == 2 and len({l["color"] for l in lines[:2]}) == 2
    assert lines[2]["color"] == "#9ca3af" and lines[2]["dash"]
    assert "Run 1" in ch["aria"] and "+2.50%" in ch["aria"] and "-2.00%" in ch["aria"] and "Buy & Hold" in ch["aria"]
    assert sum(l["bench"] for l in mixed["chart"]["lines"]) == 2


def test_history_box_and_its_places_are_in_the_page():
    box = re.search(r'<details id="history-box" class="fold"[^>]*>(.*?)</details>', HTML, re.S)
    assert box, "history box missing"
    assert HTML.index('id="costs-box"') < HTML.index('id="history-box"') < HTML.index('id="studies-note"')
    h = box.group(1)
    assert "Backtest history (in this browser)" in h
    assert re.search(r'<div id="history-table" class="scroll" tabindex="0" role="region" aria-label="[^"]+"', h)
    assert re.search(r'<div id="history-cmp" class="scroll" tabindex="0" role="region" aria-label="[^"]+"', h)
    assert re.search(r'<canvas id="history-chart" role="img" aria-label="[^"]+"', h)
    assert re.search(r'<div[^>]*id="history-status"[^>]*role="status"[^>]*tabindex="-1"', h)
    assert 'id="history-limit"' in h and "at most 4" in h
    assert re.search(r'<button id="history-remove" type="button"[^>]*>Remove selected</button>', h)
    assert re.search(r'<button id="history-clear" type="button"[^>]*>Clear the whole history</button>', h)
    # Checkboxes with an area to touch and full-width buttons on the phone.
    assert re.search(r"table\.hist input\[type=checkbox\] \{ width:20px; height:20px;", HTML), "not the full width of the inputs"
    assert re.search(r"@media \(max-width:480px\) \{ #history-actions button \{[^}]*flex:1 1 100%", HTML)
    assert 'HISTORY_KEY = "qts_backtest_history_v1"' in SCRIPT


def test_history_storage_and_json_are_always_inside_try():
    bt_body = function_body("backtest")
    assert re.search(r"drawChart\(body\);.*?\}\s*catch.*?try \{ rememberBacktest\(body\); \} catch \(e\) \{\}", bt_body, re.S), \
        "the history after the chart, in its own try"
    assert bt_body.index("rememberBacktest(body)") < bt_body.index("costs(q, seq)")
    def body_or_empty(name):   # function_body() does not read signatures with parentheses in default values (historyEntry)
        try:
            return function_body(name)
        except AssertionError:
            return ""
    callers = [n for n in re.findall(r"function (\w*[Hh]istory\w*)\(", SCRIPT) if n != "historyStorage" and "historyStorage()" in body_or_empty(n)]
    assert sorted(callers) == ["clearHistory", "loadHistory", "saveHistory"], callers
    assert SCRIPT.count("historyStorage()") - SCRIPT.count("function historyStorage()") == sum(function_body(n).count("historyStorage()") for n in callers), "call outside these three"
    for name in callers:
        body = function_body(name)
        for m in re.finditer(r"localStorage|JSON\.parse|historyStorage\(\)", body):
            assert "try {" in body[:m.start()], f"{name}: {m.group(0)} outside a try"
    # Outside the history functions localStorage is used only to remove the stale API key, inside a try.
    outside = SCRIPT.replace(function_body("historyStorage"), "")
    code = [l.strip() for l in outside.splitlines() if "localStorage" in l and not l.strip().startswith("//")]
    assert len(code) == 1 and code[0].startswith('try { localStorage.removeItem("qts_api_key");'), code


def test_page_successful_backtest_is_saved_and_a_failed_one_is_not(page):
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      {SAVED}
      await p.backtested(BT()); await p.userRun({hb()});
      const one = saved();
      await p.userRun({{ detail: "broken" }}, 500);
      const still = saved();
      p.change("bt-short", "10"); await p.userRun({hb(short=10)});
      return {{ one, still: still.length, two: saved().map(e => e.params.short_window), count: p.el("history-count").textContent,
               table: p.el("history-table").innerHTML, note: p.el("history-note").hidden, metrics: p.bt().metrics.text }};
    """)
    assert len(u["one"]) == 1 and u["one"][0]["symbol"] == "SPY" and u["one"][0]["curve"][1] == ["2025-03-04", -1.17, -0.01]
    assert u["still"] == 1, "a failed backtest is not saved"
    assert u["two"] == [10, 20], "the most recent on top"
    assert u["count"].startswith("2 runs saved in this browser") and u["note"]
    rows = re.findall(r"<tr[^>]*>.*?</tr>", u["table"], re.S)[1:]
    assert len(rows) == 2 and "SMA 10/50" in text_of(rows[0]) and "simulated data" in text_of(rows[0])
    assert re.search(r'<code title="a{64}">a{8}</code>', rows[0])
    assert "Return %" in u["metrics"]


def test_page_history_survives_a_reload_and_a_repeated_test_replaces_the_old_one(page):
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      {SAVED}
      await p.backtested(BT()); await p.userRun({hb()});
      const first = saved()[0];
      p.advance(60);
      await p.userRun({hb()});
      const after = saved();
      const q = await loaded({{ local: "real", localSaved: {{ "{HKEY}": p.localMap.get("{HKEY}") }} }});
      return {{ first: first.saved_at, after: after.map(e => e.saved_at), ids: [first.id, after[0].id],
               reload: q.el("history-table").innerHTML, count: q.el("history-count").textContent }};
    """)
    assert len(u["after"]) == 1 and u["after"][0] > u["first"], "same run: replaced, with the new time"
    assert u["ids"][0] != u["ids"][1]
    assert "SMA 20/50" in text_of(u["reload"]) and u["count"].startswith("1 run saved")


def test_page_full_quota_drops_the_oldest_then_falls_back_to_memory(page):
    entries = [hist_entry(i) for i in range(6)]
    stored = json.dumps(entries)
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      {SAVED}
      p.quota.chars = {len(stored)};   // seven entries no longer fit: the oldest are removed and it retries
      await p.backtested(BT()); await p.userRun({hb()});
      const trimmed = saved().map(e => e.id);
      const shown1 = p.el("history-table").innerHTML.match(/data-hid="/g).length;
      p.quota.chars = 0;   // nothing fits any more: the history stays in memory, and the page says so
      p.change("bt-short", "11"); await p.userRun({hb(short=11)});
      return {{ trimmed, shown1, kept: saved().map(e => e.id), shown2: p.el("history-table").innerHTML.match(/data-hid="/g).length,
               note: p.el("history-note").textContent, hidden: p.el("history-note").hidden, metrics: p.bt().metrics.text,
               costs: p.sentTo("/api/backtest/costs") }};
    """)
    assert len(u["trimmed"]) == 4 and u["trimmed"][1:] == ["k0-x", "k1-x", "k2-x"], "the oldest removed, the new one kept"
    assert u["shown1"] == 4
    assert u["kept"] == u["trimmed"], "in memory: the browser stays as it was"
    assert u["shown2"] == 5, "in memory the history keeps growing"
    assert not u["hidden"] and "History not saved in this browser: it stays only while the page is open." in u["note"]
    assert "Return %" in u["metrics"] and u["costs"] == 3, "opening and two backtests from the button"


def test_page_denied_storage_keeps_the_history_in_memory_with_a_note(page):
    u = page(f"""
      const p = await loaded({{ local: "denied" }});
      await p.backtested(BT()); await p.userRun({hb()});
      return {{ note: p.el("history-note").textContent, hidden: p.el("history-note").hidden,
               rows: (p.el("history-table").innerHTML.match(/data-hid="/g) || []).length, metrics: p.bt().metrics.text,
               costs: p.sentTo("/api/backtest/costs") }};
    """)
    assert not u["hidden"] and u["note"] == "History not saved in this browser: it stays only while the page is open."
    assert u["rows"] == 1 and "Return %" in u["metrics"] and u["costs"] == 2


def test_page_unreadable_history_is_discarded_and_said(page):
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": "{{not json" }} }});
      {SAVED}
      const gone = saved();
      const note = [p.el("history-note").hidden, p.el("history-note").textContent];
      await p.backtested(BT()); await p.userRun({hb()});
      const q = await loaded({{ local: "real", localSaved: {{ "{HKEY}": JSON.stringify({{ v: 1, entries: [] }}) }} }});
      return {{ gone, note, after: saved().length, other: [q.el("history-note").textContent, q.localMap.has("{HKEY}")] }};
    """)
    assert u["gone"] is None, "the unreadable key is removed"
    assert u["note"] == [False, "History unreadable: started again from scratch."]
    assert u["after"] == 1
    assert u["other"] == ["History unreadable: started again from scratch.", False], "even a JSON that is not a list"


def test_page_two_picked_tests_show_the_side_by_side_table_and_the_chart(page):
    curve2 = [{"date": "2025-03-04", "equity": 10100, "benchmark": 9999.46}, {"date": "2025-03-06", "equity": 10250, "benchmark": 11500}]
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      {PICK}
      await p.backtested(BT()); await p.userRun({hb()});
      p.change("bt-short", "10"); await p.userRun({hb(short=10, curve=curve2, total=2.5)});
      {OPEN_HISTORY}
      const ids = JSON.parse(p.localMap.get("{HKEY}")).map(e => e.id);
      pick(ids[1]);
      const one = {{ hidden: p.el("history-compare").hidden, chart: p.historyChart().live, focus: p.ctx.document.activeElement.id }};
      pick(ids[0]);
      return {{ one, hidden: p.el("history-compare").hidden, cmp: p.el("history-cmp").innerHTML, warn: p.el("history-warn").innerHTML,
               chart: p.historyChart(), table: p.el("history-table").innerHTML, equity: p.chart().live, ids }};
    """)
    assert u["one"]["hidden"] and u["one"]["chart"] == 0, "with a single run there is no comparison"
    assert u["one"]["focus"] == "hist-pick-" + u["ids"][1], "focus stays on the checkbox just ticked"
    assert not u["hidden"]
    cmp = u["cmp"]
    heads = re.findall(r'<th scope="col"[^>]*>(.*?)</th>', cmp)
    assert text_of(heads[1]).startswith("Run 1") and "SMA 20/50" in text_of(heads[1]) and "SMA 10/50" in text_of(heads[2])
    assert re.search(r'<th scope="row"[^>]*>Return %</th><td class="pos">\+1.06</td><td class="pos">\+2.50</td>', cmp)
    assert '<p class="scroll-hint" aria-hidden="true">' in cmp
    assert "simulated data" in text_of(u["warn"]) and "different data" not in text_of(u["warn"])
    ch = u["chart"]
    assert ch["live"] == 1 and ch["type"] == "line" and u["equity"] == 1, "the equity chart stays"
    assert ch["labels"] == ["2025-03-03", "2025-03-04", "2025-03-05", "2025-03-06"]
    data = [d["data"] for d in ch["datasets"]]
    assert data[0] == [0, -1.17, 1.06, None] and data[1] == [None, 1, None, 2.5]
    assert all(d["spanGaps"] is True and d["radius"] == 0 for d in ch["datasets"])
    assert ch["datasets"][0]["dash"] != ch["datasets"][1]["dash"] and ch["datasets"][0]["color"] != ch["datasets"][1]["color"]
    assert len(ch["datasets"]) == 3 and ch["datasets"][2]["label"].startswith("Buy & Hold") and ch["datasets"][2]["color"] == "#9ca3af"
    assert "Run 1" in ch["aria"] and "+1.06%" in ch["aria"] and "+2.50%" in ch["aria"]
    assert ch["tick"] == "-1.5%" and ch["tip"] == "Run 1: +2.35%"
    assert re.search(r'<input type="checkbox" id="hist-pick-[^"]+" data-hid="[^"]+" checked', u["table"])


def test_page_fifth_checkbox_is_disabled_after_four(page):
    stored = json.dumps([hist_entry(i) for i in range(5)])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      {PICK}
      {OPEN_HISTORY}
      for (const i of [0, 1, 2, 3]) pick("k" + i + "-x");
      const html = p.el("history-table").innerHTML;
      pick("k4-x");
      const cols = (p.el("history-cmp").innerHTML.match(/<th scope="col"/g) || []).length;
      pick("k1-x", false);
      return {{ html, cols, after: p.el("history-table").innerHTML, limit: p.el("history-limit").textContent,
               lines: p.historyChart().datasets.length }};
    """)
    boxes = re.findall(r"<input [^>]*>", u["html"])
    assert len(boxes) == 5 and all('aria-describedby="history-limit"' in b for b in boxes)
    assert all('aria-label="' in b for b in boxes)
    fifth = [b for b in boxes if 'data-hid="k4-x"' in b][0]
    assert " disabled" in fifth and " checked" not in fifth
    assert all(" disabled" not in b for b in boxes if 'data-hid="k4-x"' not in b)
    assert u["cols"] == 5, "metric + 4 runs: the fifth does not fit"
    assert " disabled" not in re.search(r'<input [^>]*data-hid="k4-x"[^>]*>', u["after"]).group(0), "once one is removed, the fifth can be chosen"
    assert "at most 4" in u["limit"]
    assert u["lines"] == 3 + 1


def test_page_different_data_fingerprints_are_warned(page):
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      {PICK}
      await p.backtested(BT()); await p.userRun({hb(warn=False)});
      p.change("bt-short", "10"); await p.userRun({hb(short=10, sha=SHA_B, warn=False)});
      {OPEN_HISTORY}
      JSON.parse(p.localMap.get("{HKEY}")).forEach(e => pick(e.id));
      return {{ warn: p.el("history-warn").innerHTML, lines: p.historyChart().datasets.map(d => d.label) }};
    """)
    w = text_of(u["warn"])
    assert "different data" in w and "comparison between non-homogeneous runs" in w and "simulated data" not in w
    assert 'class="badge warn"' in u["warn"]
    assert sum(l.startswith("Buy & Hold") for l in u["lines"]) == 2, "one Buy & Hold per fingerprint"


def test_page_deleting_asks_first_and_moves_the_focus_to_the_summary(page):
    stored = json.dumps([hist_entry(i) for i in range(3)])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }}, confirmAnswer: false }});
      {SAVED} {PICK}
      {OPEN_HISTORY}
      pick("k0-x"); pick("k2-x");
      p.el("history-remove").click(); await p.settle();
      const refused = {{ ids: saved().map(e => e.id), asked: p.asked.slice(), status: p.el("history-status").textContent }};
      p.net.confirm = true;
      p.el("history-remove").click(); await p.settle();
      const removed = {{ ids: saved().map(e => e.id), status: p.el("history-status").textContent, focus: p.ctx.document.activeElement.id,
                        cmp: p.el("history-compare").hidden }};
      p.net.confirm = false; p.el("history-clear").click(); await p.settle();
      const kept = saved().length;
      p.net.confirm = true; p.el("history-clear").click(); await p.settle();
      return {{ refused, removed, kept, cleared: p.localMap.has("{HKEY}"), status: p.el("history-status").textContent,
               focus: p.ctx.document.activeElement.id, count: p.el("history-count").textContent, asked: p.asked }};
    """)
    assert u["refused"]["ids"] == ["k0-x", "k1-x", "k2-x"] and u["refused"]["status"] == "", "Cancel removes nothing"
    assert u["refused"]["asked"] == ["Remove the 2 chosen runs from this browser's history?"]
    assert u["removed"]["ids"] == ["k1-x"] and u["removed"]["focus"] == "history-status" and u["removed"]["cmp"]
    assert u["removed"]["status"] == "2 runs removed from the history: 1 left."
    assert u["kept"] == 1
    assert u["cleared"] is False and u["status"] == "History cleared." and u["focus"] == "history-status"
    assert u["count"].startswith("No backtest saved")
    assert u["asked"][-1] == "Delete the whole backtest history of this browser? This cannot be undone."


def test_page_history_text_from_storage_is_never_markup(page):
    bad = hist_entry(1, symbol="<img src=x>", interval='"><b>', period="<i>2y",
                     params={"execution": "<script>x()</script>"}, data_source="<u>mock",
                     assumptions={"period_start": "<svg onload=1>", "period_end": "2026-11-27"},
                     curve=[["<b>2025</b>", 1, 2], ["2025-03-04", 2, 3]])
    other = hist_entry(2, engine="<marquee>")
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(json.dumps([bad, other]))} }} }});
      {PICK}
      {OPEN_HISTORY}
      pick("k1-x"); pick("k2-x");
      return {{ html: [p.el("history-table").innerHTML, p.el("history-cmp").innerHTML, p.el("history-warn").innerHTML].join("\\n"),
               chart: p.historyChart() }};
    """)
    h = u["html"]
    for raw in ("<img", "<b>", "<i>", "<script", "<u>", "<svg", "<marquee", '"><b>'):
        assert raw not in h, raw
    assert "&lt;img src=x&gt;" in h and "&lt;script&gt;x()&lt;/script&gt;" in h
    assert "<b>2025</b>" in u["chart"]["labels"], "the chart labels are text for Chart.js (canvas), not markup"


def test_page_history_errors_never_stop_backtest_costs_and_studies(page):
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      p.run("historyEntry = () => {{ throw new Error('broken history'); }}; drawHistory = () => {{ throw new Error('broken view'); }};");
      await p.backtested(BT());
      p.el("study-holdout").open = true;
      await p.userRun({hb()});
      await p.settle();
      return {{ metrics: p.bt().metrics.text, params: p.bt()["bt-params"].text, costs: p.sentTo("/api/backtest/costs"),
               studies: p.sentTo("/api/backtest/holdout"), chart: p.chart().live }};
    """)
    assert "Return %" in u["metrics"] and u["params"].startswith("Results for")
    assert u["costs"] == 2 and u["studies"] == 1 and u["chart"] == 1


def test_page_history_shows_nothing_to_compare_without_chartjs(page):
    stored = json.dumps([hist_entry(i) for i in range(2)])
    u = page(f"""
      const p = await loaded({{ local: "real", chartLib: false, localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      {PICK}
      {OPEN_HISTORY}
      pick("k0-x"); pick("k1-x");
      return {{ note: p.el("history-chart-note").textContent, hidden: p.el("history-chart-note").hidden,
               aria: p.el("history-chart").getAttribute("aria-label"), table: p.el("history-cmp").innerHTML.length > 0 }};
    """)
    assert not u["hidden"] and u["note"].startswith("Comparison chart not available")
    assert "no chart drawn" in u["aria"] and u["table"]


def test_the_two_smoke_scripts_share_the_same_history_check():
    blocks = []
    for name in ("smoke_dashboard.sh", "smoke_static.sh"):
        text = (ROOT / "tools" / name).read_text(encoding="utf-8")
        m = re.search(r"^# Backtest history in the browser[.:] .*?^check_history\(\) \{.*?^\}\n", text, re.S | re.M)
        assert m, f"history block not found in {name}"
        blocks.append(m.group(0))
        assert re.search(r'^  check_history "\[\$W×\$H\]" "\$W" ', text, re.M), f"{name}: check_history not called for each window"
    assert blocks[0] == blocks[1]
    # The JavaScript sits between single quotes in bash: no single quotes inside.
    js_text = re.search(r"HISTORY_LOOK='(.*?)'\n", blocks[0], re.S).group(1)
    assert "'" not in js_text and "localStorage" in js_text and "Chart.getChart" in js_text
    assert "await backtest()" not in js_text and js_text.count("await backtest(true)") == 3, "only the person's backtests are saved"


# ------------------------------------------- Training and test with the genetic search
GENETIC = {**HOLDOUT, "method": "genetic", "chosen_index": 0, "candidates_count": 91,
           "genetic": {"seed": 7, "population": 16, "generations": 10, "elite": 2, "tournament": 3, "mutation_rate": 0.2,
                       "space": {"short_window": [5, 50], "long_window": [50, 200]}, "history": [0.1, 0.2],
                       "evaluations": 91, "valid": 91, "shown": 20}}


@needs_node
def test_check_holdout_sends_method_and_seed_only_with_the_genetic_search():
    u = run_js("""[checkHoldout("grid", "abc"), checkHoldout("genetic", " 7 "), checkHoldout("genetic", "0"),
                   checkHoldout("genetic", "4294967295"), checkHoldout("genetic", "4294967296"), checkHoldout("genetic", "-1"),
                   checkHoldout("genetic", "1,5"), checkHoldout("genetic", ""), checkHoldout("other", "x")]""")
    assert u[0] == {"value": {}} and u[8] == {"value": {}}, "grid: the usual request, the seed does not matter"
    assert u[1] == {"value": {"method": "genetic", "seed": "7"}}
    assert u[2]["value"]["seed"] == "0" and u[3]["value"]["seed"] == "4294967295"
    for bad in u[4:8]:
        assert bad == {"error": "Seed: enter a whole number between 0 and 4294967295.", "field": "ho-seed"}, bad


def test_holdout_panel_has_the_method_and_the_seed():
    box = re.search(r'<details id="study-holdout"[^>]*>(.*?)</details>', HTML, re.S).group(1)
    row = re.search(r'<div class="row study-controls">(.*?)</div>', box, re.S)
    assert row and '<select id="ho-method"' in row.group(1)
    assert re.search(r'<input id="ho-seed" type="text" inputmode="numeric" autocomplete="off"[^>]*value="12345"', row.group(1))
    assert row.start() < box.index('id="study-holdout-body"')
    assert 'fillSelect("ho-method", { grid: "Pairs grid", genetic: "Genetic search (fixed seed)" }, "grid", false)' in SCRIPT


def test_page_genetic_holdout_sends_method_and_seed_and_grid_sends_neither(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-holdout"); await p.settle();
      const grid = p.query("/api/backtest/holdout");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      const seedOff = p.el("ho-seed").disabled;
      p.change("ho-method", "genetic"); await p.settle();
      const gen = p.query("/api/backtest/holdout");
      const seedOn = p.el("ho-seed").disabled;
      await p.respond("/api/backtest/holdout", 200, {json.dumps(GENETIC)});
      const html = p.el("study-holdout-body").innerHTML;
      p.el("ho-seed").focus(); p.change("ho-seed", " 7 "); await p.settle();
      const seven = p.query("/api/backtest/holdout");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(GENETIC)});
      // Wrong seed: field marked, no request.
      const before = p.sentTo("/api/backtest/holdout");
      p.el("ho-seed").focus(); p.change("ho-seed", "12,5"); await p.settle();
      const bad = {{ sent: p.sentTo("/api/backtest/holdout") - before, invalid: p.el("ho-seed").getAttribute("aria-invalid"),
                    text: p.el("study-holdout-body").textContent }};
      p.change("ho-method", "grid"); await p.settle();
      const back = p.query("/api/backtest/holdout");
      return {{ grid, gen, seven, back, bad, html, seedOff, seedOn, valid: p.el("ho-seed").getAttribute("aria-invalid") }};
    """)
    assert u["grid"] == FIRST_QUERY and u["back"] == FIRST_QUERY, "grid: the usual request"
    assert u["gen"] == {**FIRST_QUERY, "method": "genetic", "seed": "12345"}
    assert u["seven"] == {**FIRST_QUERY, "method": "genetic", "seed": "7"}
    assert u["bad"] == {"sent": 0, "invalid": "true", "text": "Error: Seed: enter a whole number between 0 and 4294967295."}
    assert u["valid"] is None, "with the grid the seed does not matter: no sign"
    assert u["seedOff"] is True and u["seedOn"] is False, "the seed is written only with the genetic search"
    h = text_of(u["html"])
    assert ("Genetic search on the training set only: 16 individuals × 10 generations, seed 7, 91 combinations evaluated, "
            "short SMAs 5–50, long 50–200.") in h
    assert "Best combinations evaluated (top 20)" in h and "Candidates: 91" in h
    assert "usable on the training set (0 of 91)" in h, "all the valid combinations counted, not the 20 shown"
    assert "This server has no genetic search" not in h


def test_page_genetic_asked_to_an_old_server_says_it_used_the_grid(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.change("ho-method", "genetic");
      p.el("study-holdout").open = true; p.el("study-holdout").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      return p.el("study-holdout-body").innerHTML;
    """)
    h = text_of(u)
    assert "This server has no genetic search: result with the grid." in h
    assert "Genetic search on the training set only" not in h and "Best combinations" not in h


def test_page_seed_rejected_by_the_server_marks_the_seed_field(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      p.change("ho-method", "genetic");
      p.el("study-holdout").open = true; p.el("study-holdout").listeners.toggle.forEach(f => f({})); await p.settle();
      await p.respond("/api/backtest/holdout", 422, { detail: "seed must be an integer between 0 and 4294967295, received '99999999999'" });
      return { text: p.el("study-holdout-body").textContent, invalid: p.el("ho-seed").getAttribute("aria-invalid") };
    """)
    assert u["invalid"] == "true"
    assert u["text"].startswith("Error: “Seed” must be an integer between 0 and 4294967295") and "Fix the marked field" in u["text"]


# ------------------------------------------- History: fixes after the review
def test_page_only_backtests_asked_by_the_person_are_saved(page):
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      {SAVED}
      await p.backtested({hb()});                 // the backtest that starts by itself on opening
      const opening = saved();
      p.el("bt-bot").click(); await p.settle();   // «Use the bot configuration»
      await p.backtested({hb()});
      const bot = saved();
      p.change("bt-short", "10"); await p.userRun({hb(short=10)});
      return {{ opening, bot: bot && bot.length, button: saved().map(e => e.params.short_window) }};
    """)
    assert u["opening"] is None, "opening the page does not fill the history"
    assert u["bot"] == 1 and u["button"] == [10, 20]


def test_backtest_remembers_only_when_asked():
    body = function_body("backtest")
    assert re.search(r"if \(save\) \{ try \{ rememberBacktest\(body\); \} catch \(e\) \{\} \}", body)
    assert re.search(r"async function backtest\(byUser = false, save = byUser === true\)", SCRIPT)
    assert "backtest(false, true);" in function_body("useBotConfig")
    assert re.search(r"refresh\(\); backtest\(\); setInterval", SCRIPT), "on opening: without saving"


@needs_node
def test_history_compare_keeps_one_buy_and_hold_per_data_and_period():
    a = hist_entry(1, assumptions={"period_start": "2025-03-03"},
                   curve=[["d1", 0, 0], ["d3", 1, 1], ["d5", 2, 2]])
    b = hist_entry(2, assumptions={"period_start": "2025-04-01"},
                   curve=[["d2", 5, 10], ["d4", 6, 11], ["d5", 7, 12]])
    c = hist_entry(3, assumptions={"period_start": "2025-03-03"}, curve=[["d1", 3, 0], ["d5", 4, 2]])
    u = run_js(f"historyCompare({json.dumps([a, b, c])}).chart")
    bench = [l for l in u["lines"] if l["bench"]]
    assert [l["data"] for l in bench] == [[0, None, 1, None, 2], [None, 10, None, 11, 12]], "no zig-zag line"
    assert "run 1 and 3" in bench[0]["label"] and "run 2" in bench[1]["label"]
    # Same data and period, but different costs and execution: Buy & Hold pays commissions and slippage like the strategy.
    d = hist_entry(4, params={"execution": "close", "fee_bps": 0}, curve=[["d1", 0, 0], ["d2", 1, 1]])
    e = hist_entry(5, params={"execution": "next_open", "fee_bps": 50}, curve=[["d1", 0, -0.5], ["d2", 1, 0.4]])
    f = hist_entry(6, params={"execution": "next_open", "fee_bps": 50, "slippage_bps": 10}, curve=[["d1", 0, -0.6], ["d2", 1, 0.3]])
    v = run_js(f"historyCompare({json.dumps([d, e, f])}).chart")
    assert [l["data"] for l in v["lines"] if l["bench"]] == [[0, 1], [-0.5, 0.4], [-0.6, 0.3]], "one Buy & Hold per costs and execution"


def test_page_storage_event_reloads_the_history_and_keeps_the_picks(page):
    stored = json.dumps([hist_entry(i) for i in range(2)])
    three = json.dumps([hist_entry(9), hist_entry(0), hist_entry(1)])
    only_nine = json.dumps([hist_entry(9)])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      {PICK}
      {OPEN_HISTORY}
      pick("k0-x"); pick("k1-x");
      const rows = () => (p.el("history-table").innerHTML.match(/data-hid="/g) || []).length;
      p.localMap.set("{HKEY}", {json.dumps(three)});
      await p.emit("storage", {{ key: "other_key" }});
      const other = rows();
      await p.emit("storage", {{ key: "{HKEY}" }});
      const keyed = {{ rows: rows(), checked: (p.el("history-table").innerHTML.match(/ checked/g) || []).length, cmp: p.el("history-compare").hidden }};
      p.localMap.set("{HKEY}", {json.dumps(only_nine)});
      await p.emit("storage", {{ key: null }});
      const cleared = {{ rows: rows(), checked: (p.el("history-table").innerHTML.match(/ checked/g) || []).length, cmp: p.el("history-compare").hidden }};
      // In memory (finite space): the event does not touch the page's history.
      p.quota.chars = 0; await p.backtested(BT()); await p.userRun({hb()});
      const mem = rows();
      p.localMap.set("{HKEY}", {json.dumps(stored)});
      await p.emit("storage", {{ key: "{HKEY}" }});
      return {{ other, keyed, cleared, mem, after: rows() }};
    """)
    assert u["other"] == 2, "another key does not count"
    assert u["keyed"] == {"rows": 3, "checked": 2, "cmp": False}
    assert u["cleared"] == {"rows": 1, "checked": 0, "cmp": True}
    assert u["mem"] == 2 and u["after"] == 2


def test_page_unreadable_entries_are_counted_and_notes_go_away_after_a_good_save(page):
    stored = json.dumps([hist_entry(1), hist_entry(2, v=9), "x"])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      const first = [p.el("history-note").hidden, p.el("history-note").textContent];
      await p.backtested(BT()); await p.userRun({hb()});
      const after = [p.el("history-note").hidden, p.el("history-note").textContent];
      const q = await loaded({{ local: "real", localSaved: {{ "{HKEY}": "broken" }} }});
      const broken = q.el("history-note").textContent;
      await q.backtested(BT()); await q.userRun({hb()});
      return {{ first, after, broken, fixed: [q.el("history-note").hidden, q.el("history-note").textContent] }};
    """)
    assert u["first"] == [False, "2 unreadable entries discarded."]
    assert u["after"] == [True, ""], "after a successful save the history is clean"
    assert u["broken"] == "History unreadable: started again from scratch."
    assert u["fixed"] == [True, ""]


def test_page_trimmed_note_goes_away_after_the_next_full_save(page):
    stored = json.dumps([hist_entry(i) for i in range(6)])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      p.quota.chars = {len(stored)};
      await p.backtested(BT()); await p.userRun({hb()});
      const trimmed = p.el("history-note").textContent;
      p.quota.chars = Infinity;
      p.change("bt-short", "11"); await p.userRun({hb(short=11)});
      return {{ trimmed, after: [p.el("history-note").hidden, p.el("history-note").textContent] }};
    """)
    assert u["trimmed"] == "Browser storage full: the oldest runs were removed from the history."
    assert u["after"] == [True, ""]


@needs_node
def test_saved_at_must_be_a_strict_iso_time():
    good = hist_entry(1)
    cases = ["2026-12-01T10:00:00.000Z", "2026-12-01T10:00:00Z", "2026-12-01", "Tue Dec 01 2026 10:00:00", "2026-02-30T10:00:00Z",
             "2026-12-01T10:00:00+01:00", " 2026-12-01T10:00:00Z"]
    u = run_js(f"{json.dumps(cases)}.map(s => historySanitize([{{ ...{json.dumps(good)}, saved_at: s }}]).entries.length)")
    assert u == [1, 1, 0, 0, 0, 0, 0]


def test_page_repeated_picked_test_stays_picked(page):
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      {PICK}
      await p.backtested(BT()); await p.userRun({hb()});
      p.change("bt-short", "10"); await p.userRun({hb(short=10)});
      {OPEN_HISTORY}
      const ids = JSON.parse(p.localMap.get("{HKEY}")).map(e => e.id);
      pick(ids[1]); pick(ids[0]);
      p.change("bt-short", "20"); await p.userRun({hb()});
      const now = JSON.parse(p.localMap.get("{HKEY}")).map(e => e.id);
      return {{ ids, now, picked: p.run("historyPicked"), cmp: p.el("history-compare").hidden,
               heads: (p.el("history-cmp").innerHTML.match(/<th scope="col">Run \\d/g) || []).length }};
    """)
    assert u["now"][0] != u["ids"][1] and u["now"][1] == u["ids"][0]
    assert u["picked"] == [u["now"][0], u["ids"][0]], "the redone run stays ticked, in its place"
    assert u["cmp"] is False and u["heads"] == 2


def test_page_group_rows_of_the_comparison_keep_their_name_on_the_left(page):
    stored = json.dumps([hist_entry(i) for i in range(2)])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      {PICK}
      {OPEN_HISTORY}
      pick("k0-x"); pick("k1-x");
      return p.el("history-cmp").innerHTML;
    """)
    assert '<tr class="grp"><th scope="rowgroup">Metrics</th><td colspan="2"></td></tr>' in u
    narrow = re.search(r"@media \(max-width:480px\) \{ #history-actions button \{[^}]*\}(.*?)\}\n", HTML).group(1)
    assert "#history-cmp tr.grp th" in narrow
    assert re.search(r"#history-cmp table th\[scope=row\], #history-cmp table th:first-child \{ position:sticky; left:0;", HTML)


def test_page_holdout_method_labels_seed_changes_and_static_note(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const labels = p.el("ho-method").options.map(o => o.textContent);
      p.el("study-holdout").open = true; p.el("study-holdout").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      const n = () => p.sentTo("/api/backtest/holdout");
      // With the grid the seed does not matter: changing it sends nothing; then «genetic» sends a single request.
      p.el("ho-seed").focus(); p.change("ho-seed", "7"); await p.settle();
      const gridSeed = n();
      p.change("ho-method", "genetic"); await p.settle();
      const gen = [n(), p.query("/api/backtest/holdout").seed];
      await p.respond("/api/backtest/holdout", 200, {json.dumps(GENETIC)});
      // Same seed as before: no extra request; a new seed: one.
      p.el("ho-seed").focus(); p.change("ho-seed", " 7 "); await p.settle();
      const same = n();
      p.el("ho-seed").focus(); p.change("ho-seed", "8"); await p.settle();
      return {{ labels, gridSeed, gen, same, eight: n() }};
    """)
    assert u["labels"] == ["Pairs grid", "Genetic search (fixed seed)"]
    assert u["gridSeed"] == 1 and u["gen"] == [2, "7"] and u["same"] == 2 and u["eight"] == 3
    note = re.search(r'id="ho-method-note"[^>]*>(.*?)</div>', HTML).group(1)
    assert "serverless site the page freezes for a few seconds during the genetic search." in note


def test_page_genetic_space_history_and_no_valid_combination(page):
    narrow = {**GENETIC, "genetic": {**GENETIC["genetic"], "space": {"short_window": [5, 49], "long_window": [60, 200]},
                                     "history": [None, None, 0.2]}}
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.change("ho-method", "genetic");
      p.el("study-holdout").open = true; p.el("study-holdout").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/holdout", 200, {json.dumps(narrow)});
      const html = p.el("study-holdout-body").innerHTML;
      p.el("ho-seed").focus(); p.change("ho-seed", "9"); await p.settle();
      await p.respond("/api/backtest/holdout", 422, {{ detail: "No valid combination found by the genetic search: widen the ranges of short_windows and long_windows (short < long is required) or change the seed." }});
      return {{ html, text: p.el("study-holdout-body").textContent, invalid: p.el("ho-seed").getAttribute("aria-invalid") }};
    """)
    assert "short SMAs 5–49, long 60–200." in text_of(u["html"]), "the real ranges of the search, from genetic.space"
    assert u["text"].startswith("Error: No valid combination found by the genetic search: try another “Seed” "
                                "(the SMAs tried are the default ones).")
    assert "short_windows" not in u["text"] and "seed" not in u["text"] and u["invalid"] == "true"


# ------------------------------------------- Last fixes
def test_page_clear_all_leaves_memory_mode_and_its_notes(page):
    stored = json.dumps([hist_entry(1), hist_entry(2, v=9)])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      p.quota.chars = 0;
      await p.backtested(BT()); await p.userRun({hb()});
      const before = p.el("history-note").textContent;
      p.el("history-clear").click(); await p.settle();
      const after = {{ has: p.localMap.has("{HKEY}"), hidden: p.el("history-note").hidden, note: p.el("history-note").textContent,
                      memory: p.run("historyMemory") }};
      p.quota.chars = Infinity;
      p.change("bt-short", "10"); await p.userRun({hb(short=10)});
      return {{ before, after, saved: JSON.parse(p.localMap.get("{HKEY}")).length }};
    """)
    assert "History not saved" in u["before"] and "unreadable entry" in u["before"]
    assert u["after"] == {"has": False, "hidden": True, "note": "", "memory": False}, "the browser answers: memory mode is left"
    assert u["saved"] == 1, "after the clearing the history is saved in the browser again"


def test_page_clear_all_with_storage_denied_stays_in_memory(page):
    u = page(f"""
      const p = await loaded({{ local: "denied" }});
      await p.backtested(BT()); await p.userRun({hb()});
      p.el("history-clear").click(); await p.settle();
      return {{ note: p.el("history-note").textContent, rows: (p.el("history-table").innerHTML.match(/data-hid=/g) || []).length,
               status: p.el("history-status").textContent }};
    """)
    assert u == {"note": "History not saved in this browser: it stays only while the page is open.", "rows": 0, "status": "History cleared."}


def test_page_dropped_count_is_replaced_not_added(page):
    one = json.dumps([hist_entry(1), hist_entry(2, v=9)])
    two = json.dumps([hist_entry(1), hist_entry(2, v=9), "x"])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(one)} }} }});
      const first = p.el("history-note").textContent;
      p.localMap.set("{HKEY}", {json.dumps(two)});
      await p.emit("storage", {{ key: "{HKEY}" }});
      const second = p.el("history-note").textContent;
      p.localMap.set("{HKEY}", "broken");
      await p.emit("storage", {{ key: "{HKEY}" }});
      return [first, second, p.el("history-note").textContent];
    """)
    assert u == ["1 unreadable entry discarded.", "2 unreadable entries discarded.", "History unreadable: started again from scratch."]


def test_page_seed_then_grid_sends_one_request_and_seed_then_elsewhere_sends_one(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const doc = p.ctx.document, seed = p.el("ho-seed"), menu = p.el("ho-method");
      const n = () => p.sentTo("/api/backtest/holdout");
      const fire = (el, type, ev = {{}}) => (el.listeners[type] || []).forEach(f => f(ev));
      // Leaving the field as in the browser: change with focus already elsewhere, then focusout with relatedTarget.
      const leave = async (value, to) => {{ seed.value = value; doc.activeElement = null; fire(seed, "change");
        fire(seed, "focusout", {{ relatedTarget: to }}); if (to) to.focus(); await p.settle(); }};
      p.change("ho-method", "genetic");
      p.el("study-holdout").open = true; fire(p.el("study-holdout"), "toggle"); await p.settle();
      await p.respond("/api/backtest/holdout", 200, {json.dumps(GENETIC)});
      const start = n();
      // 1) seed changed, then the menu: no request until the menu changes; with the grid just one.
      await leave("8", menu);
      const waiting = n() - start;
      p.change("ho-method", "grid"); await p.settle();
      const grid = [n() - start, p.query("/api/backtest/holdout")];
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      // 2) seed changed and leaving elsewhere (Tab to another field): one genetic request with the new seed.
      p.change("ho-method", "genetic"); await p.settle();
      await p.respond("/api/backtest/holdout", 200, {json.dumps(GENETIC)});
      const mid = n();
      await leave("9", p.el("bt-run"));
      const elsewhere = [n() - mid, p.query("/api/backtest/holdout").seed];
      await p.respond("/api/backtest/holdout", 200, {json.dumps(GENETIC)});
      // 3) seed changed, focus on the menu, the menu stays as it is: on leaving the menu the study uses the new seed.
      const mid2 = n();
      await leave("10", menu);
      const kept = n() - mid2;
      doc.activeElement = null; fire(menu, "focusout", {{ relatedTarget: null }}); await p.settle();
      const menuLeft = [n() - mid2, p.query("/api/backtest/holdout").seed];
      await p.respond("/api/backtest/holdout", 200, {json.dumps(GENETIC)});
      // 4) Enter in the field (focus stays there): a request at once.
      const mid3 = n();
      seed.focus(); p.change("ho-seed", "11"); await p.settle();
      return {{ waiting, grid, elsewhere, kept, menuLeft, enter: [n() - mid3, p.query("/api/backtest/holdout").seed] }};
    """)
    assert u["waiting"] == 0
    assert u["grid"] == [1, FIRST_QUERY], "seed then grid: a single request, the grid"
    assert u["elsewhere"] == [1, "9"]
    assert u["kept"] == 0 and u["menuLeft"] == [1, "10"]
    assert u["enter"] == [1, "11"]


# --------------------------------------------- Background calculations, repeatable data, calendars
# With the server the studies go through POST /api/jobs and then poll the status; «Redo
# with the same data» sends `dataset=<fingerprint>`; exchange calendar and block on recent gaps.
JOB_ID = "Jx_" + "a1-" * 6 + "b"
assert len(JOB_ID) == 22
STATS = {"enabled": True, "runner": "process", "running": False, "queued": 0, "max_queued": 3, "timeout_seconds": 120,
         "result_ttl_seconds": 600}
SUBMIT = {"id": JOB_ID, "kind": "holdout", "status": "queued", "queue_position": 1, "created_at": "2026-12-09T10:00:00+00:00",
          "timeout_seconds": 120, "poll_after_seconds": 1, "status_url": f"/api/jobs/{JOB_ID}", "cancel_url": f"/api/jobs/{JOB_ID}/cancel"}
JOB = {"id": JOB_ID, "kind": "holdout", "status": "queued", "phase": "queued", "queue_position": 1, "created_at": SUBMIT["created_at"],
       "started_at": None, "finished_at": None, "elapsed_seconds": None, "timeout_seconds": 120, "progress": None, "error": None,
       "result": None, "expires_at": None, "poll_after_seconds": 1}
# Opens a studies box as the user does; `jobsUp` answers /api/jobs/stats with the jobs on.
JOBS_JS = f"""
const STATS = {json.dumps(STATS)}, SUBMIT = {json.dumps(SUBMIT)}, JOB = (x = {{}}) => ({{ ...{json.dumps(JOB)}, ...x }});
const openBox = async (p, id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); await p.settle(); }};
const jobsUp = async (p) => p.respond("/api/jobs/stats", 200, STATS);
const poll = async (p, body, status = 200) => {{ await p.fireTimersOf(1000); await p.fireTimersOf(2000);
  await p.respond("/api/jobs/{JOB_ID}", status, body); }};
const live = (p, box) => {{ const b = p.el(box + "-body"); const s = b.children.find(c => c.attrs.role === "status");
  return {{ phase: s ? s.textContent : null, text: b.textContent, button: b.querySelector("button") && b.querySelector("button").textContent,
           label: b.querySelector("button") && b.querySelector("button").attrs["aria-label"] }}; }};
"""


def test_studies_use_background_jobs_when_the_server_has_them(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      await openBox(p, "study-holdout");
      const before = p.sentTo("/api/backtest/holdout");
      await jobsUp(p);
      const post = p.calls.filter(c => c.url.includes("/api/jobs?"));
      const sent = {{ n: post.length, method: post[0].opts.method, headers: post[0].opts.headers, q: p.query("/api/jobs?") }};
      await p.respond("/api/jobs?", 202, SUBMIT);
      const queued = live(p, "study-holdout");
      // One write of the announced region per phase: the seconds change only the counter.
      const span = p.el("study-holdout-body").children.find(c => c.attrs.role === "status");
      let writes = 0; const desc = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(span), "textContent");
      Object.defineProperty(span, "textContent", {{ get() {{ return desc.get.call(this); }}, set(v) {{ writes++; desc.set.call(this, v); }} }});
      await poll(p, JOB({{ phase: "waiting", queue_position: 0 }}));
      const waiting = live(p, "study-holdout");
      await poll(p, JOB({{ status: "running", phase: "computing", queue_position: null, elapsed_seconds: 3.4, started_at: "x" }}));
      const c1 = live(p, "study-holdout");
      await poll(p, JOB({{ status: "running", phase: "computing", queue_position: null, elapsed_seconds: 12.9, started_at: "x" }}));
      const c2 = live(p, "study-holdout");
      const timers = p.timers();
      await poll(p, JOB({{ status: "done", phase: null, result: {json.dumps(HOLDOUT)} }}));
      const html = p.el("study-holdout-body").innerHTML;
      // The same study with GET (older server): same HTML.
      const g = await loaded();
      await g.backtested(BT());
      await openBox(g, "study-holdout");
      await g.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      return {{ before, sent, queued, waiting, c1, c2, writes, timers, html, get: g.el("study-holdout-body").innerHTML,
               busy: p.el("study-holdout").getAttribute("aria-busy"), stats: p.sentTo("/api/jobs/stats"),
               getCalls: p.sentTo("/api/backtest/holdout") }};
    """)
    assert u["before"] == 0, "with jobs there is no study GET"
    assert u["sent"]["n"] == 1 and u["sent"]["method"] == "POST" and u["sent"]["headers"] == {}, "without a key: no header (no preflight)"
    assert u["sent"]["q"] == {"kind": "holdout", **FIRST_QUERY}
    assert u["queued"]["text"] == "Queued: 1 calculation before yours…Cancel" and u["queued"]["phase"] == "Queued: 1 calculation before yours…"
    assert u["queued"]["button"] == "Cancel" and u["queued"]["label"] == "Cancel: Training and test"
    assert u["waiting"]["phase"] == "Waiting for another study to finish…"
    assert u["c1"]["text"] == "Calculation in progress for 3 s (maximum 120 s)…Cancel" and u["c1"]["phase"] == "Calculation in progress"
    assert u["c2"]["text"] == "Calculation in progress for 12 s (maximum 120 s)…Cancel"
    assert u["writes"] == 2, "the live region is rewritten only when the phase changes (waiting, computing), not every second"
    assert u["html"] == u["get"] and "chose SMA 5/50 on the training set only" in text_of(u["html"])
    assert u["busy"] == "false" and u["stats"] == 1 and u["getCalls"] == 0


def test_job_progress_texts():
    got = run_js("""[jobText({ status: "queued", phase: "queued", queue_position: 0 }), jobText({ status: "queued", phase: "queued", queue_position: 3 }),
      jobText({ status: "queued", phase: "waiting", queue_position: 0 }),
      jobText({ status: "running", phase: "loading", progress: { done: 2, total: 6, unit: "symbols" } }),
      jobText({ status: "running", phase: "loading", progress: null }),
      jobText({ status: "running", phase: "computing", elapsed_seconds: 61.7, timeout_seconds: 120 }),
      jobText({ status: "running", phase: "computing", elapsed_seconds: null, timeout_seconds: 120 }),
      jobText({ status: "running", phase: "computing", elapsed_seconds: "<b>", timeout_seconds: "x" })]""")
    assert got == [["Queued: yours is next…", ""], ["Queued: 3 calculations before yours…", ""],
                   ["Waiting for another study to finish…", ""], ["Loading data…", " (2/6 symbols)"],
                   ["Loading data…", ""], ["Calculation in progress", " for 61 s (maximum 120 s)…"],
                   ["Calculation in progress", " (maximum 120 s)…"], ["Calculation in progress", "…"]]


def test_polling_slows_down_after_ten_seconds_and_progress_counts_symbols(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      p.el("multi-symbols").value = "SPY,QQQ"; await openBox(p, "study-multi");
      await jobsUp(p);
      const q = p.query("/api/jobs?");
      await p.respond("/api/jobs?", 202, {{ ...SUBMIT, kind: "multi", queue_position: 0 }});
      const first = p.timers().filter(t => t === 1000 || t === 2000);
      await poll(p, JOB({{ kind: "multi", status: "running", phase: "loading", progress: {{ done: 1, total: 2, unit: "symbols" }} }}));
      const loading = live(p, "study-multi");
      p.advance(11);
      await poll(p, JOB({{ kind: "multi", status: "running", phase: "loading", progress: {{ done: 2, total: 2, unit: "symbols" }} }}));
      return {{ q, first, loading, later: p.timers().filter(t => t === 1000 || t === 2000), text: live(p, "study-multi").text }};
    """)
    assert u["q"] == {"kind": "multi", **FIRST_QUERY, "symbols": "SPY,QQQ"}
    assert u["first"] == [1000] and u["later"] == [2000], "poll_after_seconds, then every 2 s after 10 s"
    assert u["loading"]["text"] == "Loading data… (1/2 symbols)Cancel" and u["loading"]["phase"] == "Loading data…"
    assert u["text"] == "Loading data… (2/2 symbols)Cancel"


def test_jobs_fall_back_to_the_get_on_old_servers_switched_off_or_protected_jobs(page):
    u = page(f"""
      {JOBS_JS}
      const out = {{}};
      for (const [name, statsStatus, postStatus] of [["s404", 404, null], ["s405", 405, null], ["off", 200, 404], ["p401", 200, 401], ["p403", 200, 403]]) {{
        const p = await loaded({{ jobs: "manual" }});
        await p.backtested(BT());
        await openBox(p, "study-signal");
        await p.respond("/api/jobs/stats", statsStatus, statsStatus === 200 ? STATS : {{ detail: "Not Found" }});
        if (postStatus) await p.respond("/api/jobs?", postStatus, {{ detail: "x" }});
        const get = p.open("/api/backtest/signal-study").length;
        await p.respond("/api/backtest/signal-study", 200, {json.dumps(SIGNAL)});
        // A second study: the jobs status was read once per server.
        await openBox(p, "study-mc");
        out[name] = {{ get, stats: p.sentTo("/api/jobs/stats"), posts: p.sentTo("/api/jobs?"), mcGet: p.open("/api/backtest/monte-carlo").length,
                      ok: p.el("study-signal-body").textContent.includes("crossings") }};
      }}
      return out;
    """)
    for name in ("s404", "s405"):
        assert u[name] == {"get": 1, "stats": 1, "posts": 0, "mcGet": 1, "ok": True}, (name, u[name])
    assert u["off"] == {"get": 1, "stats": 1, "posts": 1, "mcGet": 1, "ok": True}, "off (POST 404): then only GET"
    for name in ("p401", "p403"):
        assert u[name] == {"get": 1, "stats": 1, "posts": 1, "mcGet": 1, "ok": True}, (name, u[name])


def test_refused_key_is_remembered_until_the_key_changes(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      p.el("apikey").value = "wrong";
      await p.backtested(BT());
      await openBox(p, "study-signal");
      await jobsUp(p);
      await p.respond("/api/jobs?", 401, {{ detail: "Missing or invalid API key" }});
      await p.respond("/api/backtest/signal-study", 200, {json.dumps(SIGNAL)});
      await openBox(p, "study-mc");
      const sameKey = {{ posts: p.sentTo("/api/jobs?"), get: p.open("/api/backtest/monte-carlo").length }};
      await p.respond("/api/backtest/monte-carlo", 200, {json.dumps(MC)});
      // New key: the job is retried (and with the right one it goes through).
      p.input("apikey", "right");
      await openBox(p, "study-holdout");
      const posts = p.sentTo("/api/jobs?"), headers = p.calls.filter(c => c.url.includes("/api/jobs?")).at(-1).opts.headers;
      return {{ sameKey, posts, headers, stats: p.sentTo("/api/jobs/stats") }};
    """)
    assert u["sameKey"] == {"posts": 1, "get": 1}, "same key rejected: no second POST destined for the 401"
    assert u["posts"] == 2 and u["headers"] == {"X-API-Key": "right"} and u["stats"] == 1


def test_jobs_closed_without_the_server_key_fall_back_to_the_get(page):
    # JOBS_REQUIRE_API_KEY=true and CONTROL_API_KEY empty: stats says enabled but the POST gives 503 without Retry-After.
    key_missing = ("Background calculations protected by a key (JOBS_REQUIRE_API_KEY=true), but CONTROL_API_KEY is not "
                   "set on the server: jobs not available, use the GET endpoints.")
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      await openBox(p, "study-signal");
      await jobsUp(p);
      await p.respond("/api/jobs?", 503, {{ detail: {json.dumps(key_missing)} }});
      const get = p.open("/api/backtest/signal-study").length, timers = p.timers();
      await p.respond("/api/backtest/signal-study", 200, {json.dumps(SIGNAL)});
      await openBox(p, "study-mc");
      return {{ get, retry: timers.includes(5000), posts: p.sentTo("/api/jobs?"), mcGet: p.open("/api/backtest/monte-carlo").length,
               ok: p.el("study-signal-body").textContent.includes("crossings") }};
    """)
    assert u == {"get": 1, "retry": False, "posts": 1, "mcGet": 1, "ok": True}, "the GET at once, and from there only GET on that server"


def test_server_errors_of_a_job_are_shown_with_retry(page):
    garbled = "The computation process ended (code 0) without a readable response: internal error of the background computations."
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      await openBox(p, "study-holdout");
      await jobsUp(p);
      await p.respond("/api/jobs?", 202, SUBMIT);
      await poll(p, JOB({{ status: "failed", phase: null, error: {{ status_code: 502, detail: {json.dumps(garbled)} }} }}));
      return p.el("study-holdout-body").textContent;
    """)
    assert u == f"Error: {garbled} Retry"


def test_static_site_never_asks_for_jobs(page):
    u = page("""
      const s = makePage({ staticSite: true, jobs: "manual" }); await s.settle();
      s.run("globalThis.__bt = " + JSON.stringify(BT()));
      s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
        api: { snapshot_name: () => { throw new Error("no"); }, backtest: () => __bt, costs: () => ({ rows: [], break_even_brackets: [] }) },
        index: { symbols: {} }, studies: { holdout: () => ({ candidates: [], note: "in the browser" }) } })`);
      s.el("bt-run").click(); await s.settle(); await s.settle();
      s.el("study-holdout").open = true; s.el("study-holdout").listeners.toggle.forEach(f => f({})); await s.settle();
      return { jobs: s.sentTo("/api/jobs"), text: s.el("study-holdout-body").textContent };
    """)
    assert u["jobs"] == 0 and "In the browser." in u["text"]


def test_cancel_waits_for_the_final_state_and_moves_the_focus_to_retry(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      p.el("apikey").value = "k1";
      await p.backtested(BT());
      await openBox(p, "study-grid");
      await jobsUp(p);
      const postHeaders = p.calls.find(c => c.url.includes("/api/jobs?")).opts.headers;
      await p.respond("/api/jobs?", 202, {{ ...SUBMIT, kind: "grid" }});
      await poll(p, JOB({{ kind: "grid", status: "running", phase: "loading" }}));
      const button = p.el("study-grid-body").querySelector("button");
      button.focus(); button.click(); await p.settle();
      const cancel = p.calls.find(c => c.url.includes("/cancel"));
      const sentCancel = {{ url: cancel.url, method: cancel.opts.method, headers: cancel.opts.headers }};
      const during = live(p, "study-grid");
      const disabled = button.getAttribute("aria-disabled");
      // The cancel arrives while the data are loading: the status is still «running». The page does not say «cancelled» yet.
      await p.respond("/cancel", 200, {{ id: "{JOB_ID}", status: "running", cancelled: true }});
      const after = live(p, "study-grid");
      const polled = p.open("/api/jobs/{JOB_ID}").length;
      await p.respond("/api/jobs/{JOB_ID}", 200, JOB({{ kind: "grid", status: "running", phase: "loading" }}));
      const still = live(p, "study-grid");
      await poll(p, JOB({{ kind: "grid", status: "cancelled", phase: null }}));
      const body = p.el("study-grid-body");
      return {{ postHeaders, sentCancel, during, disabled, after, polled, still, text: body.textContent,
               focus: p.run("document.activeElement && document.activeElement.textContent"),
               label: body.querySelector("button").attrs["aria-label"], busy: p.el("study-grid").getAttribute("aria-busy"),
               live: p.el("studies-live").textContent }};
    """)
    assert u["postHeaders"] == {"X-API-Key": "k1"}
    assert u["sentCancel"] == {"url": f"/api/jobs/{JOB_ID}/cancel", "method": "POST", "headers": {"X-API-Key": "k1"}}
    assert u["during"]["phase"] == "Cancelling…" and u["disabled"] == "true"
    assert u["after"]["phase"] == "Cancelling…" and "cancelled" not in u["after"]["text"]
    assert u["polled"] == 1, "after the cancel the page asks the status at once"
    assert u["still"]["phase"] == "Cancelling…", "until the status is final «cancelling» stays"
    assert u["text"] == "Computation cancelled. Retry" and u["focus"] == "Retry" and u["label"] == "Retry: SMA grid"
    assert u["live"] == "SMA grid: Computation cancelled.", "announced by a region that stays on the page"
    assert u["busy"] == "false"


def test_cancel_that_arrives_too_late_shows_the_result(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      await openBox(p, "study-signal");
      await jobsUp(p);
      await p.respond("/api/jobs?", 202, {{ ...SUBMIT, kind: "signal-study" }});
      p.el("study-signal-body").querySelector("button").click(); await p.settle();
      await p.respond("/cancel", 200, {{ id: "{JOB_ID}", status: "done", cancelled: false }});
      await p.respond("/api/jobs/{JOB_ID}", 200, JOB({{ kind: "signal-study", status: "done", phase: null, result: {json.dumps(SIGNAL)} }}));
      return p.el("study-signal-body").textContent;
    """)
    assert "signal crossings" in u


def test_a_new_backtest_cancels_the_superseded_job(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      await openBox(p, "study-holdout");
      await jobsUp(p);
      await p.respond("/api/jobs?", 202, SUBMIT);
      await poll(p, JOB({{ status: "running", phase: "computing", elapsed_seconds: 2 }}));
      p.el("bt-run").click(); await p.settle();
      const cancels = p.calls.filter(c => c.url.endsWith("/cancel")).map(c => [c.url, c.opts.method]);
      await p.respond("/cancel", 200, {{ id: "{JOB_ID}", status: "cancelled", cancelled: true }});
      await p.backtested(BT()); await p.settle();
      // The open study restarts with a new job (the jobs status is already known).
      return {{ cancels, posts: p.sentTo("/api/jobs?"), stats: p.sentTo("/api/jobs/stats"), polls: p.sentTo("/api/jobs/{JOB_ID}") }};
    """)
    assert u["cancels"] == [[f"/api/jobs/{JOB_ID}/cancel", "POST"]]
    assert u["posts"] == 2 and u["stats"] == 1
    assert u["polls"] == 2, "one poll and the cancel: no polling of the superseded job after the cancel"


def test_lost_job_busy_queue_and_failed_job(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      await openBox(p, "study-mc");
      await jobsUp(p);
      // Full queue: POST 503, a single new attempt after 5 s, as with GET.
      await p.respond("/api/jobs?", 503, {{ detail: "Computation queue full (one running and 3 waiting): try again in a few seconds." }});
      const full = {{ text: p.el("study-mc-body").textContent, timers: p.timers() }};
      await p.fireTimersOf(5000);
      const again = p.open("/api/jobs?").length;
      await p.respond("/api/jobs?", 202, {{ ...SUBMIT, kind: "monte-carlo" }});
      // The server lost the job (restart): 404 on the status.
      await poll(p, {{ detail: "Unknown or expired computation" }}, 404);
      const lost = {{ text: p.el("study-mc-body").textContent, button: p.el("study-mc-body").querySelector("button").textContent }};
      // «Retry»: new job, which fails with the GET text (422 without «Retry»; 504 with «Retry»).
      p.el("study-mc-body").querySelector("button").click(); await p.settle();
      await p.respond("/api/jobs?", 202, {{ ...SUBMIT, kind: "monte-carlo" }});
      await poll(p, JOB({{ kind: "monte-carlo", status: "failed", phase: null, error: {{ status_code: 504,
        detail: "Time expired: the computation exceeded 120 s and was stopped." }} }}));
      const timeout = p.el("study-mc-body").textContent;
      p.el("study-mc-body").querySelector("button").click(); await p.settle();
      await p.respond("/api/jobs?", 202, {{ ...SUBMIT, kind: "monte-carlo" }});
      await poll(p, JOB({{ kind: "monte-carlo", status: "cancelled", phase: null, error: {{ status_code: 410,
        detail: "Cancelled: nobody asked for the computation's state for 120 s." }} }}));
      const abandoned = p.el("study-mc-body").textContent;
      p.el("study-mc-body").querySelector("button").click(); await p.settle();
      await p.respond("/api/jobs?", 202, {{ ...SUBMIT, kind: "monte-carlo" }});
      await poll(p, JOB({{ kind: "monte-carlo", status: "failed", phase: null, error: {{ status_code: 422, detail: "n must be between 10 and 2000" }} }}));
      return {{ full, again, lost, timeout, abandoned, bad: p.el("study-mc-body").textContent, retry: !!p.el("study-mc-body").querySelector("button"),
               live: p.el("studies-live").textContent }};
    """)
    assert u["full"]["text"] == "Server busy with another computation: new attempt in 5 seconds…" and 5000 in u["full"]["timers"]
    assert u["again"] == 1
    assert u["lost"] == {"text": "The server no longer has this computation: it restarted, or the result has already been removed "
                                 "(it stays for 10 minutes and only for the last 5 finished computations). Redo it with “Retry”. Retry",
                         "button": "Retry"}
    assert u["timeout"] == "Error: Time expired: the computation exceeded 120 s and was stopped. Retry"
    assert u["abandoned"] == "Error: Cancelled: nobody asked for the computation's state for 120 s. Retry"
    assert u["live"].startswith("Monte Carlo on trades: Error: n must be between 10 and 2000"), "errors are announced too"
    assert u["bad"].startswith("Error: n must be between 10 and 2000") and not u["retry"]


def test_network_errors_while_polling_are_retried_before_giving_up(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      await openBox(p, "study-holdout");
      await jobsUp(p);
      await p.respond("/api/jobs?", 202, SUBMIT);
      await p.fireTimersOf(1000); await p.fail("/api/jobs/{JOB_ID}");
      const one = live(p, "study-holdout").text;
      await p.fireTimersOf(1000); await p.fail("/api/jobs/{JOB_ID}");
      await p.fireTimersOf(1000); await p.fail("/api/jobs/{JOB_ID}");
      return {{ one, last: p.el("study-holdout-body").textContent }};
    """)
    assert u["one"].startswith("Queued"), "an isolated network error does not stop the calculation"
    assert u["last"].startswith("API unreachable") and u["last"].endswith("Retry")


def test_job_stays_on_the_server_where_it_started(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual", apis: [{{ url: "https://vm.test", name: "Oracle VM", sleeps: false }},
                                                        {{ url: "https://render.test", name: "Render", sleeps: true }}] }});
      await p.backtested(BT());
      await openBox(p, "study-holdout");
      await jobsUp(p);
      await p.respond("/api/jobs?", 202, SUBMIT);
      p.run("useServer(1)");
      await poll(p, JOB({{ status: "running", phase: "computing", elapsed_seconds: 1 }}));
      p.el("study-holdout-body").querySelector("button").click(); await p.settle();
      return p.calls.filter(c => c.url.includes("/api/jobs")).map(c => c.url.split("?")[0]);
    """)
    assert u == ["https://vm.test/api/jobs/stats", "https://vm.test/api/jobs", f"https://vm.test/api/jobs/{JOB_ID}",
                 f"https://vm.test/api/jobs/{JOB_ID}/cancel"]


def test_jobs_carry_only_the_study_parameters(page):
    # Event engine, fixed quantity and open cost detail: they apply only to /api/backtest (kind=backtest),
    # never in the studies' jobs.
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      p.change("bt-engine", "events"); p.el("bt-qty").value = "2";
      await p.userRun(BT({{}}, {{ costs_breakdown: null }}));
      p.el("bt-costs-more").click(); await p.settle();
      const bt = p.query("/api/backtest", -1);
      const out = {{ bt }};
      for (const [box, kind] of [["study-holdout", "holdout"], ["study-mc", "monte-carlo"], ["study-signal", "signal-study"],
                                 ["study-grid", "grid"], ["study-multi", "multi"]]) {{
        await openBox(p, box);
        if (kind === "holdout") await jobsUp(p);
        out[kind] = p.query("/api/jobs?");
        await p.respond("/api/jobs?", 202, {{ ...SUBMIT, kind }});
        await poll(p, JOB({{ kind, status: "failed", phase: null, error: {{ status_code: 500, detail: "x" }} }}));
      }}
      return out;
    """)
    assert {"engine", "trade_quantity", "costs_breakdown"} <= set(u["bt"])
    for kind in ("holdout", "monte-carlo", "signal-study", "grid", "multi"):
        q = u[kind]
        assert q["kind"] == kind and not {"engine", "trade_quantity", "costs_breakdown"} & set(q), (kind, q)
        assert {k: q[k] for k in FIRST_QUERY} == FIRST_QUERY


def test_job_error_details_and_labels_are_text_not_markup(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ jobs: "manual" }});
      await p.backtested(BT());
      await openBox(p, "study-holdout");
      await jobsUp(p);
      await p.respond("/api/jobs?", 202, {{ ...SUBMIT, kind: "<img src=x onerror=alert(1)>" }});
      await poll(p, JOB({{ kind: "<b>k</b>", status: "running", phase: "loading", progress: {{ done: "<i>", total: 2, unit: "<s>" }} }}));
      const mid = p.el("study-holdout-body").innerHTML;
      await poll(p, JOB({{ status: "failed", phase: null, error: {{ status_code: 502, detail: "<img src=x onerror=alert(1)>" }} }}));
      return {{ mid, html: p.look().markup, text: p.el("study-holdout-body").textContent }};
    """)
    assert "<img" not in u["html"] and "<b>k" not in u["html"] and u["mid"] == ""
    assert "Error: <img src=x onerror=alert(1)>" in u["text"], "the server's text as it is, as text"


def test_job_controls_fit_a_phone():
    assert re.search(r"@media \(max-width:480px\) \{[^@]*\.job-cancel \{[^}]*width:100%", HTML), "«Cancel» at full width on the phone"


# --------------------------------------------------------- Repeatable data
def test_same_data_button_sends_the_fingerprint_once(page):
    u = page(f"""
      {JOBS_JS}
      const p = await loaded({{ local: "real" }});
      await p.backtested({hb()});
      await p.userRun({hb()});
      const same = p.el("bt-same").hidden;
      // The form changes after the backtest: «Redo with the same data» redoes the run shown, not the form.
      p.input("bt-short", "7");
      p.el("bt-same").click(); await p.settle();
      const sameFocus = p.look().focus;
      const q = p.query("/api/backtest", -1);
      await p.respond("/api/backtest", 200, {hb()});
      const qc = p.query("/api/backtest/costs", -1);
      await p.respond("/api/backtest/costs", 200, {{ rows: [], break_even_brackets: [] }});
      const params = p.el("bt-params").textContent, short = p.el("bt-short").value;
      // Studies after a run on the same data: the dataset goes with them (except «Multiple symbols», where the API rejects it).
      await openBox(p, "study-holdout");
      const ho = p.query("/api/backtest/holdout");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      p.el("multi-symbols").value = "SPY,QQQ"; await openBox(p, "study-multi");
      const multi = p.query("/api/backtest/multi");
      // The next backtest no longer carries the dataset.
      p.el("bt-run").click(); await p.settle();
      const next = p.query("/api/backtest", -1);
      const saved = JSON.parse(p.localMap.get("{HKEY}"));
      return {{ same, sameFocus, q, qc, params, short, ho, multi, next, saved: saved.length }};
    """)
    assert u["same"] is False
    assert u["sameFocus"] == "bt-run", "the button disappears with the new calculation: focus goes to «Run backtest»"
    assert u["q"] == {**FIRST_QUERY, "dataset": SHA_A} and u["qc"] == {**FIRST_QUERY, "dataset": SHA_A}
    assert u["short"] == "20", "the run's parameters put back in the form"
    assert "Same data as the chosen run (fingerprint aaaaaaaa)." in u["params"]
    assert u["ho"] == {**FIRST_QUERY, "dataset": SHA_A}
    assert "dataset" not in u["multi"] and u["multi"]["symbols"] == "SPY,QQQ"
    assert u["next"] == FIRST_QUERY, "the next backtest no longer carries the dataset"
    assert u["saved"] == 1, "the repeated run (same fingerprint) replaces the earlier one in the history"


def test_same_data_button_is_hidden_without_a_fingerprint(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT({}, { assumptions: { data_source: "mock" } }));
      return p.el("bt-same").hidden;
    """)
    assert u is True


def test_gone_dataset_shows_the_server_text_and_a_button_for_todays_data(page):
    gone = ("Data with fingerprint aaaaaaaaaaaa… not available for SPY 1d 2y: they are not among those saved and today's data are "
            "different (…). Redo the backtest without a dataset to use today's data.")
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      await p.backtested({hb()});
      p.el("bt-same").click(); await p.settle();
      await p.respond("/api/backtest", 404, {{ detail: {json.dumps(gone)} }});
      const shown = {{ params: p.el("bt-params").textContent, today: p.el("bt-today").hidden, focus: p.look().focus }};
      p.el("bt-today").click(); await p.settle();
      return {{ shown, q: p.query("/api/backtest", -1), hidden: p.el("bt-today").hidden, focus: p.look().focus }};
    """)
    assert u["shown"] == {"params": f"Error: {gone}", "today": False, "focus": "bt-today"}
    assert u["q"] == FIRST_QUERY and u["hidden"] is True and u["focus"] == "bt-run"


def test_gone_dataset_of_a_backtest_not_started_by_a_click_does_not_move_the_focus(page):
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      await p.backtested({hb()});
      p.run("nextDataset = '{SHA_A}'; backtest(false, false)"); await p.settle();
      p.el("bt-symbol").focus();
      await p.respond("/api/backtest", 404, {{ detail: "Data with fingerprint …" }});
      return {{ focus: p.look().focus, today: p.el("bt-today").hidden }};
    """)
    assert u == {"focus": "bt-symbol", "today": False}


def test_history_redo_puts_the_parameters_back_and_uses_the_saved_fingerprint(page):
    stored = json.dumps([hist_entry(1, params={"short_window": 7, "long_window": 60, "fee_bps": 2.5, "stop_loss_pct": 5.0}),
                         hist_entry(2, assumptions={"dataset_sha256": None}, symbol="QQQ")])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      await p.backtested(BT());
      {OPEN_HISTORY}
      const html = p.el("history-table").innerHTML;
      const redo = (id) => p.el("history-table").listeners.click.forEach(f => f({{ target: {{ closest: (sel) =>
        sel === "button[data-redo]" ? {{ dataset: {{ redo: id }} }} : null }} }}));
      redo("k1-x"); await p.settle();
      const form = p.form(), q = p.query("/api/backtest", -1), redoFocus = p.look().focus;
      await p.backtested({hb(short=7, long=60)});
      const older = JSON.parse(p.localMap.get("{HKEY}")).length;
      redo("k2-x"); await p.settle();
      return {{ html, form, q, older, redoFocus, q2: p.query("/api/backtest", -1) }};
    """)
    buttons = re.findall(r"<button [^>]*data-redo=[^>]*>[^<]*</button>", u["html"])
    assert len(buttons) == 2 and all('type="button"' in b and ">Redo<" in b for b in buttons)
    assert 'aria-label="Redo the run of' in buttons[0] and "on the same data" in buttons[0] and "on the same data" not in buttons[1]
    assert (u["form"]["short_window"], u["form"]["long_window"], u["form"]["fee_bps"], u["form"]["stop_loss_pct"]) == ("7", "60", "2.5", "5")
    assert u["q"]["dataset"] == SHA_A and u["q"]["short_window"] == "7" and u["q"]["fee_bps"] == "2.5" and u["q"]["stop_loss_pct"] == "5"
    assert u["older"] == 3, "the response has different parameters from the two saved entries: a new entry"
    assert u["q2"]["symbol"] == "QQQ" and "dataset" not in u["q2"], "entry without a fingerprint: redone with today's data"
    assert u["redoFocus"] == "bt-run"


def test_history_redo_with_a_value_out_of_the_limits_leaves_the_focus_on_the_marked_field(page):
    stored = json.dumps([hist_entry(1, params={"fee_bps": 999.0})])
    u = page(f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      await p.backtested(BT());
      {OPEN_HISTORY}
      const before = p.sentTo("/api/backtest");
      p.el("history-table").listeners.click.forEach(f => f({{ target: {{ closest: (sel) =>
        sel === "button[data-redo]" ? {{ dataset: {{ redo: "k1-x" }} }} : null }} }}));
      await p.settle();
      return {{ focus: p.look().focus, invalid: p.invalid(), sent: p.sentTo("/api/backtest") - before,
               params: p.el("bt-params").textContent }};
    """)
    assert u["invalid"] == ["fee_bps"] and u["sent"] == 0 and u["params"].startswith("Error: Commission")
    assert u["focus"] == "bt-fee", "the validation focus wins over that of «Redo»"


def test_a_new_backtest_empties_the_studies_live_region(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.el("study-holdout").open = true; p.el("study-holdout").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/holdout", 500, {{ detail: "broken" }});
      const said = p.el("studies-live").textContent;
      p.el("bt-run").click(); await p.settle();
      return {{ said, after: p.el("studies-live").textContent }};
    """)
    assert u == {"said": "Training and test: Error: broken", "after": ""}


def test_static_gone_dataset_becomes_a_404_without_the_class_name(page):
    u = page("""
      const s = makePage({ staticSite: true }); await s.settle();
      s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
        api: { snapshot_name: () => { throw new Error("no"); },
               backtest: () => { throw new Error("Traceback (most recent call last):\\\\n  File x\\\\nweb.report.DatasetUnavailableError: Data with fingerprint abc… not available for SPY 1d 2y: …") },
               costs: () => { throw new Error("ValueError: dataset must be a SHA-256 fingerprint of 64 hexadecimal characters (0-9, a-f), received 'x'") } },
        index: { symbols: {} }, studies: null })`);
      return [await s.run(`staticGet("/api/backtest", new URLSearchParams({ symbol: "SPY", dataset: "${"a" * 64}" }))`),
              await s.run(`staticGet("/api/backtest/costs", new URLSearchParams({ symbol: "SPY", dataset: "x" }))`)];
    """)
    assert u[0] == {"ok": False, "status": 404, "body": {"detail": "Data with fingerprint abc… not available for SPY 1d 2y: …"}}
    assert u[1]["status"] == 422 and u[1]["body"]["detail"].startswith("dataset must be")


# ------------------------------------------------- Calendars and block for recent gaps
@needs_node
def test_quality_text_with_calendar_and_block_reasons():
    got = run_js("""[
      qualityText({ ok: true, bars: 504, errors: [], warnings: [], calendar: { name: "XNYS", label: "NYSE/Nasdaq", holidays_through: 2027 } }),
      qualityText({ ok: true, bars: 50, errors: [], warnings: ["1 gap in the series"], calendar: { name: null, label: "generic rule", holidays_through: null } }),
      qualityText({ ok: true, bars: 50, errors: [], warnings: [], calendar: { name: "24/7", label: "Crypto 24/7", holidays_through: null } }),
      qualityText({ ok: true, bars: 50, errors: [], warnings: [], calendar: "x" }),
      qualityText({ ok: true, bars: 120, errors: [], warnings: ["2 gaps in the series"], block_reasons: ["recent_gaps"],
        window: { recent_gaps: { window_minutes: 60, since: "2026-12-09T09:00:00", gaps: 2, last: { from: "2026-12-09T09:20:00", to: "2026-12-09T09:40:00" } } } }),
      qualityText({ ok: false, bars: 120, errors: ["1 candles with high < low"], warnings: [], block_reasons: ["candle_errors", "recent_gaps", "bogus"],
        window: { recent_gaps: null } }),
      qualityText({ ok: true, bars: 120, errors: [], warnings: [], block_reasons: [], window: { recent_gaps: { gaps: 0 } } }),
      blockedSinceText("2026-12-09T08:15:00+00:00"), blockedSinceText(null), blockedSinceText("yesterday")]""")
    assert got[0] == "no problems over 504 candles · calendar NYSE/Nasdaq, holidays through 2027"
    assert got[1] == "warnings: 1 gap in the series · generic rule"
    assert got[2] == "no problems over 50 candles · calendar Crypto 24/7"
    assert got[3] == "no problems over 50 candles", "a calendar that is not an object is ignored"
    assert got[4] == ("warnings: 2 gaps in the series · new BUYs suspended: gaps in the candles of the last hour (2, latest from 2026-12-09 09:20 to 2026-12-09 09:40 UTC)")
    assert got[5] == ("errors: 1 candles with high < low (wrong data) · new BUYs suspended: candles with errors; gaps in the candles of the last hour")
    assert got[6] == "no problems over 120 candles"
    assert got[7] == "2026-12-09 08:15 UTC" and got[8] is None and got[9] is None


def test_page_status_shows_the_calendar_the_block_and_since_when(page):
    q = {"ok": True, "bars": 120, "errors": [], "warnings": ["1 gap in the series"], "block_reasons": ["recent_gaps"],
         "blocked_since": "2026-12-09T08:15:00+00:00",
         "calendar": {"name": "XNYS", "label": "NYSE/<b>Nasdaq</b>", "holidays_through": 2027},
         "window": {"recent_gaps": {"window_minutes": 60, "since": "2026-12-09T09:00:00", "gaps": 1,
                                    "last": {"from": "<img src=x>", "to": "2026-12-09T09:40:00"}}}}
    u = page(f"""
      const p = await loaded({{}}, STATUS({{ data: {{ quality: {json.dumps(q)} }} }}));
      const a = await p.backtested(BT({{}}, {{ assumptions: {{ ...{json.dumps(ASSUMPTIONS)}, candle_quality: {{ ok: true, bars: 504, errors: [],
        warnings: [], calendar: {{ name: "XNYS", label: "NYSE/Nasdaq", holidays_through: 2027 }} }} }} }}));
      return {{ status: p.look().statusHtml, text: p.look().status, assumptions: a["bt-assumptions-body"].html }};
    """)
    t = html.unescape(u["text"])
    assert "Candle qualitywarnings: 1 gap in the series · calendar NYSE/<b>Nasdaq</b>, holidays through 2027 · new BUYs suspended" in t
    assert "New BUYs suspended since2026-12-09 08:15 UTC" in t
    assert "<b>" not in u["status"] and "<img" not in u["status"]
    assert "calendar NYSE/Nasdaq, holidays through 2027" in u["assumptions"]


def test_page_status_without_the_new_quality_keys_is_unchanged(page):
    u = page("""
      const p = await loaded({}, STATUS({ data: { quality: { ok: true, bars: 50, errors: [], warnings: [] } } }));
      return p.look().status;
    """)
    assert "Candle qualityno problems over 50 candles" in html.unescape(u) and "suspended since" not in u


def test_studies_live_region_stays_in_the_page():
    tag = re.search(r'<div [^>]*id="studies-live"[^>]*>', HTML).group(0)
    assert 'role="status"' in tag and 'aria-live="polite"' in tag and "hidden" not in tag
    assert "studies-live" in function_body("studyError")


def test_new_buttons_are_in_the_page_once():
    for element_id in ("bt-same", "bt-today"):
        assert len(re.findall(rf'id="{element_id}"', HTML)) == 1
    assert re.search(r'<button id="bt-same" type="button" class="secondary"[^>]*hidden>Redo with the same data</button>', HTML)
    assert re.search(r'<button id="bt-today" type="button" class="secondary"[^>]*hidden>Redo with today\'s data</button>', HTML)


def test_the_two_smoke_scripts_share_the_same_data_check():
    blocks = []
    for name in ("smoke_dashboard.sh", "smoke_static.sh"):
        text = (ROOT / "tools" / name).read_text(encoding="utf-8")
        m = re.search(r"^# Repeatable data: .*?^check_same_data\(\) \{.*?^\}\n", text, re.S | re.M)
        assert m, f"repeatable data block not found in {name}"
        blocks.append(m.group(0))
        assert re.search(r'^  check_same_data "\[\$W×\$H\]"', text, re.M), f"{name}: check_same_data not called for each window"
    assert blocks[0] == blocks[1]
    js_text = re.search(r"SAME_DATA_LOOK='(.*?)'\n", blocks[0], re.S).group(1)
    assert "'" not in js_text, "the JavaScript sits between single quotes in bash"
    for needle in ('"bt-same"', "button[data-redo]", "nextDataset", '"bt-today"', 'lastBq.get("dataset")', "candle_quality"):
        assert needle in js_text, needle


def test_smoke_scripts_cover_jobs_datasets_and_calendars():
    d = (ROOT / "tools" / "smoke_dashboard.sh").read_text(encoding="utf-8")
    s = (ROOT / "tools" / "smoke_static.sh").read_text(encoding="utf-8")
    # Server: count of the POST /api/jobs (no longer of the GET 503s), real «Cancel», bot that continues, CORS of the POST.
    assert "window.__jobs" in d and "__s503" not in d
    assert 'ab click "#$box-body .job-cancel"' in d and "Computation cancelled." in d and "/api/jobs/stats" in d
    assert "/api/bot/run-once" in d and "time_total" in d
    assert "Access-Control-Request-Headers: x-api-key" in d and "/api/jobs?kind=holdout" in d
    # Site without a server: no jobs request and the calendar in the manifest.
    assert 'getEntriesByType("resource")' in s and "/api/jobs" in s and "utils/market_calendar.py" in s


# ------------------------------------------------------------------ Technical consensus and sizing
# Volatility sizing in the backtest form, «Technical consensus» box with /api/rating
#, the bot filter line (status.rating_filter) and pivots on the price chart.
VOL = {**VALID, "engine": "events", "sizer": "volatility", "risk_pct": "0,5", "atr_mult": "3", "atr_window": "10"}
STATIC_INTRADAY_REASON = "without a server there are only daily candles: 15m and 1h are computed with the API"
PIVOTS = {"based_on": "2026-12-08", "high": 110, "low": 100, "close": 105,
          "classic": {"P": 105, "R1": 110, "R2": 115, "R3": 120, "S1": 100, "S2": 95, "S3": 90},
          "fibonacci": {"P": 105, "R1": 108.82, "R2": 111.18, "R3": 115, "S1": 101.18, "S2": 98.82, "S3": 95}}
# /api/rating responses with the shape of the real ones (votes and groups shortened).
RJS = """
const TF = (tf, extra = {}) => ({ available: true, interval: tf, period: { "15m": "1mo", "1h": "3mo", "1d": "2y" }[tf],
  data_source: "yahoo", data_warning: false,
  bar: tf === "1d" ? "2026-12-08T00:00:00" : tf === "1h" ? "2026-12-09T13:00:00" : "2026-12-09T14:30:00", close: 600.5,
  label: "strong_buy", label_text: "strong buy", score: 0.571429, buy: 14, sell: 2, neutral: 5, total: 21, missing: 0,
  groups: {}, votes: [], ...extra });
const PIVOTS = %s;
const RATING = (frames = {}, extra = {}) => ({ symbol: "SPY", evaluated_at: "2026-12-09T14:35:12", method: "21 indicators",
  timeframes: { "15m": TF("15m"), "1h": TF("1h", { label: "buy", label_text: "buy", score: 0.333333, buy: 12, sell: 5, neutral: 4 }),
                "1d": TF("1d", { label: "sell", label_text: "sell", score: -0.238095, buy: 4, sell: 9, neutral: 8 }), ...frames },
  pivots: PIVOTS, ...extra });
const STATIC_REASON = %s;
""" % (json.dumps(PIVOTS), json.dumps(STATIC_INTRADAY_REASON))
FILTER = {"mode": "not_sell", "timeframe": "1d", "last": None, "last_note": None, "error": None}


def rating_page(page, scenario: str):
    return page(RJS + scenario)


def rjs(expression: str):
    """run_js with the /api/rating responses of RJS available."""
    return run_js("(() => {" + RJS + " return " + expression + "; })()")


def test_rating_places_are_in_the_page_once_with_labels_and_roles():
    for element_id in ("bt-sizer", "bt-vol-fields", "bt-risk-pct", "bt-atr-mult", "bt-atr-window", "bt-sizer-help",
                       "bt-rating-note", "rating-card", "rating-title", "rating-meta", "rating-badges", "rating-details",
                       "rating-note", "rating-load", "price-pivots", "price-pivots-note"):
        assert HTML.count(f'id="{element_id}"') == 1, element_id
    for field in ("bt-sizer", "bt-risk-pct", "bt-atr-mult", "bt-atr-window", "price-pivots"):
        assert f'<label for="{field}"' in HTML, f"{field} without label for"
    assert re.search(r'<div class="row" id="bt-vol-fields" hidden>', HTML), "fixed-risk fields hidden on opening"
    assert re.search(r'<section class="card" id="rating-card" aria-labelledby="rating-title">', HTML)
    assert re.search(r'<ul id="rating-badges"[^>]*role="list"', HTML)
    assert re.search(r'<div[^>]*id="rating-note"[^>]*role="status"[^>]*aria-live="polite"', HTML)
    assert 'value="1"' in re.search(r'<input id="bt-risk-pct"[^>]*>', HTML).group(0)
    assert 'value="2"' in re.search(r'<input id="bt-atr-mult"[^>]*>', HTML).group(0)
    assert 'value="14"' in re.search(r'<input id="bt-atr-window"[^>]*>', HTML).group(0)
    # Without a server /api/rating goes through Python in the browser (web/static_api.rating).
    assert '"/api/rating": "rating"' in function_body("staticGet")
    # The engine and the quantity never go into the studies; neither does the sizing.
    for k in ("sizer", "risk_pct", "atr_mult", "atr_window"):
        assert f'"{k}"' in re.search(r"const JOB_BACKTEST_ONLY = \[(.*?)\];", SCRIPT).group(1)


@needs_node
def test_volatility_fields_are_checked_like_the_api_only_with_the_fixed_risk():
    ok = run_js("checkValues(%s)" % json.dumps(VOL))
    assert ok["errors"] == []
    assert {k: ok["values"][k] for k in ("sizer", "risk_pct", "atr_mult", "atr_window")} == \
        {"sizer": "volatility", "risk_pct": "0.5", "atr_mult": "3", "atr_window": "10"}
    one = lambda **c: [(e["field"], e["text"]) for e in run_js("checkValues(%s)" % json.dumps({**VOL, **c}))["errors"]]
    for bad in ("0", "101", "abc", "", "-1", "1e1"):
        assert one(risk_pct=bad) == [("risk_pct", "Risk per trade (%): enter a number greater than 0 and at most 100.")], bad
    for bad in ("0", "100,5", "x"):
        assert one(atr_mult=bad) == [("atr_mult", "Theoretical stop (× ATR): enter a number greater than 0 and at most 100.")], bad
    for bad in ("0", "501", "2,5", "", "14.0"):
        assert one(atr_window=bad) == [("atr_window", "ATR window (candles): enter a whole number between 1 and 500.")], bad
    assert one(trade_quantity="2") == [("trade_quantity", "Fixed quantity: does not apply with “Fixed risk per trade”. Enter 0, "
                                                          "or choose “Share of cash” in Position sizing.")]
    assert one(engine="vectorized") == [("sizer", "Fixed risk per trade: only applies with the events engine. Choose “Events” "
                                                  "in Backtest engine, or “Share of cash” in Position sizing.")]
    # With the cash share the three fields do not matter (hidden) and do not enter the values.
    pct = run_js("checkValues(%s)" % json.dumps({**VOL, "sizer": "percent", "risk_pct": "abc"}))
    assert pct["errors"] == [] and not {"sizer", "risk_pct", "atr_mult", "atr_window"} & set(pct["values"])


@needs_node
def test_bot_config_reads_the_volatility_sizer():
    status = {"symbol": "SPY", "params": {"short_window": 20, "long_window": 50, "position_size_pct": 100.0, "trade_quantity": 0,
                                          "sizer": "volatility", "risk_pct": 0.5, "atr_mult": 3, "atr_window": 10}}
    assert run_js("botConfig(%s)" % json.dumps(status)) == {"symbol": "SPY", "short_window": 20, "long_window": 50,
        "position_size_pct": 100, "sizer": "volatility", "risk_pct": 0.5, "atr_mult": 3, "atr_window": 10}
    # Share or fixed quantity: no new key (the form stays as for an earlier bot).
    for sizer in ("percent", "fixed", "bogus", None):
        got = run_js("botConfig(%s)" % json.dumps({"symbol": "SPY", "params": {"sizer": sizer, "risk_pct": 0.5}}))
        assert got == {"symbol": "SPY"}, sizer
    # Unreadable numbers: the sizer is there, the numbers stay those of the form.
    odd = run_js("botConfig(%s)" % json.dumps({"symbol": "SPY", "params": {"sizer": "volatility", "risk_pct": "1", "atr_window": None}}))
    assert odd == {"symbol": "SPY", "sizer": "volatility"}


VOL_SIZING = {"sizer": "volatility", "position_size_pct": 100.0, "trade_quantity": 0.0, "trade_quantity_modeled": True,
              "risk_pct": 1.0, "atr_mult": 2.0, "atr_window": 14,
              "rule": "quantity = cash × risk_pct / 100 / (atr_mult × Wilder ATR of the signal candle), capped at 10."
                      "position_size_pct% of the cash, rounded down to 6 decimals"}


@needs_node
def test_assumptions_say_the_fixed_risk_in_words():
    rows = run_js("assumptionRows(%s)" % json.dumps({"sizing": VOL_SIZING}))
    assert dict((r[0], r[2]) for r in rows)["sizing"] == ("risk 1% of cash per trade, theoretical stop at 2 × ATR(14) of the signal candle, at most 100% of cash")
    capped = run_js("assumptionRows(%s)" % json.dumps({"sizing": {**VOL_SIZING, "risk_pct": 0.5, "atr_mult": 2.5, "position_size_pct": 40}}))
    assert dict((r[0], r[2]) for r in capped)["sizing"] == ("risk 0.5% of cash per trade, theoretical stop at 2.5 × ATR(14) of the signal candle, at most 40% of cash")
    # The earlier shapes do not change (sizer extra included).
    old = run_js("assumptionRows(%s)" % json.dumps({"sizing": {"sizer": "percent", "position_size_pct": 40.0, "trade_quantity_modeled": False}}))
    assert dict((r[0], r[2]) for r in old)["sizing"] == \
        "40% of cash on each purchase; a fixed quantity (TRADE_QUANTITY) is not modelled in this backtest"


@needs_node
def test_saved_time_is_written_year_first():
    # Without a zone the string is local time, so the result does not depend on the machine's zone.
    # Year first: day/month and month/day cannot be confused (5 December, not 12 May).
    assert run_js('[savedText("2026-12-05T09:07:00"), savedText("not a date")]') == ["2026-12-05 09:07", "—"]


@needs_node
def test_history_keeps_the_fixed_risk_only_when_it_was_used():
    body = {"symbol": "SPY", "interval": "1d", "period": "2y", "equity_curve": [],
            "metrics": {"params": {"short_window": 20, "long_window": 50, "position_size_pct": 100.0}},
            "assumptions": {"engine": "events", "sizing": {**VOL_SIZING, "risk_pct": 0.5, "atr_mult": 3, "atr_window": 10}}}
    p = run_js("historyEntry(%s, NOW, 'a-1').params" % json.dumps(body))
    assert {k: p.get(k) for k in ("sizer", "risk_pct", "atr_mult", "atr_window")} == \
        {"sizer": "volatility", "risk_pct": 0.5, "atr_mult": 3, "atr_window": 10}
    plain_body = {**body, "assumptions": {"engine": "vectorized", "sizing": {"sizer": "percent", "position_size_pct": 100.0}}}
    assert not {"sizer", "risk_pct", "atr_mult", "atr_window"} & set(run_js("historyEntry(%s, NOW, 'a-1').params" % json.dumps(plain_body)))
    # From the browser (untrusted data): an unknown sizer or non-finite numbers do not become a fixed risk.
    entry = run_js("historyEntry(%s, NOW, 'a-1')" % json.dumps(body))
    for bad in ({"sizer": "<b>"}, {"risk_pct": "1"}, {"atr_window": None}):
        cleaned = run_js("cleanHistoryEntry(%s)" % json.dumps({**entry, "params": {**entry["params"], **bad}}))
        assert not {"sizer", "risk_pct", "atr_mult", "atr_window"} & set(cleaned["params"]), bad
    # The same run with a different risk is another run.
    other = {**entry, "params": {**entry["params"], "risk_pct": 1}}
    assert run_js("historyKey(%s) !== historyKey(%s)" % (json.dumps(entry), json.dumps(other))) is True


@needs_node
def test_rating_texts():
    assert run_js('[ratingBarText("2026-12-09T14:30:00", "15m"), ratingBarText("2026-12-09T13:00:00", "1h"), '
                  'ratingBarText("2026-12-08T00:00:00", "1d"), ratingBarText("2026-12-08", "1d"), ratingBarText("bogus", "1d"), '
                  'ratingBarText(null, "15m")]') == ["2026-12-09 14:30 UTC", "2026-12-09 13:00 UTC", "2026-12-08", "2026-12-08", "—", "—"]
    f = lambda rf: run_js("ratingFilterText(%s)" % json.dumps(rf))
    assert run_js("ratingFilterText(undefined)") is None, "earlier status: no line"
    assert f(None) == "off (RATING_FILTER=off)"
    assert f(FILTER) == "on: new BUYs only if the 1d consensus is neither “sell” nor “strong sell” (RATING_FILTER=not_sell)"
    assert f({**FILTER, "mode": "buy"}) == "on: new BUYs only with a 1d consensus of “buy” or “strong buy” (RATING_FILTER=buy)"
    last = {"label": "sell", "label_text": "sell", "score": -0.238095, "bar": "2026-12-08T00:00:00", "data_source": "yahoo",
            "checked_at": "2026-12-09T14:00:00"}
    assert f({**FILTER, "last": last}) == ("on: new BUYs only if the 1d consensus is neither “sell” nor “strong sell” (RATING_FILTER=not_sell); last consensus “sell” (balance -0.238, candle of 2026-12-08)")
    assert f({**FILTER, "error": "fallback data"}).endswith("; consensus not available: fallback data")


@needs_node
def test_rating_view_has_a_text_badge_and_a_detail_line_per_timeframe():
    v = rjs("ratingView(RATING(), false)")
    assert [b["text"] for b in v["badges"]] == ["15m · strong buy", "1h · buy", "1d · sell"]
    assert [b["kind"] for b in v["badges"]] == ["buy", "buy", "sell"]
    assert v["details"] == ["15m: 14 buy · 2 sell · 5 neutral · balance +0.571 · closed candle 2026-12-09 14:30 UTC",
                            "1h: 12 buy · 5 sell · 4 neutral · balance +0.333 · closed candle 2026-12-09 13:00 UTC",
                            "1d: 4 buy · 9 sell · 8 neutral · balance -0.238 · closed candle 2026-12-08"]
    odd = rjs("""ratingView(RATING({ "15m": { available: false, interval: "15m", reason: "data not available: HTTPError: 429" },
      "1h": TF("1h", { label: null, label_text: "insufficient data", score: null, buy: 3, sell: 1, neutral: 2, total: 6, missing: 15,
                       reason: "insufficient data: 6 computable indicators out of 21, at least 8" }),
      "1d": TF("1d", { label: "neutral", label_text: "neutral", score: 0, buy: 5, sell: 5, neutral: 10, total: 20, missing: 1,
                       data_source: "mock", data_warning: true }) }), false)""")
    assert [b["text"] for b in odd["badges"]] == ["15m · not available", "1h · insufficient data", "1d · neutral"]
    assert [b["kind"] for b in odd["badges"]] == ["none", "none", "neutral"]
    assert odd["details"] == ["15m: data not available: HTTPError: 429",
                              "1h: insufficient data: 6 computable indicators out of 21, at least 8",
                              "1d: 5 buy · 5 sell · 10 neutral · balance 0.000 · closed candle 2026-12-08 · 1 not computable · simulated data"]
    # Without a server: 15m and 1h only with the server; before Python the daily is to be computed.
    s = rjs("""ratingView(RATING({ "15m": { available: false, interval: "15m", reason: STATIC_REASON },
                                              "1h": { available: false, interval: "1h", reason: STATIC_REASON } }), true)""")
    assert [b["text"] for b in s["badges"]] == ["15m · only with the server", "1h · only with the server", "1d · sell"]
    assert s["details"][:2] == ["15m: " + STATIC_INTRADAY_REASON, "1h: " + STATIC_INTRADAY_REASON]
    placeholder = run_js("ratingView(null, true)")
    assert [b["text"] for b in placeholder["badges"]] == ["15m · server only", "1h · server only", "1d · to be computed"]
    assert placeholder["details"][-1] == ("1d: computed with Python in the browser: press “Compute the daily consensus (loads Python)” or run a backtest.")
    # A response without readable timeframes breaks nothing: no badge.
    assert run_js('ratingView({ timeframes: "x" }, false).badges') == []


@needs_node
def test_pivot_lines_and_legend():
    lines = run_js("pivotLines(%s, 'classic')" % json.dumps(PIVOTS))
    assert lines == [{"title": "R3", "price": 120}, {"title": "R2", "price": 115}, {"title": "R1", "price": 110},
                     {"title": "P", "price": 105}, {"title": "S1", "price": 100}, {"title": "S2", "price": 95},
                     {"title": "S3", "price": 90}]
    assert [x["price"] for x in run_js("pivotLines(%s, 'fibonacci')" % json.dumps(PIVOTS))] == [115, 111.18, 108.82, 105, 101.18, 98.82, 95]
    assert run_js("pivotLines(%s, 'none')" % json.dumps(PIVOTS)) == []
    broken = {**PIVOTS, "classic": {**PIVOTS["classic"], "R2": None}}
    assert run_js("[pivotLines(%s, 'classic'), pivotLines(null, 'classic')]" % json.dumps(broken)) == [[], []]
    assert run_js("pivotLegend(%s, 'classic')" % json.dumps(PIVOTS)) == (
        "Classic pivots from the daily candle of 2026-12-08 (H 110, L 100, C 105): dashed lines, from the top R3, R2, R1, P, S1, S2, S3.")
    assert run_js("pivotLegend(%s, 'fibonacci')" % json.dumps(PIVOTS)).startswith("Fibonacci pivots from the daily candle of 2026-12-08")
    assert run_js("pivotLegend(%s, 'none')" % json.dumps(PIVOTS)) == ""


VOL_QUERY = {**FIRST_QUERY, "engine": "events", "trade_quantity": "0", "sizer": "volatility", "risk_pct": "0.5", "atr_mult": "3",
             "atr_window": "10"}


def test_page_fixed_risk_shows_its_fields_moves_to_events_and_goes_only_to_the_backtest(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      const hidden0 = p.el("bt-vol-fields").hidden;
      p.change("bt-sizer", "volatility");
      const shown = { fields: p.el("bt-vol-fields").hidden, engine: p.el("bt-engine").value };
      p.el("bt-risk-pct").value = "0,5"; p.el("bt-atr-mult").value = "3"; p.el("bt-atr-window").value = "10";
      p.el("bt-run").click(); await p.settle();
      const sent = p.query("/api/backtest?");
      await p.respond("/api/backtest", 200, BT());
      const costs = p.query("/api/backtest/costs");
      p.change("bt-sizer", "percent");
      return { hidden0, shown, sent, costs, back: p.el("bt-vol-fields").hidden };
    """)
    assert u["hidden0"] is True and u["shown"] == {"fields": False, "engine": "events"}
    assert u["sent"] == VOL_QUERY
    assert u["costs"] == FIRST_QUERY, "costs and studies stay vectorized, without sizing"
    assert u["back"] is True


def test_page_wrong_fixed_risk_is_not_sent_and_says_why(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      p.el("bt-advanced").open = false;
      p.change("bt-sizer", "volatility"); p.el("bt-atr-window").value = "2,5";
      const before = p.sentTo("/api/backtest");
      p.el("bt-run").click(); await p.settle();
      return { ...p.bt(), sent: p.sentTo("/api/backtest") - before, bad: p.el("bt-atr-window").getAttribute("aria-invalid"),
               focus: p.look().focus, advanced: p.el("bt-advanced").open };
    """)
    assert u["sent"] == 0 and u["bad"] == "true" and u["focus"] == "bt-atr-window" and u["advanced"] is True
    assert u["bt-params"]["text"] == "Error: ATR window (candles): enter a whole number between 1 and 500."


def test_page_use_bot_config_loads_the_fixed_risk_of_the_bot(page):
    u = page("""
      const status = STATUS({ params: { short_window: 20, long_window: 50, fee_bps: 5, position_size_pct: 100, trade_quantity: 0,
                                        sizer: "volatility", risk_pct: 0.5, atr_mult: 3, atr_window: 10 } });
      const p = await loaded(undefined, status);
      await p.backtested(BT());
      p.el("bt-bot").click(); await p.settle();
      const q = p.query("/api/backtest?");
      return { q, sizer: p.el("bt-sizer").value, risk: p.el("bt-risk-pct").value, fields: p.el("bt-vol-fields").hidden,
               engine: p.el("bt-engine").value, note: p.el("bt-bot-note").textContent };
    """)
    assert u["sizer"] == "volatility" and u["risk"] == "0.5" and u["fields"] is False and u["engine"] == "events"
    assert u["q"] == {**VOL_QUERY, "fee_bps": "5"}
    assert "The bot uses a fixed risk per trade (risk 0.5% of cash, theoretical stop at 3 × ATR(10)): the backtest uses the events engine." in u["note"]


def test_page_use_bot_config_without_fixed_risk_goes_back_to_the_cash_share(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      p.change("bt-sizer", "volatility");
      p.el("bt-bot").click(); await p.settle();
      return { q: p.query("/api/backtest?"), sizer: p.el("bt-sizer").value, fields: p.el("bt-vol-fields").hidden };
    """)
    assert u["sizer"] == "percent" and u["fields"] is True and "sizer" not in u["q"]


def test_page_fixed_risk_answer_says_how_it_bought_and_the_bot_filter_is_not_simulated(page):
    vol, plain_ = page("""
      const out = [];
      for (const rf of [%s, undefined]) {
        const p = await loaded(undefined, rf === undefined ? STATUS() : STATUS({ rating_filter: rf }));
        const body = BT({ engine: "events", sizing: "volatility", volatility_sizing: { risk_pct: 1, atr_mult: 2, atr_window: 14 },
                          position_size_pct: 100 }, { assumptions: { engine: "events", sizing: %s }, skipped_total: 3, rejected_total: 0 });
        await p.backtested(body);
        out.push({ engine: p.el("bt-engine-used").textContent, rating: p.el("bt-rating-note").textContent,
                   ratingHidden: p.el("bt-rating-note").hidden, assumptions: p.el("bt-assumptions-body").textContent });
      }
      return out;
    """ % (json.dumps(FILTER), json.dumps(VOL_SIZING)))
    assert vol["engine"] == ("Events engine: real PaperBroker orders, fixed risk per trade (risk 1% of cash, theoretical stop at 2 × ATR(14)), at most 100% of cash; orders rejected 0, skipped 3. The cost sensitivity remains that of the vectorized engine.")
    assert "risk 1% of cash per trade, theoretical stop at 2 × ATR(14) of the signal candle, at most 100% of cash" in vol["assumptions"]
    assert vol["ratingHidden"] is False and vol["rating"] == ("The bot has the technical consensus filter on (RATING_FILTER=not_sell): the bot's consensus filter is not simulated in the backtest.")
    assert plain_["ratingHidden"] is True and plain_["rating"] == ""


def test_page_redo_puts_the_fixed_risk_back(page):
    sha = "ab" * 32
    u = page("""
      const p = await loaded();
      const body = BT({ engine: "events" }, { assumptions: { engine: "events", dataset_sha256: "%s",
                        sizing: { ...%s, risk_pct: 0.5, atr_mult: 3, atr_window: 10 } } });
      await p.backtested(body);
      p.change("bt-sizer", "percent"); p.change("bt-engine", "vectorized");
      p.el("bt-same").click(); await p.settle();
      return { q: p.query("/api/backtest?"), sizer: p.el("bt-sizer").value, fields: p.el("bt-vol-fields").hidden,
               risk: p.el("bt-risk-pct").value, window: p.el("bt-atr-window").value };
    """ % (sha, json.dumps(VOL_SIZING)))
    assert u["sizer"] == "volatility" and u["fields"] is False and u["risk"] == "0.5" and u["window"] == "10"
    assert u["q"] == {**VOL_QUERY, "dataset": sha}


def test_page_rating_card_draws_text_badges_and_reloads_every_five_minutes(page):
    u = rating_page(page, """
      const p = await loaded({ rating: "manual" });
      const q = p.query("/api/rating");
      await p.respond("/api/rating", 200, RATING());
      const first = { badges: p.el("rating-badges").innerHTML, details: p.el("rating-details").textContent,
                      meta: p.el("rating-meta").textContent, note: p.el("rating-note").textContent, load: p.el("rating-load").hidden };
      await p.tick(); const early = p.sentTo("/api/rating");
      p.advance(301); await p.tick(); const late = p.sentTo("/api/rating");
      return { q, first, early, late };
    """)
    assert u["q"] == {}, "on the server the default symbol and timeframe: the bot's, all three"
    items = re.findall(r'<li role="listitem"[^>]*>(.*?)</li>', u["first"]["badges"])
    assert [text_of(i).strip() for i in items] == ["15m · strong buy", "1h · buy", "1d · sell"]
    assert "12 buy · 5 sell · 4 neutral · balance +0.333 · closed candle 2026-12-09 13:00 UTC" in u["first"]["details"]
    assert u["first"]["meta"].startswith("SPY · computed ") and u["first"]["note"] == "" and u["first"]["load"] is True
    assert u["early"] == 1 and u["late"] == 2


def test_page_rating_errors_have_a_retry_and_404_does_not(page):
    u = rating_page(page, """
      const p = await loaded({ rating: "manual" });
      await p.respond("/api/rating", 500, { detail: "broken" });
      const note = p.el("rating-note"), b = note.querySelector("button");
      const err = { text: note.textContent, button: b ? b.textContent : null, badges: p.el("rating-badges").textContent };
      b.click(); await p.settle();
      const sent = p.sentTo("/api/rating");
      await p.respond("/api/rating", 200, RATING());
      const ok = { text: note.textContent, hidden: note.hidden, button: !!note.querySelector("button"), focus: p.look().focus };
      const q = await loaded({ rating: "manual" });
      await q.respond("/api/rating", 404, { detail: "Not Found" });
      const gone = { text: q.el("rating-note").textContent, button: !!q.el("rating-note").querySelector("button") };
      return { err, sent, ok, gone };
    """)
    assert u["err"]["text"].startswith("Technical consensus: loading failed (error 500: broken).")
    assert u["err"]["button"] == "Retry" and u["sent"] == 2
    assert u["ok"] == {"text": "", "hidden": True, "button": False, "focus": "rating-badges"}
    assert u["gone"] == {"text": "Technical consensus not available: this server does not have /api/rating.", "button": False}


def test_page_rating_fields_are_never_markup(page):
    u = rating_page(page, """
      const p = await loaded({ rating: "manual" });
      const evil = "<img src=x onerror=alert(1)>";
      await p.respond("/api/rating", 200, RATING({ "1d": TF("1d", { label_text: evil, bar: evil, reason: evil }),
        "15m": { available: false, interval: "15m", reason: evil } }, { symbol: evil }));
      return p.look().markup;
    """)
    assert "<img" not in u and "&lt;img" in u


def test_page_static_rating_waits_for_python_or_the_button(page):
    u = rating_page(page, """
      const s = makePage({ staticSite: true });
      await s.settle();
      await s.respond("state/status.json", 200, STATUS({ symbol: "QQQ" }));
      await s.respond("state/logs.json", 200, LOGS());
      const before = { badges: s.el("rating-badges").textContent, load: s.el("rating-load").hidden, api: s.sentTo("/api/") };
      let got = null;
      s.ctx.__rating = (params) => { got = params; return RATING({ "15m": { available: false, interval: "15m", reason: STATIC_REASON },
                                                                   "1h": { available: false, interval: "1h", reason: STATIC_REASON } }); };
      s.run(`loadPython = async () => { pyLoaded = true; return { py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
        api: { snapshot_name: () => { throw new Error("no"); }, rating: (params) => __rating(params) }, index: { symbols: {} } }; }`);
      s.el("rating-load").click(); await s.settle();
      const after = { badges: [...s.el("rating-badges").innerHTML.matchAll(/<li role="listitem"[^>]*>(.*?)<\\/li>/g)].map(m => m[1].replace(/<[^>]*>/g, "")),
                      load: s.el("rating-load").hidden, got };
      return { before, after };
    """)
    assert "15m · server only" in u["before"]["badges"] and "1d · to be computed" in u["before"]["badges"]
    assert u["before"]["load"] is False and u["before"]["api"] == 0
    assert u["after"]["badges"] == ["15m · only with the server", "1h · only with the server", "1d · sell"]
    assert u["after"]["load"] is True and u["after"]["got"] == {"symbol": "QQQ"}


def test_page_static_rating_is_computed_by_itself_once_python_is_there(page):
    u = rating_page(page, """
      const s = makePage({ staticSite: true });
      await s.settle();
      await s.respond("state/status.json", 200, STATUS());
      s.ctx.__rating = () => RATING();
      s.run(`pyReady = Promise.resolve({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
        api: { snapshot_name: () => { throw new Error("no"); }, rating: (p) => __rating(p) }, index: { symbols: {} } }); pyLoaded = true;`);
      await s.tick();
      return s.el("rating-badges").textContent;
    """)
    assert "1d · sell" in u


def test_page_status_says_the_bot_rating_filter(page):
    u = page("""
      const out = [];
      for (const extra of [{ rating_filter: %s }, { rating_filter: null }, {}]) {
        const p = await loaded(undefined, STATUS(extra));
        out.push(p.look().status);
      }
      return out;
    """ % json.dumps({**FILTER, "error": "fallback data"}))
    assert "Consensus filter" in u[0] and "RATING_FILTER=not_sell" in u[0] and "consensus not available: fallback data" in u[0]
    assert "Consensus filteroff (RATING_FILTER=off)" in u[1]
    assert "Consensus filter" not in u[2], "status of an earlier bot: no line"


PIVOT_SCENARIO = """
  const curve = BT().equity_curve.concat([{ date: "2025-03-07", equity: 9900, benchmark: 9990, in_market: 0 }]);
  const withBars = () => BT({}, { equity_curve: curve, bars: BARS(curve) });
  const p = await loaded(%s);
  await p.backtested(withBars());                        // the opening backtest draws the price chart
"""


def test_page_pivots_are_dashed_price_lines_with_a_legend_and_a_choice(page):
    u = rating_page(page, PIVOT_SCENARIO % "" + """
      const q = p.query("/api/rating");
      await p.respond("/api/rating", 200, RATING());
      const classic = { lines: p.lwc().priceLines, legend: p.el("price-pivots-note").textContent, hidden: p.el("price-pivots-note").hidden };
      p.change("price-pivots", "fibonacci");
      const fib = { lines: p.lwc().priceLines, legend: p.el("price-pivots-note").textContent };
      p.change("price-pivots", "none");
      const none = { lines: p.lwc().priceLines, hidden: p.el("price-pivots-note").hidden };
      const sent = p.sentTo("/api/rating");
      p.change("price-pivots", "classic");
      const again = p.lwc().priceLines.length;
      p.el("bt-run").click(); await p.settle();
      return { q, classic, fib, none, again, sent, left: p.pivotLinesLeft(), select: p.el("price-pivots").value };
    """)
    assert u["q"] == {"symbol": "SPY", "timeframes": "1d"}
    lines = u["classic"]["lines"]
    assert [(x["title"], x["price"]) for x in lines] == [("R3", 120), ("R2", 115), ("R1", 110), ("P", 105), ("S1", 100), ("S2", 95), ("S3", 90)]
    assert all(x["lineStyle"] == 2 and x["lineWidth"] == 1 and x["axisLabelVisible"] is True for x in lines)
    assert u["classic"]["hidden"] is False and u["classic"]["legend"].startswith(
        "Classic pivots from the daily candle of 2026-12-08 (H 110, L 100, C 105)")
    assert [x["price"] for x in u["fib"]["lines"]] == [115, 111.18, 108.82, 105, 101.18, 98.82, 95]
    assert u["fib"]["legend"].startswith("Fibonacci pivots")
    assert u["none"] == {"lines": [], "hidden": True}
    assert u["again"] == 7
    assert u["sent"] == 2, "changing the choice does not download again"
    assert u["left"][0] == 0, "clearPriceChart removes the lines before removing the chart"
    assert u["select"] == "classic"


def test_page_pivots_on_a_phone_have_no_titles_or_axis_labels(page):
    u = rating_page(page, PIVOT_SCENARIO % "{ wide: false }" + """
      await p.respond("/api/rating", 200, RATING());
      return p.lwc().priceLines;
    """)
    assert len(u) == 7 and all(x["title"] == "" and x["axisLabelVisible"] is False for x in u)


def test_page_pivots_of_an_old_backtest_or_missing_are_not_drawn(page):
    u = rating_page(page, PIVOT_SCENARIO % "" + """
      p.el("bt-run").click(); await p.settle();                  // new backtest before the pivots response
      await p.respond("/api/rating", 200, RATING());             // stale response: discarded
      const stale = { made: p.lwc().live, left: p.pivotLinesLeft() };
      await p.backtested(withBars());
      await p.respond("/api/rating", 200, RATING({ "1d": { available: false, interval: "1d", reason: "data not available: HTTPError: 429" } }, { pivots: null }));
      const missing = { lines: p.lwc().priceLines, note: p.el("price-pivots-note").textContent };
      return { stale, missing };
    """)
    assert all(n == 0 for n in u["stale"]["left"])
    assert u["missing"]["lines"] == [] and u["missing"]["note"] == "Pivots not available: data not available: HTTPError: 429."


def test_smoke_scripts_cover_rating_and_sizing():
    dash = (ROOT / "tools" / "smoke_dashboard.sh").read_text(encoding="utf-8")
    static = (ROOT / "tools" / "smoke_static.sh").read_text(encoding="utf-8")
    for needle in ("rating-badges", "price-pivots", "bt-sizer", "risk 1% of cash per trade", "scrollWidth"):
        assert needle in dash, needle
    for needle in ("rating-badges", "only with the server", "rating-load", "price-pivots"):
        assert needle in static, needle


def test_page_use_bot_config_with_percent_or_fixed_sizer_works_as_before(page):
    # The bot status always has params.sizer (percent, fixed or volatility) with the risk numbers: with percent and
    # fixed the page does what it did before (vectorized with the share; events with the fixed quantity).
    u = page("""
      const out = {};
      for (const [sizer, qty] of [["percent", 0], ["fixed", 3]]) {
        const p = await loaded(undefined, STATUS({ params: { short_window: 20, long_window: 50, fee_bps: 5, position_size_pct: 100,
          trade_quantity: qty, sizer, risk_pct: 1, atr_mult: 2, atr_window: 14 } }));
        await p.backtested(BT());
        p.el("bt-bot").click(); await p.settle();
        out[sizer] = { q: p.query("/api/backtest?"), sizer: p.el("bt-sizer").value, engine: p.el("bt-engine").value,
                       fields: p.el("bt-vol-fields").hidden };
      }
      return out;
    """)
    assert u["percent"] == {"q": FIRST_QUERY, "sizer": "percent", "engine": "vectorized", "fields": True}
    assert u["fixed"] == {"q": {**FIRST_QUERY, "engine": "events", "trade_quantity": "3", "sizer": "fixed"}, "sizer": "percent",
                          "engine": "events", "fields": True}


def test_static_get_sends_rating_to_static_api_rating(page):
    u = page("""
      const s = makePage({ staticSite: true }); await s.settle();
      s.ctx.__mode = "ok";
      s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
        api: { snapshot_name: (sym) => sym + ".csv",
               rating: (p, csv) => { if (__mode === "bad") throw new Error("ValueError: timeframes must contain only 15m, 1h and 1d separated by commas, received 'x'");
                                     return { got: p, csv }; } },
        index: { symbols: {} } })`);   // no published snapshot: csv null, as for the backtest
      const ok = await s.run(`staticGet("/api/rating", new URLSearchParams({ symbol: "SPY", timeframes: "1d" }))`);
      s.ctx.__mode = "bad";
      const bad = await s.run(`staticGet("/api/rating", new URLSearchParams({ timeframes: "x" }))`);
      return { ok, bad };
    """)
    assert u["ok"]["ok"] is True and u["ok"]["status"] == 200
    assert u["ok"]["body"] == {"got": {"symbol": "SPY", "timeframes": "1d"}, "csv": None}, "parameters passed as they arrive"
    assert u["bad"] == {"ok": False, "status": 422,
                        "body": {"detail": "timeframes must contain only 15m, 1h and 1d separated by commas, received 'x'"}}


# ------------------------------------------- Technical consensus: fixes
BUSY = "Technical consensus busy: 2 requests already in progress (each downloads up to three series). Try again in a few seconds."


def test_static_rating_passes_the_snapshot_time_as_fetched_at(page):
    # Without a server the last daily candle is closed only if the snapshot's time says so (data/index.json →
    # symbols[SYMBOL].updated_at): the page passes it to static_api.rating as fetched_at; without a snapshot or without a time, None.
    u = page("""
      const out = {};
      const index = { symbols: { SPY: { file: "SPY.csv", last: "2026-12-08", updated_at: "2026-12-09T06:12:00+00:00" },
                                 QQQ: { file: "QQQ.csv", last: "2026-12-08" } } };
      for (const sym of ["SPY", "QQQ", "BTC-USD"]) {
        const s = makePage({ staticSite: true }); await s.settle();
        s.ctx.__index = index;
        s.run(`csvCache["SPY.csv"] = "date,open,high,low,close,volume\\\\n"; csvCache["QQQ.csv"] = "date,open,high,low,close,volume\\\\n";
          loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
            api: { snapshot_name: (sym) => sym + ".csv", rating: (p, csv, now, fetched) => ({ p, csv: csv !== null, now: now ?? null, fetched: fetched ?? null }) },
            index: __index })`);
        out[sym] = (await s.run(`staticGet("/api/rating", new URLSearchParams({ symbol: "${sym}" }))`)).body;
      }
      return out;
    """)
    assert u["SPY"] == {"p": {"symbol": "SPY"}, "csv": True, "now": None, "fetched": "2026-12-09T06:12:00+00:00"}
    assert u["QQQ"] == {"p": {"symbol": "QQQ"}, "csv": True, "now": None, "fetched": None}, "index without the time: open candle"
    assert u["BTC-USD"] == {"p": {"symbol": "BTC-USD"}, "csv": False, "now": None, "fetched": None}, "mock series: no time"


def test_page_rating_503_shows_the_server_text_and_retries_once(page):
    u = rating_page(page, """
      const p = await loaded({ rating: "manual" });
      await p.respond("/api/rating", 503, { detail: "%s" });
      const note = p.el("rating-note");
      const first = { text: note.textContent, button: !!note.querySelector("button"), timers: p.timers(), sent: p.sentTo("/api/rating") };
      await p.fireTimersOf(5000);
      const again = p.open("/api/rating").length;
      await p.respond("/api/rating", 503, { detail: "%s" });
      const second = { text: note.textContent, button: (note.querySelector("button") || {}).textContent || null, timers: p.timers() };
      // A 503 followed by a good response: badge and empty line.
      const q = await loaded({ rating: "manual" });
      await q.respond("/api/rating", 503, { detail: "%s" });
      await q.fireTimersOf(5000);
      await q.respond("/api/rating", 200, RATING());
      return { first, again, second, ok: { text: q.el("rating-note").textContent, badges: q.el("rating-badges").textContent } };
    """ % (BUSY, BUSY, BUSY))
    assert u["first"] == {"text": BUSY + " New attempt in 5 seconds…", "button": False, "timers": u["first"]["timers"], "sent": 1}
    assert 5000 in u["first"]["timers"] and u["again"] == 1
    assert u["second"]["text"].startswith(f"Technical consensus: loading failed (error 503: {BUSY}).")
    assert u["second"]["button"] == "Retry" and 5000 not in u["second"]["timers"], "a single automatic attempt"
    assert u["ok"]["text"] == "" and "1d · sell" in u["ok"]["badges"]


def test_page_pivots_503_retries_once_after_five_seconds(page):
    u = rating_page(page, PIVOT_SCENARIO % "" + """
      await p.respond("/api/rating", 503, { detail: "%s" });
      const busy = { note: p.el("price-pivots-note").textContent, lines: p.lwc().priceLines.length, timers: p.timers() };
      await p.fireTimersOf(5000);
      const q = p.query("/api/rating");
      await p.respond("/api/rating", 200, RATING());
      return { busy, q, lines: p.lwc().priceLines.length, note: p.el("price-pivots-note").textContent };
    """ % BUSY)
    assert u["busy"]["note"] == "Pivots: server busy, new attempt in 5 seconds…" and u["busy"]["lines"] == 0
    assert 5000 in u["busy"]["timers"]
    assert u["q"] == {"symbol": "SPY", "timeframes": "1d"} and u["lines"] == 7 and u["note"].startswith("Classic pivots")


# ---------------------------------------------- Strategy by name, lens, bot exits
RSI_DEFAULTS = {"rsi_window": "14", "macd_fast": "12", "macd_slow": "26", "macd_signal": "9", "sto_k": "14", "sto_smooth": "3",
                "norm_window": "50", "rsi_low": "30", "rsi_med": "50", "rsi_high": "70", "sto_low": "20", "sto_med": "50",
                "sto_high": "80", "sigma": "1", "threshold": "0.1"}
RSI_QUERY = {k: v for k, v in FIRST_QUERY.items() if k not in ("short_window", "long_window")} | {"strategy": "rsi_macd_fuzzy", **RSI_DEFAULTS}
# Metrics of an RSI response: all the fields of the dataclass (RsiMacdParams), common ones included.
RSI_PARAMS = {"rsi_window": 7, "macd_fast": 12, "macd_slow": 26, "macd_signal": 9, "sto_k": 14, "sto_smooth": 3, "norm_window": 50,
              "rsi_low": 30.0, "rsi_med": 50.0, "rsi_high": 70.0, "sto_low": 20.0, "sto_med": 50.0, "sto_high": 80.0, "sigma": 1.0,
              "threshold": 0.1, "initial_capital": 10000.0, "fee_bps": 5.0, "risk_free_rate": 0.0, "execution": "next_open",
              "slippage_bps": 0.0, "position_size_pct": 100.0, "stop_loss_pct": None, "take_profit_pct": None, "trailing_pct": None}
# Choose RSI in the form; `sp` reads the generated fields (they are not looked up by id: see spInputs in the page).
RSI_PICK = 'p.change("bt-strategy", "rsi_macd_fuzzy");'
SP = "const sp = (k) => p.run(`spInputs[${JSON.stringify(k)}]`);"


def test_strategy_places_are_in_the_page_once_with_labels():
    for element_id in ("bt-strategy", "bt-strategy-box", "bt-strategy-fields", "bt-strategy-main", "bt-strategy-more",
                       "bt-strategy-more-fields", "bt-strategy-note", "bt-short-box", "bt-long-box", "bt-lens", "bt-lens-note",
                       "bt-lens-off", *[f"study-{s}-{x}" for s in ("holdout", "mc", "signal", "grid", "multi") for x in ("summary", "lock")]):
        assert HTML.count(f'id="{element_id}"') == 1, element_id
    assert re.search(r'<label id="bt-strategy-box" for="bt-strategy">Strategy<select id="bt-strategy" aria-describedby="bt-strategy-note">', HTML)
    # The two SMAs keep their ids (tests and smoke), inside the strategy's fields container.
    fields = re.search(r'<div class="row" id="bt-strategy-fields">(.*?)</div>', HTML, re.S).group(1)
    assert 'id="bt-short"' in fields and 'id="bt-long"' in fields
    assert re.search(r'<details id="bt-strategy-more" class="more" hidden>\s*<summary>More strategy parameters</summary>', HTML)
    # Lens: in the advanced options, next to the stops, with a label and the two notes.
    block = re.search(r'<details id="bt-advanced"[^>]*>(.*?)</details>', HTML, re.S).group(1)
    assert re.search(r'<label for="bt-lens">Lens on ambiguous candles<select id="bt-lens" aria-describedby="bt-lens-note bt-lens-off">', block)
    assert block.index('id="bt-trailing"') < block.index('id="bt-lens"')
    assert "it looks at finer candles to see which came first; without it, the stop applies" in block
    assert "Backtest — Moving Average Crossover" not in HTML
    for name in ("cleanCatalog", "showStrategyFields", "strategySay", "useBotConfig", "drawStatus", "exitsText"):
        assert "innerHTML" not in function_body(name), name


@needs_node
def test_clean_catalog_keeps_only_what_the_page_can_draw():
    good = run_js("cleanCatalog(%s)" % json.dumps({"default": "moving_average_crossover", "strategies": [
        {"name": "moving_average_crossover", "label": "Moving-average crossover (SMA)", "studies": ["holdout", "grid", "x"],
         "params": [{"name": "short_window", "label": "Short SMA", "type": "int", "min": 1, "max": 400, "default": 20}]},
        {"name": "rsi_macd_fuzzy", "label": "<b>RSI</b>", "params": [{"name": "sigma", "label": "σ", "type": "float", "min": 0, "max": 10,
                                                                     "min_open": True, "default": "x"}]},
        {"name": "Bad Name", "params": []}, {"name": "dup_name", "params": [{"name": "a1", "type": "bool", "min": 0, "max": 1}]},
        {"name": "rsi_macd_fuzzy", "label": "double", "params": []}, None, "x"]}))
    assert [s["name"] for s in good["strategies"]] == ["moving_average_crossover", "rsi_macd_fuzzy"]
    assert good["strategies"][0]["studies"] == ["holdout", "grid"], "only known studies"
    rsi = good["strategies"][1]
    assert rsi["label"] == "<b>RSI</b>", "text as it is: textContent shows it"
    assert rsi["studies"] == ["monte-carlo", "signal-study", "multi"], "without studies: the API's rule (no holdout or grid)"
    assert rsi["params"] == [{"name": "sigma", "label": "σ", "type": "float", "min": 0, "max": 10, "min_open": True, "max_open": False, "default": None}]
    assert run_js("[cleanCatalog(null), cleanCatalog({}), cleanCatalog({ strategies: [] }), cleanCatalog({ strategies: 'x' })]") == [None] * 4


@needs_node
def test_strategy_fields_are_checked_like_the_api_and_the_sma_are_left_out():
    spec = run_js("cleanCatalog(%s).strategies[0]" % json.dumps({"strategies": [{"name": "rsi_macd_fuzzy", "params": [
        {"name": "rsi_window", "label": "RSI (candles)", "type": "int", "min": 2, "max": 200, "default": 14},
        {"name": "sigma", "label": "Width of the Gaussians (σ)", "type": "float", "min": 0, "max": 10, "min_open": True, "default": 0.5},
        {"name": "threshold", "label": "Threshold between Buy and Sell", "type": "float", "min": 0, "max": 1, "max_open": True, "default": 0.1}]}]}))
    check = lambda **f: run_js("checkValues(%s, %s)" % (json.dumps({**VALID, "short_window": "abc", "long_window": "", "strategy_fields": f}),
                                                       json.dumps(spec)))
    ok = check(rsi_window=" 7 ", sigma="0,25", threshold="0")
    assert ok["errors"] == [] and ok["values"]["strategy"] == "rsi_macd_fuzzy"
    assert ok["values"]["strategy_fields"] == {"rsi_window": "7", "sigma": "0.25", "threshold": "0"}
    bad = check(rsi_window="1", sigma="0", threshold="1")
    assert [(e["field"], e["text"]) for e in bad["errors"]] == [
        ("rsi_window", "RSI (candles): enter a whole number between 2 and 200."),
        ("sigma", "Width of the Gaussians (σ): enter a number greater than 0 and at most 10."),
        ("threshold", "Threshold between Buy and Sell: enter a number at least 0 and less than 1.")]
    assert [e["field"] for e in check(rsi_window="2.5", sigma="", threshold="x")["errors"]] == ["rsi_window", "sigma", "threshold"]
    # The two SMAs (wrong here) do not matter with another strategy; with the moving averages the values stay the usual ones.
    assert "strategy" not in check_form() and "strategy_fields" not in check_form()["values"]


@needs_node
def test_strategy_texts_bot_strategy_and_exits():
    assert run_js("""[strategyParamsText("moving_average_crossover", { short_window: 20, long_window: 50 }),
      strategyParamsText("moving_average_crossover", { short_window: 20, long_window: 50 }, null, " / "),
      strategyParamsText("rsi_macd_fuzzy", %s), strategyParamsText("other", { b_x: 2, a_y: 1.5, fee_bps: 5 }),
      strategyLabel("rsi_macd_fuzzy"), strategyLabel("unknown"), strategyStudies("rsi_macd_fuzzy"), strategyStudies("moving_average_crossover")]"""
                  % json.dumps(RSI_PARAMS)) == [
        "SMA 20/50", "SMA 20 / 50", "RSI 7 · MACD 12/26/9 · stochastic 14/3 · threshold 0.1", "a_y 1.5 · b_x 2",
        "RSI + MACD + stochastic (fuzzy rules)", "unknown", ["monte-carlo", "signal-study", "multi"],
        ["holdout", "monte-carlo", "signal-study", "grid", "multi"]]
    bs = run_js("botStrategy(%s)" % json.dumps({"strategy": "rsi_macd_fuzzy", "strategy_params": {**RSI_PARAMS, "evil key": 1, "x1": "2"},
                                                 "strategy_exits": {"stop_loss_pct": 5, "take_profit_pct": 10, "trailing_pct": None}}))
    assert bs["name"] == "rsi_macd_fuzzy" and bs["params"]["rsi_window"] == 7 and "evil key" not in bs["params"] and "x1" not in bs["params"]
    assert bs["stops"] == {"stop_loss_pct": 5, "take_profit_pct": 10, "trailing_pct": None}
    # Older status (no strategy_exits): the stops from the strategy's fields, off.
    assert run_js("botStrategy({ strategy: 'moving_average_crossover', strategy_params: { stop_loss_pct: null } }).stops") == \
        {"stop_loss_pct": None, "take_profit_pct": None, "trailing_pct": None}
    assert run_js("[botStrategy(null), botStrategy([]), botStrategy({ strategy: '<b>' }).name]") == [None, None, None]
    ex = {"stop_loss_pct": 5, "take_profit_pct": 10, "trailing_pct": None, "rule": "…",
          "trade": {"entry_order_id": "o1", "entry_bar": "2026-12-01", "entry_price": 101.23, "stop_level": 96.1685, "target_level": 111.353,
                    "trailing_level": None, "peak": 104, "checked_through": "2026-12-04", "rebuilt": False},
          "stopped": False, "last_exit": None, "prudent_bars": 0, "note": None}
    assert run_js("exitsText(%s)" % json.dumps(ex)) == ("stop 5% · target 10% · trailing off; in position since 101.23 (candle 2026-12-01): stop 96.17, target 111.35; candles checked up to 2026-12-04")
    flat = {**ex, "trade": None, "stopped": True, "prudent_bars": 2, "note": "exit waiting for the relay"}
    assert run_js("exitsText(%s)" % json.dumps(flat)) == ("stop 5% · target 10% · trailing off; 2 candles with stop and target together: the stop applies; no re-entry until the signal goes back to 0; exit waiting for the relay")
    assert run_js("[exitsText(null), exitsText(undefined), exitsText([])]") == ["off", None, None]
    fired = {"bar": "2026-12-05", "reason": "stop_loss", "level_price": 96.1685, "fill_price": 96.12, "order_id": "o2", "at": "x"}
    assert run_js("exitFiredText(%s)" % json.dumps(fired)) == "stop loss on candle 2026-12-05: level 96.17, filled at 96.12"


@needs_node
def test_lens_choices_reasons_and_texts():
    assert run_js("""[lensOptions("1d"), lensOptions("1h"), lensOptions("5m"), lensOptions("1m"), lensOptions("bogus"),
      lensWhy("1d", { take_profit_pct: "10", stop_loss_pct: "5", trailing_pct: "" }), lensWhy("1d", { take_profit_pct: "10", trailing_pct: "3" }),
      lensWhy("1d", { take_profit_pct: "", stop_loss_pct: "5" }), lensWhy("1d", { take_profit_pct: "10" }), lensWhy("1m", { take_profit_pct: "1", stop_loss_pct: "1" })]""") == [
        ["1m", "5m", "15m", "30m", "1h"], ["1m", "5m", "15m", "30m"], ["1m"], [], [], "", "",
        "Lens off: take profit and stop loss (or trailing stop) are required, otherwise no candle touches two levels.",
        "Lens off: take profit and stop loss (or trailing stop) are required, otherwise no candle touches two levels.",
        "Lens not available: there are no candles finer than 1 minute."]
    used = {"requested": "5m", "used": True, "reason": None, "interval": "5m", "period": "60d", "data_source": "yfinance", "rows": 17280,
            "start": "2026-10-01T13:30:00", "end": "2026-11-27T20:55:00", "sha256": "c" * 64}
    unused = {**used, "used": False, "reason": "Lens not used: the 5m candles are not market candles (simulated series)", "rows": 0}
    assert run_js("[lensText(%s), lensText(%s), lensText(null), lensBarsText({ used: true, ambiguous_bars: 3, resolved: 2, unresolved: 1 }), lensBarsText(null)]"
                  % (json.dumps(used), json.dumps(unused))) == [
        "5 minutes, 17,280 candles from 2026-10-01 13:30 to 2026-11-27 20:55 (UTC time) (period 60d)", unused["reason"], None,
        "Ambiguous bars 3 · decided by the lens 2 · conservative rule 1", None]
    rows = dict((r[0], r[2]) for r in run_js("assumptionRows(%s)" % json.dumps({"lens": unused, "stops": {"stop_loss_pct": 5}})))
    assert rows["lens"] == unused["reason"]
    assert rows["stops"] == "stop loss 5% (in the bot only if set: STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT)"
    assert "lens" not in dict((r[0], r[2]) for r in run_js("assumptionRows({})")), "without a requested lens no line"
    # The «Approvals» row is there only if the response says the backtest assumes them given.
    said = "the backtest assumes all approvals are given (BOT_MODE=approval is not simulated)"
    assert dict((r[0], r[2]) for r in run_js("assumptionRows(%s)" % json.dumps({"approvals": said})))["approvals"] == said
    assert "approvals" not in dict((r[0], r[2]) for r in run_js("assumptionRows({})"))


def test_rating_filter_select_is_filled_and_sent_only_to_the_backtest(page):
    sent, costs, off, labels = page("""
      const p = await loaded();
      await p.backtested(BT());
      const labels = p.el("bt-rating").options.map(o => [o.value, o.textContent]);
      p.change("bt-rating", "not_sell");
      p.el("bt-run").click(); await p.settle();
      const sent = p.query("/api/backtest?");
      await p.respond("/api/backtest", 200, BT());
      const costs = p.query("/api/backtest/costs");
      await p.respond("/api/backtest/costs", 200, { rows: [], break_even_brackets: [] });
      p.change("bt-rating", "off");
      p.el("bt-run").click(); await p.settle();
      return [sent, costs, p.query("/api/backtest?"), labels];
    """)
    assert sent == {**FIRST_QUERY, "rating_filter": "not_sell"}
    assert costs == FIRST_QUERY, "the costs do not use the filter"
    assert re.search(r"JOB_BACKTEST_ONLY = \[[^\]]*\"rating_filter\"", SCRIPT), "never in the studies, not even as jobs"
    assert off == FIRST_QUERY
    assert labels[0] == ["off", "Off"] and [v for v, _ in labels] == ["off", "not_sell", "buy"]


def test_bot_config_brings_the_rating_filter_and_assumptions_show_it():
    base = {"symbol": "SPY", "params": {"short_window": 20, "long_window": 50}}
    assert run_js("botConfig(%s).rating_filter" % json.dumps({**base, "rating_filter": {"mode": "buy"}})) == "buy"
    assert run_js("botConfig(%s).rating_filter" % json.dumps({**base, "rating_filter": {"mode": "not_sell"}})) == "not_sell"
    for rf in (None, {"mode": "off"}, {"mode": "other"}, "buy"):
        assert "rating_filter" not in run_js("botConfig(%s)" % json.dumps({**base, "rating_filter": rf}))
    assert "rating_filter" not in run_js("botConfig(%s)" % json.dumps(base))
    used = {"mode": "not_sell", "used": True, "reason": None, "daily": "same_bars", "data_source": "mock", "rule": "r"}
    down = {**used, "mode": "buy", "daily": "download", "data_source": "yahoo"}
    off = {"mode": "buy", "used": False, "reason": "Consensus filter not used: simulated series; filter off, no BUY skipped",
           "daily": None, "data_source": None, "rule": "r"}
    got = run_js("[ratingAssumptionText(%s), ratingAssumptionText(%s), ratingAssumptionText(%s), ratingAssumptionText(null), "
                 "ratingAssumptionText({ mode: 'x' })]" % (json.dumps(used), json.dumps(down), json.dumps(off)))
    assert got == ["not sell (strong buy, buy or neutral), closed days: same bars as the backtest",
                   "buy only (strong buy or buy), closed days: 1d candles downloaded (yahoo)",
                   "not used: " + off["reason"], None, None]
    rows = dict((r[0], r[2]) for r in run_js("assumptionRows(%s)" % json.dumps({"rating_filter": used})))
    assert rows["rating_filter"] == got[0]
    assert "rating_filter" not in dict((r[0], r[2]) for r in run_js("assumptionRows({})")), "without a requested filter no line"


def test_backtest_note_counts_the_buys_skipped_by_the_rating_filter(page):
    used = {"mode": "not_sell", "used": True, "reason": None, "daily": "same_bars", "data_source": "mock", "rule": "r"}
    note, hidden = page("""
      const p = await loaded();
      await p.backtested(BT({ rating_skipped_buys: 7 }, { assumptions: %s }));
      return [p.el("bt-rating-note").textContent, p.el("bt-rating-note").hidden];
    """ % json.dumps({"rating_filter": used}))
    assert hidden is False
    assert note == ("Simulated consensus filter: not sell (strong buy, buy or neutral), closed days: same bars as the backtest. BUYs skipped by the consensus filter: 7.")


def test_page_strategy_menu_comes_from_the_catalog_and_ma_request_is_unchanged(page):
    u = page("""
      const p = await loaded({ strategies: "manual" });
      const before = p.el("bt-strategy").options.map(o => [o.value, o.textContent]);
      await p.backtested(BT());
      const first = p.query("/api/backtest?");
      await p.respond("/api/strategies", 200, CATALOG());
      const after = p.el("bt-strategy").options.map(o => [o.value, o.textContent]);
      p.el("bt-run").click(); await p.settle();
      const ma = p.query("/api/backtest?");
      await p.backtested(BT());
      return { before, after, first, ma, costs: p.query("/api/backtest/costs"), sent: p.sentTo("/api/strategies"),
               value: p.el("bt-strategy").value, note: p.el("bt-strategy-note").hidden, box: p.el("bt-strategy-box").hidden };
    """)
    assert u["before"] == [["moving_average_crossover", "Moving-average crossover (SMA)"]], "before the catalog only the moving averages"
    assert u["after"] == [["moving_average_crossover", "Moving-average crossover (SMA)"], ["rsi_macd_fuzzy", "RSI + MACD + stochastic (fuzzy rules)"],
                          ["volatility_breakout", "Breakout after a volatility squeeze"]]
    assert u["first"] == FIRST_QUERY and u["ma"] == FIRST_QUERY and u["costs"] == FIRST_QUERY, "moving averages: the usual request"
    assert u["sent"] == 1 and u["value"] == "moving_average_crossover" and u["note"] is True and u["box"] is False


def test_page_old_api_without_strategies_hides_the_menu_and_other_errors_can_be_retried(page):
    u = page("""
      const out = {};
      let p = await loaded({ strategies: "manual" });
      await p.respond("/api/strategies", 404, { detail: "Not Found" });
      out.old = { box: p.el("bt-strategy-box").hidden, note: p.el("bt-strategy-note").textContent, button: !!p.el("bt-strategy-note").querySelector("button") };
      p = await loaded({ strategies: "manual" });
      await p.respond("/api/strategies", 500, { detail: "<b>failure</b>" });
      const note = p.el("bt-strategy-note");
      out.err = { text: note.textContent, html: note.innerHTML, button: note.querySelector("button").textContent, cls: note.className,
                  options: p.el("bt-strategy").options.length };
      note.querySelector("button").click(); await p.settle();
      await p.respond("/api/strategies", 200, CATALOG());
      out.retried = { note: note.hidden, options: p.el("bt-strategy").options.length, sent: p.sentTo("/api/strategies") };
      p = await loaded({ strategies: "manual" });
      await p.respond("/api/strategies", 200, { strategies: "bogus" });
      out.shape = p.el("bt-strategy-note").textContent;
      return out;
    """)
    assert u["old"] == {"box": True, "note": "Strategies: moving averages only (this API does not have /api/strategies).", "button": False}
    assert u["err"]["text"] == "Strategies: catalog not loaded (error 500: <b>failure</b>); for now only moving averages.Retry"
    assert u["err"]["html"] == "" and u["err"]["button"] == "Retry" and "error" in u["err"]["cls"] and u["err"]["options"] == 1
    assert u["retried"] == {"note": True, "options": 3, "sent": 2}
    assert u["shape"].startswith("Strategies: catalog not loaded (invalid response)")


def test_page_rsi_fields_come_from_the_catalog_and_the_request_has_no_sma(page):
    u = page(SP + """
      const p = await loaded();
      await p.backtested(BT());
      """ + RSI_PICK + """
      const main = p.el("bt-strategy-main").children, more = p.el("bt-strategy-more-fields").children;
      const shape = { main: main.map(l => [l.attrs.for, l.children[0].textContent, l.children[1].id, l.children[1].type,
                                           l.children[1].attrs.min, l.children[1].attrs.max]),
                      more: more.map(l => l.attrs.for), moreHidden: p.el("bt-strategy-more").hidden, mainHidden: p.el("bt-strategy-main").hidden,
                      sma: [p.el("bt-short-box").hidden, p.el("bt-long-box").hidden], sigma: [sp("sigma").type, sp("sigma").attrs.inputmode] };
      p.el("bt-run").click(); await p.settle();
      const q = p.query("/api/backtest?");
      await p.backtested(BT({ strategy: "rsi_macd_fuzzy", params: %s }));
      const costs = p.query("/api/backtest/costs"), params = p.el("bt-params").textContent;
      // Back to the moving averages: the RSI fields disappear, the SMAs return, the request is the usual one.
      p.change("bt-strategy", "moving_average_crossover");
      const back = { main: p.el("bt-strategy-main").children.length, hidden: p.el("bt-strategy-main").hidden, more: p.el("bt-strategy-more").hidden };
      p.el("bt-run").click(); await p.settle();
      return { shape, q, costs, back, ma: p.query("/api/backtest?"), params };
    """ % json.dumps(RSI_PARAMS))
    s = u["shape"]
    assert s["main"] == [["bt-sp-rsi_window", "RSI (candles)", "bt-sp-rsi_window", "number", "2", "200"],
                         ["bt-sp-macd_fast", "MACD fast", "bt-sp-macd_fast", "number", "2", "200"],
                         ["bt-sp-macd_slow", "MACD slow", "bt-sp-macd_slow", "number", "2", "400"],
                         ["bt-sp-macd_signal", "MACD signal", "bt-sp-macd_signal", "number", "2", "200"],
                         ["bt-sp-sto_k", "Stochastic %K (candles)", "bt-sp-sto_k", "number", "2", "200"]]
    assert len(s["more"]) == 10 and s["more"][0] == "bt-sp-sto_smooth" and s["moreHidden"] is False and s["mainHidden"] is False
    assert s["sma"] == [True, True] and s["sigma"] == ["text", "decimal"]
    assert u["q"] == RSI_QUERY and u["costs"] == RSI_QUERY, "strategy and only its own fields, never the SMAs"
    assert u["back"] == {"main": 0, "hidden": True, "more": True} and u["ma"] == FIRST_QUERY
    assert "strategy RSI + MACD + stochastic (fuzzy rules) (RSI 7 · MACD 12/26/9 · stochastic 14/3 · threshold 0.1)" in u["params"]


def test_page_wrong_strategy_field_is_not_sent_and_opens_the_other_parameters(page):
    u = page(SP + """
      const p = await loaded();
      await p.backtested(BT());
      """ + RSI_PICK + """
      sp("rsi_window").value = "1"; sp("sigma").value = "0";
      const before = p.sentTo("/api/backtest");
      p.el("bt-run").click(); await p.settle();
      const out = { sent: p.sentTo("/api/backtest") - before, text: p.el("bt-params").textContent, focus: p.look().focus,
                    invalid: [sp("rsi_window").attrs["aria-invalid"], sp("sigma").attrs["aria-invalid"], sp("macd_fast").attrs["aria-invalid"]] };
      sp("rsi_window").value = "7";
      p.el("bt-strategy-more").open = false;
      p.el("bt-run").click(); await p.settle();
      out.more = { open: p.el("bt-strategy-more").open, focus: p.look().focus, sent: p.sentTo("/api/backtest") - before };
      // Values written in RSI stay when returning to RSI after the moving averages.
      p.change("bt-strategy", "moving_average_crossover"); """ + RSI_PICK + """
      out.kept = [sp("rsi_window").value, sp("sigma").value];
      return out;
    """)
    assert u["sent"] == 0 and u["focus"] == "bt-sp-rsi_window"
    assert u["text"] == ("Error: RSI (candles): enter a whole number between 2 and 200. Width of the Gaussians (σ): enter a number greater than 0 and at most 10.")
    assert u["invalid"] == ["true", "true", None]
    assert u["more"] == {"open": True, "focus": "bt-sp-sigma", "sent": 0}
    assert u["kept"] == ["7", "0"]


def test_page_ma_only_studies_are_locked_for_rsi_and_the_others_send_the_strategy(page):
    u = page(SP + """
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => { p.el(id).open = true; (p.el(id).listeners.toggle || []).forEach(f => f({})); };
      """ + RSI_PICK + """
      p.el("bt-run").click(); await p.settle();
      await p.backtested(BT({ strategy: "rsi_macd_fuzzy", params: %s }));
      const sum = (s) => ({ disabled: p.el(`study-${s}-summary`).attrs["aria-disabled"] || null,
                            described: p.el(`study-${s}-summary`).attrs["aria-describedby"] || null,
                            lock: p.el(`study-${s}-lock`).hidden ? "" : p.el(`study-${s}-lock`).textContent });
      const locks = Object.fromEntries(["holdout", "mc", "signal", "grid", "multi"].map(s => [s, sum(s)]));
      // Click on the locked title: it does not open; open all the same (from code), no request and the reason in the box.
      let prevented = false;
      p.el("study-holdout-summary").listeners.click.forEach(f => f({ preventDefault: () => { prevented = true; } }));
      open("study-holdout"); open("study-grid"); open("study-mc"); await p.settle();
      const out = { locks, prevented, holdout: p.sentTo("/api/backtest/holdout"), grid: p.sentTo("/api/backtest/grid"),
                    body: p.el("study-grid-body").textContent, mc: p.query("/api/backtest/monte-carlo") };
      // Moving averages again: after the backtest the studies unlock.
      p.change("bt-strategy", "moving_average_crossover");
      p.el("bt-run").click(); await p.settle(); await p.backtested(BT());
      out.after = sum("holdout");
      return out;
    """ % json.dumps(RSI_PARAMS))
    lock = {"disabled": "true", "described": None, "lock": "Only for “Moving-average crossover”: it searches pairs of averages."}
    assert u["locks"]["holdout"] == {**lock, "described": "study-holdout-lock"} and u["locks"]["grid"] == {**lock, "described": "study-grid-lock"}
    for s in ("mc", "signal", "multi"):
        assert u["locks"][s] == {"disabled": None, "described": None, "lock": ""}, s
    assert u["prevented"] is True and u["holdout"] == 0 and u["grid"] == 0
    assert u["body"] == "Only for “Moving-average crossover”: it searches pairs of averages."
    assert u["mc"] == {**RSI_QUERY, "method": "shuffle"}, "the other studies send strategy and fields"
    assert u["after"] == {"disabled": None, "described": None, "lock": ""}


def test_page_lens_only_with_target_and_stop_only_finer_candles_and_only_in_the_backtest_request(page):
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      const lens = () => ({ disabled: p.el("bt-lens").disabled, value: p.el("bt-lens").value,
        off: p.el("bt-lens-off").hidden ? "" : p.el("bt-lens-off").textContent,
        on: p.el("bt-lens").options.filter(o => !o.disabled).map(o => o.value) });
      const out = { start: lens(), labels: p.el("bt-lens").options.map(o => o.textContent) };
      p.input("bt-target", "10"); out.target = lens();
      p.input("bt-stop", "5"); out.both = lens();
      p.change("bt-lens", "5m");
      p.el("bt-run").click(); await p.settle();
      out.q = p.query("/api/backtest?");
      await p.backtested(BT());
      out.costs = p.query("/api/backtest/costs");
      // 1-hour candles: 1h is no longer finer and cannot be chosen; with 1-minute none lens.
      p.change("bt-interval", "1h"); out.hour = lens();
      p.change("bt-lens", "1h"); p.change("bt-interval", "1d"); p.change("bt-interval", "1h"); out.reset = lens();
      p.change("bt-interval", "1m"); out.minute = lens();
      // Stop emptied after choosing the lens: the lens does not start.
      p.change("bt-interval", "1d"); p.change("bt-lens", "15m"); p.input("bt-stop", "");
      p.el("bt-run").click(); await p.settle();
      out.noStop = p.query("/api/backtest?");
      return out;
    """)
    assert u["labels"] == ["None (conservative rule)", "1 minute", "5 minutes", "15 minutes", "30 minutes", "1 hour"]
    lens_off = "Lens off: take profit and stop loss (or trailing stop) are required, otherwise no candle touches two levels."
    assert u["start"] == {"disabled": True, "value": "off", "off": lens_off, "on": ["off", "1m", "5m", "15m", "30m", "1h"]}
    assert u["target"]["disabled"] is True and u["both"]["disabled"] is False and u["both"]["off"] == ""
    assert u["q"] == {**FIRST_QUERY, "stop_loss_pct": "5", "take_profit_pct": "10", "lens": "5m"}
    assert u["costs"] == {**FIRST_QUERY, "stop_loss_pct": "5", "take_profit_pct": "10"}, "the costs do not use the lens"
    assert u["hour"]["on"] == ["off", "1m", "5m", "15m", "30m"] and u["reset"]["value"] == "off"
    assert u["minute"] == {"disabled": True, "value": "off", "off": "Lens not available: there are no candles finer than 1 minute.", "on": ["off"]}
    assert "lens" not in u["noStop"]
    assert '"lens"' in SCRIPT[SCRIPT.index("const JOB_BACKTEST_ONLY"):SCRIPT.index("const JOB_ID_RE")], "never in the studies as a job"


def test_page_lens_answer_shows_the_assumption_and_the_ambiguous_bars(page):
    u = page("""
      const p = await loaded();
      const used = { requested: "5m", used: true, reason: null, interval: "5m", period: "60d", data_source: "yfinance", rows: 17280,
                     start: "2026-10-01T13:30:00", end: "2026-11-27T20:55:00", sha256: "c".repeat(64) };
      const v = await p.backtested(BT({ lens: { used: true, ambiguous_bars: 3, resolved: 2, unresolved: 1 } }, { assumptions: { lens: used } }));
      return { assume: v["bt-assumptions-body"].html, more: v["more-stats-body"].html };
    """)
    assert '<span>Lens</span><span data-field="lens">5 minutes, 17,280 candles from 2026-10-01 13:30 to 2026-11-27 20:55 (UTC time) (period 60d)</span>' in u["assume"]
    assert "Lens on ambiguous bars" in u["more"] and "Ambiguous bars 3 · decided by the lens 2 · conservative rule 1" in u["more"]


def test_page_status_shows_the_strategy_and_its_exits_in_the_bot(page):
    ex = {"stop_loss_pct": 5, "take_profit_pct": 10, "trailing_pct": None, "rule": "rule",
          "trade": {"entry_order_id": "o1", "entry_bar": "2026-12-01", "entry_price": 101.23, "stop_level": 96.1685, "target_level": 111.353,
                    "trailing_level": None, "peak": 104, "checked_through": "2026-12-04", "rebuilt": False},
          "stopped": True, "last_exit": None, "prudent_bars": 0, "note": None}
    fired = {"bar": "2026-12-05", "reason": "take_profit", "level_price": 111.353, "fill_price": 111.3, "order_id": "o2", "at": "x"}
    u = page("""
      const rows = (p) => [...p.el("status").innerHTML.matchAll(/<span>(.*?)<\\/span><span>(.*?)<\\/span>/g)].map(m => [m[1], m[2]]);
      const out = {};
      let p = await loaded();
      out.ma = rows(p);
      p = await loaded({}, STATUS({ strategy: "rsi_macd_fuzzy", params: { short_window: null, long_window: null, fee_bps: 5 },
        strategy_params: %s, strategy_exits: %s, last_signal: { action: "SELL", close: 111.3, strategy_exit: { state: {}, fired: %s } } }));
      out.rsi = rows(p);
      p = await loaded({}, STATUS({ strategy_exits: null }));
      out.off = rows(p);
      const evil = "<img src=x onerror=a()>";
      p = await loaded({}, STATUS({ strategy_exits: { stop_loss_pct: 5, note: evil, trade: { entry_bar: evil, entry_price: 1 } } }));
      out.evil = p.el("status").innerHTML;
      return out;
    """ % (json.dumps(RSI_PARAMS), json.dumps(ex), json.dumps(fired)))
    ma = dict(u["ma"])
    assert ma["Strategy"] == "Moving-average crossover (SMA) · SMA 20 / 50" and "SMA" not in ma
    assert "Strategy exits" not in ma, "status without the key (older server): no line"
    rsi = dict(u["rsi"])
    assert rsi["Strategy"] == "RSI + MACD + stochastic (fuzzy rules) · RSI 7 · MACD 12/26/9 · stochastic 14/3 · threshold 0.1"
    assert rsi["Strategy exits"] == ("stop 5% · target 10% · trailing off; in position since 101.23 (candle 2026-12-01): stop 96.17, target 111.35; candles checked up to 2026-12-04; no re-entry until the signal goes back to 0")
    assert rsi["Last strategy exit"] == "take profit on candle 2026-12-05: level 111.35, filled at 111.30"
    assert dict(u["off"])["Strategy exits"] == "off"
    assert "<img" not in u["evil"] and "&lt;img" in u["evil"]


def test_page_catalog_fixture_is_the_real_catalog(page):
    """The tests' CATALOG() is the real response (15 RSI fields: 5 in view and 10 in «More parameters»), API and site."""
    from fastapi.testclient import TestClient

    import main
    from web import static_api
    from web.report import strategies_response

    fake = page("return CATALOG();")
    assert fake == strategies_response(None) == static_api.strategies()
    with TestClient(main.app) as client:
        assert client.get("/api/strategies").json() == fake
    rsi = fake["strategies"][1]
    assert len(rsi["params"]) == 15 and run_js("STRATEGY_MAIN_FIELDS") == 5
    u = page(f"""
      const p = await loaded();
      {RSI_PICK}
      return {{ main: p.el("bt-strategy-main").children.length, more: p.el("bt-strategy-more-fields").children.length,
               hidden: p.el("bt-strategy-more").hidden }};
    """)
    assert u == {"main": 5, "more": 10, "hidden": False}


def test_page_lens_incomplete_reason_is_shown_in_the_lens_row(page):
    """Incomplete or unreadable lens candles (200 with the cautious rule): the «Lens» line gives the API's reason."""
    from web.report import LENS_INCOMPLETE_REASON

    reason = LENS_INCOMPLETE_REASON.format(lens="5m")
    lens = {"requested": "5m", "used": False, "reason": reason, "interval": "5m", "period": "60d", "data_source": None,
            "rows": 0, "start": None, "end": None, "sha256": None}
    u = page("""
      const p = await loaded();
      const v = await p.backtested(BT({}, { assumptions: { lens: %s } }));
      return { assume: v["bt-assumptions-body"].html, more: v["more-stats-body"].html };
    """ % json.dumps(lens))
    assert f'<span>Lens</span><span data-field="lens">{html.escape(reason, quote=False)}</span>' in u["assume"]
    assert "Lens on ambiguous bars" not in u["more"], "without metrics.lens no ambiguous-bars line"


def test_page_status_with_only_the_exit_state_in_the_last_signal(page):
    """status.json of bot_once with the stops on and still no signal: last_signal = {"strategy_exit": {...}}."""
    state = {"version": 1, "trade": None, "stopped": False, "last_exit": None, "prudent_bars": 0}
    ex = {"stop_loss_pct": 5, "take_profit_pct": 10, "trailing_pct": None, "rule": "rule", "trade": None, "stopped": False,
          "last_exit": None, "prudent_bars": 0, "note": None}
    u = page("""
      const rows = (p) => [...p.el("status").innerHTML.matchAll(/<span>(.*?)<\\/span><span>(.*?)<\\/span>/g)].map(m => [m[1], m[2]]);
      const p = await loaded({}, STATUS({ strategy_exits: %s, last_signal: { strategy_exit: { state: %s, fired: null } } }));
      return { rows: rows(p), look: p.look(), badge: p.el("badge").textContent };
    """ % (json.dumps(ex), json.dumps(state)))
    rows = dict(u["rows"])
    assert u["look"]["state"]["status"] == "ok" and u["look"]["note"]["status"]["hidden"], "no error in the section"
    assert rows["Last signal"] == "—" and "Last strategy exit" not in rows and "Last order skipped" not in rows
    assert rows["Strategy exits"] == "stop 5% · target 10% · trailing off"
    assert u["badge"] == "STOPPED"


def test_page_use_bot_config_brings_the_strategy_its_fields_and_the_stops(page):
    status = {"symbol": "BTC-USD", "strategy": "rsi_macd_fuzzy",
              "params": {"short_window": None, "long_window": None, "fee_bps": 5, "slippage_bps": 0, "initial_capital": 10000,
                         "position_size_pct": 100, "trade_quantity": 0, "sizer": "percent", "interval": "1d", "period": "2y"},
              "strategy_params": {**RSI_PARAMS, "stop_loss_pct": 5.0, "take_profit_pct": 10.0},
              "strategy_exits": {"stop_loss_pct": 5.0, "take_profit_pct": 10.0, "trailing_pct": None, "trade": None, "stopped": False,
                                 "last_exit": None, "prudent_bars": 0, "note": None}}
    u = page(SP + """
      const p = await loaded({}, STATUS(%s));
      await p.backtested(BT());
      p.change("bt-target", "3"); p.input("bt-stop", "2"); p.change("bt-lens", "5m");
      p.el("bt-bot").click(); await p.settle();
      const out = { q: p.query("/api/backtest?"), note: p.el("bt-bot-note").textContent, strategy: p.el("bt-strategy").value,
                    rsi: sp("rsi_window").value, lens: p.el("bt-lens").value, form: p.form() };
      // Strategy that the menu does not have (catalog not arrived): the rest is loaded, the backtest does not start.
      const q = await loaded({ strategies: "manual" }, STATUS(%s));
      await q.backtested(BT());
      const before = q.sentTo("/api/backtest?");
      q.el("bt-bot").click(); await q.settle();
      out.unknown = { note: q.el("bt-bot-note").textContent, sent: q.sentTo("/api/backtest?") - before, strategy: q.el("bt-strategy").value,
                      symbol: q.el("bt-symbol").value };
      return out;
    """ % (json.dumps(status), json.dumps(status)))
    assert u["strategy"] == "rsi_macd_fuzzy" and u["rsi"] == "7" and u["lens"] == "off"
    assert u["q"] == {**RSI_QUERY, "symbol": "BTC-USD", "rsi_window": "7", "stop_loss_pct": "5", "take_profit_pct": "10"}
    assert (u["form"]["stop_loss_pct"], u["form"]["take_profit_pct"], u["form"]["trailing_pct"]) == ("5", "10", "")
    assert u["note"] == ("Bot configuration loaded: BTC-USD, 1d candles, period 2y, strategy RSI + MACD + stochastic (fuzzy rules). "
                         "Bot stops loaded: stop loss 5% · take profit 10%. Lens removed: the bot does not use it.")
    assert u["unknown"]["sent"] == 0 and u["unknown"]["strategy"] == "moving_average_crossover" and u["unknown"]["symbol"] == "BTC-USD"
    assert u["unknown"]["note"] == ("The bot uses the strategy “RSI + MACD + stochastic (fuzzy rules)”, which the form does not have (strategy catalog loading): symbol, candles, period, capital and costs are loaded; choose the strategy and run the backtest. Bot stops loaded: stop loss 5% · take profit 10%.")


@needs_node
def test_history_keeps_strategy_and_lens_and_reads_old_entries_as_moving_averages():
    body = {**HBODY, "metrics": {**HBODY["metrics"], "strategy": "rsi_macd_fuzzy", "params": RSI_PARAMS},
            "assumptions": {**HASSUME, "lens": {"requested": "5m", "used": False, "reason": "x"}}}
    e = run_js(f"historyEntry({json.dumps(body)}, 0, 'r1')")
    assert e["strategy"] == "rsi_macd_fuzzy" and e["lens"] == "5m"
    assert e["strategy_params"] == {k: v for k, v in RSI_PARAMS.items() if k not in
                                    ("initial_capital", "fee_bps", "risk_free_rate", "execution", "slippage_bps", "position_size_pct",
                                     "stop_loss_pct", "take_profit_pct", "trailing_pct")}
    ma = run_js(f"historyEntry({json.dumps({**HBODY, 'metrics': {**HBODY['metrics'], 'strategy': 'moving_average_crossover'}})}, 0, 'm1')")
    assert "strategy" not in ma and "lens" not in ma, "moving averages: the usual line"
    hostile = {**hist_entry(1), "strategy": "rsi_macd_fuzzy", "strategy_params": {"rsi_window": 7, "<b>": 1, "fee_bps": 5, "sigma": "x"}, "lens": "2m"}
    clean = run_js(f"historySanitize([{json.dumps(hostile)}]).entries[0]")
    assert clean["strategy_params"] == {"rsi_window": 7} and "lens" not in clean
    keys = run_js(f"""(() => {{ const a = historyEntry({json.dumps(body)}, 0, 'a'), b = historyEntry({json.dumps(HBODY)}, 0, 'b');
      const c = {{ ...a, lens: undefined }}; return [historyKey(a) === historyKey(b), historyKey(a) === historyKey(c),
      historyKey(b) === historyKey(historyEntry({json.dumps(HBODY)}, 5, 'z'))]; }})()""")
    assert keys == [False, False, True]
    cmp = run_js(f"historyCompare([{json.dumps(hist_entry(1))}, historyEntry({json.dumps(body)}, 0, 'r1')])")
    rows = {r["label"]: [c["text"] for c in r["cells"]] for g in cmp["groups"] for r in g["rows"]}
    assert rows["Strategy"] == ["Moving-average crossover (SMA)", "RSI + MACD + stochastic (fuzzy rules)"]
    assert rows["Strategy parameters"] == ["—", "RSI 7 · MACD 12/26/9 · stochastic 14/3 · threshold 0.1"]
    assert rows["Short / long SMA"] == ["6 / 50", "—"] and rows["Lens"] == ["none", "5 minutes"]
    assert cmp["heads"][1]["sub"] == "SPY 1d · RSI 7 · MACD 12/26/9 · stochastic 14/3 · threshold 0.1"


def test_history_keeps_channel_and_rating_filter_in_the_entry_and_in_the_key():
    plain_body = HBODY
    chan = {**HBODY, "metrics": {**HBODY["metrics"], "params": {**HBODY["metrics"]["params"], "trailing_channel_bars": 10}}}
    rated = {**HBODY, "assumptions": {**HASSUME, "rating_filter": {"mode": "not_sell", "used": False, "reason": "x"}}}
    e = run_js(f"historyEntry({json.dumps(chan)}, 0, 'c1')")
    assert e["channel"] == 10 and "rating" not in e
    r = run_js(f"historyEntry({json.dumps(rated)}, 0, 'r1')")
    assert r["rating"] == "not_sell" and "channel" not in r
    plain = run_js(f"historyEntry({json.dumps(plain_body)}, 0, 'p1')")
    assert "channel" not in plain and "rating" not in plain, "without channel and filter: the usual line"
    keys = run_js(f"""(() => {{ const a = historyEntry({json.dumps(plain_body)}, 0, 'a'), b = historyEntry({json.dumps(chan)}, 0, 'b'),
      c = historyEntry({json.dumps(rated)}, 0, 'c'), d = historyEntry({json.dumps(chan)}, 7, 'd');
      return [historyKey(a) === historyKey(b), historyKey(a) === historyKey(c), historyKey(b) === historyKey(c), historyKey(b) === historyKey(d)]; }})()""")
    assert keys == [False, False, False, True]
    hostile = {**hist_entry(1), "channel": 1, "rating": "sell"}
    clean = run_js(f"historySanitize([{json.dumps(hostile)}, {json.dumps({**hist_entry(2), 'channel': 20, 'rating': 'buy'})}]).entries")
    assert "channel" not in clean[0] and "rating" not in clean[0]
    assert clean[1]["channel"] == 20 and clean[1]["rating"] == "buy"


def test_page_history_redo_puts_channel_and_rating_filter_back(page):
    entry = {**hist_entry(1), "channel": 12, "rating": "buy"}
    stored = json.dumps([entry])
    u = page(SP + f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      await p.backtested(BT());
      {OPEN_HISTORY}
      p.el("history-table").listeners.click.forEach(f => f({{ target: {{ closest: (sel) =>
        sel === "button[data-redo]" ? {{ dataset: {{ redo: "k1-x" }} }} : null }} }}));
      await p.settle();
      return {{ channel: p.el("bt-channel").value, rating: p.el("bt-rating").value, q: p.query("/api/backtest", -1) }};
    """)
    assert u["channel"] == "12" and u["rating"] == "buy"
    assert u["q"]["trailing_channel_bars"] == "12" and u["q"]["rating_filter"] == "buy"


def test_page_history_redo_puts_strategy_fields_and_lens_back(page):
    rsi_entry = {**hist_entry(1, params={"stop_loss_pct": 5.0, "take_profit_pct": 10.0}), "strategy": "rsi_macd_fuzzy",
                 "strategy_params": {"rsi_window": 7, "sigma": 0.25}, "lens": "15m"}
    stored = json.dumps([rsi_entry, {**hist_entry(2), "strategy": "unknown_x", "strategy_params": {}}])
    u = page(SP + f"""
      const p = await loaded({{ local: "real", localSaved: {{ "{HKEY}": {json.dumps(stored)} }} }});
      await p.backtested(BT());
      {OPEN_HISTORY}
      const redo = (id) => p.el("history-table").listeners.click.forEach(f => f({{ target: {{ closest: (sel) =>
        sel === "button[data-redo]" ? {{ dataset: {{ redo: id }} }} : null }} }}));
      const table = p.el("history-table").innerHTML;
      redo("k1-x"); await p.settle();
      const out = {{ table, q: p.query("/api/backtest", -1), strategy: p.el("bt-strategy").value, sigma: sp("sigma").value, lens: p.el("bt-lens").value }};
      await p.backtested(BT());
      const before = p.sentTo("/api/backtest?");
      redo("k2-x"); await p.settle();
      out.unknown = {{ sent: p.sentTo("/api/backtest?") - before, text: p.el("bt-params").textContent }};
      return out;
    """)
    assert u["strategy"] == "rsi_macd_fuzzy" and u["sigma"] == "0.25" and u["lens"] == "15m"
    assert u["q"]["strategy"] == "rsi_macd_fuzzy" and u["q"]["rsi_window"] == "7" and u["q"]["sigma"] == "0.25" and u["q"]["lens"] == "15m"
    assert "short_window" not in u["q"] and u["q"]["dataset"] == SHA_A
    assert "<th scope=\"col\">Strategy</th>" in u["table"] and "RSI 7 · MACD —/—/— · stochastic —/— · threshold —" in u["table"]
    assert u["unknown"]["sent"] == 0 and u["unknown"]["text"].startswith("Error: the run uses the strategy “unknown_x”, which the form does not have")


def test_page_static_site_reads_the_catalog_from_python(page):
    u = page("""
      const s = makePage({ staticSite: true }); await s.settle();
      s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) },
        api: { strategies: () => ({ default: "moving_average_crossover", strategies: [] }) }, index: { symbols: {} } })`);
      const ok = await s.run('staticGet("/api/strategies", new URLSearchParams())');
      s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x) }, api: {}, index: { symbols: {} } })`);
      const old = await s.run('staticGet("/api/strategies", new URLSearchParams())');
      return { ok, old, asked: s.sentTo("/api/") };
    """)
    assert u["ok"] == {"ok": True, "status": 200, "body": {"default": "moving_average_crossover", "strategies": []}}
    assert u["old"]["status"] == 404 and "is not available without a server" in u["old"]["body"]["detail"]
    assert u["asked"] == 0
    # Without a server the catalog is requested when Python is there (after the first backtest), never on opening.
    assert 'if (STATIC && pyLoaded && strategyState === "idle") loadStrategies();' in function_body("backtest")
    assert re.search(r"\nif \(!STATIC\) loadStrategies\(\);", SCRIPT)


def test_smoke_scripts_cover_strategies():
    dash = (ROOT / "tools" / "smoke_dashboard.sh").read_text(encoding="utf-8")
    static = (ROOT / "tools" / "smoke_static.sh").read_text(encoding="utf-8")
    for text in (dash, static):
        for needle in ('set("bt-strategy", "rsi_macd_fuzzy")', 'set("bt-lens", "5m")', "Strategy exits", "exitsText(",
                       "STOP_LOSS_PCT=5 TAKE_PROFIT_PCT=10", "Bot stops loaded", "study-${s}-summary", "scrollWidth"):
            assert needle in text, needle
        assert "the bot does not apply them" not in text and "Stops cleared: the bot does not use them." not in text
    assert "$API_URL/api/strategies" in dash and "check_strategies \"[$W×$H]\"" in dash
    assert "static_api.strategies()" in static and "check_strategies_static \"[$W×$H]\"" in static
    assert 'header access-control-allow-origin -H "Origin: $PAGE_ORIGIN" "$API_URL/api/strategies"' in dash, "CORS of the GET with PAGES=1"
    # status.json of bot_once with only the exits status in last_signal (stops on, no signal yet).
    assert 's["last_signal"] = {"strategy_exit": {"state":' in static and 'assert u["signal"] == "—" and u["fired"] is None' in static


# ------------------------------------------- Relative metrics, risk profile, months
# The bot's months cases are those of the shared fixture
# tests/fixtures/bot_months.json (10 cases, with «extreme» and «extreme_sums» added in review): the page must give
# exactly their `expected`, that is core.bot_months.bot_monthly on the same rows. The rule is the server's.
from core.bot_months import BOT_MONTHS_RULE as BOT_MONTHS_RULE_TEXT, bot_monthly  # noqa: E402

FIXTURE_BOT_MONTHS = Path(__file__).resolve().parent / "fixtures" / "bot_months.json"
BOT_MONTH_FIXTURE = json.loads(FIXTURE_BOT_MONTHS.read_text(encoding="utf-8"))
BOT_MONTH_NAMES = ("base", "gap", "mock", "invalid", "same_month", "empty", "zero_equity", "formats", "extreme", "extreme_sums")
BOT_MONTH_CASES = [(c["name"], c["rows"]) for c in BOT_MONTH_FIXTURE]
BOT_MONTH_EXPECTED = {c["name"]: c["expected"] for c in BOT_MONTH_FIXTURE}


def _row(ts, equity, price, source="yahoo"):
    return {"timestamp": ts, "equity": equity, "price": price, "data_source": source}


# Rows that JSON and CSV can give and that the rule discards or accepts the same way in Python and in JS:
# booleans and texts are not numbers, the timestamp applies only if the regex covers the whole text (no trailing «\n»),
# equity 0 valid and price 0 not, time zones other than UTC discarded.
BOT_MONTH_EDGE_ROWS = [
    _row("2026-01-02T10:00:00+00:00", 10000, 100), _row("2026-01-03T10:00:00+00:00", True, 100),
    _row("2026-01-04T10:00:00+00:00", 10010, False), _row("2026-01-05T10:00:00+00:00", "10020", 100),
    _row("2026-01-06T10:00:00+00:00", 10030, "100"), _row("2026-01-07T10:00:00+00:00\n", 10040, 100),
    _row("2026-01-08T10:00:00-00:00", 10050, 100), _row(" 2026-01-09T10:00:00Z", 10060, 100),
    _row("2026-01-10T10:00:00.1234567890Z", 10070, 100), _row(20260111, 10080, 100), _row(None, 10090, 100),
    _row("2026-01-31T10:00:00Z", 10100, 101), {"timestamp": "2026-02-01T10:00:00Z", "equity": 10150},
    _row("2026-02-27T10:00:00Z", 0, 100), _row("2026-03-31T10:00:00Z", 10, 100, None), ["2026-03-31T11:00:00Z", 10, 100],
    "text", None, _row("2026-04-30T10:00:00Z", 12, 99.5, "mock"),
]


def test_bot_month_fixture_has_the_ten_cases_of_the_lot_d():
    assert tuple(c["name"] for c in BOT_MONTH_FIXTURE) == BOT_MONTH_NAMES
    for name, rows in BOT_MONTH_CASES:   # the fixture is exactly the server's function
        assert bot_monthly(rows) == BOT_MONTH_EXPECTED[name], name


def _same_json(a, b) -> bool:
    """Same JSON up to 1 versus 1.0 (JSON.stringify does not write «.0»): equal numbers, booleans never equal to 0/1."""
    def norm(x):
        if isinstance(x, bool) or x is None or isinstance(x, str):
            return x
        if isinstance(x, (int, float)):
            return ("n", float(x))
        if isinstance(x, list):
            return [norm(v) for v in x]
        return {k: norm(v) for k, v in x.items()}
    return norm(a) == norm(b)


def _js_bot_monthly_all(cases):
    return run_js("[" + ", ".join(f"botMonthly({json.dumps(rows)})" for _, rows in cases) + "]")


@needs_node
def test_bot_monthly_in_the_page_is_exactly_the_shared_rule():
    got = _js_bot_monthly_all(BOT_MONTH_CASES)
    assert len(got) == len(BOT_MONTH_NAMES) == 10
    for (name, _), g in zip(BOT_MONTH_CASES, got):
        # Exact equality (same numbers bit for bit, same keys, null where Python has None).
        assert _same_json(g, BOT_MONTH_EXPECTED[name]), (name, g, BOT_MONTH_EXPECTED[name])
    # Boundary rows outside the fixture: same response as the server's function.
    edge = run_js(f"botMonthly({json.dumps(BOT_MONTH_EDGE_ROWS)})")
    ref = bot_monthly(BOT_MONTH_EDGE_ROWS)
    assert _same_json(edge, ref), (edge, ref)
    assert ref["summary"]["skipped_rows"] == 14 and ref["cycles"] == 5 and ref["months"][2]["return_pct"] is None


@needs_node
def test_bot_monthly_hand_checked_values_of_the_plan():
    by = dict(zip([c[0] for c in BOT_MONTH_CASES], _js_bot_monthly_all(BOT_MONTH_CASES)))
    b = by["base"]
    assert [m["month"] for m in b["months"]] == ["2026-01", "2026-02", "2026-04"]
    jan, feb, apr = b["months"]
    assert jan["return_pct"] == (10100 / 10000 - 1) * 100 and jan["buy_hold_pct"] == (101 / 100 - 1) * 100 and jan["partial"]
    assert feb["return_pct"] == (10302.01 / 10100 - 1) * 100 and abs(feb["return_pct"] - 2.0) < 1e-3
    assert feb["buy_hold_pct"] == (100 / 101 - 1) * 100 and not feb["partial"] and not feb["simulated"]
    assert apr["gap_before"] and apr["partial"] and apr["simulated"] and apr["mock_cycles"] == 1 and apr["cycles"] == 2
    s = b["summary"]
    assert s["full_months"] == 1 and s["simulated_months"] == 1 and s["mean_full_pct"] == feb["return_pct"]
    assert s["compounded_pct"] == (10404 / 10000 - 1) * 100 and abs(s["compounded_pct"] - 4.04) < 1e-9
    assert (b["first"], b["last"], b["cycles"]) == ("2026-01-15T10:00:00+00:00", "2026-04-30T10:00:00+00:00", 6)
    # Compound months = total return (required), even with a month's pause.
    for name in ("base", "gap", "mock"):
        prod = 1.0
        for m in by[name]["months"]:
            prod *= 1 + m["return_pct"] / 100
        assert abs((prod - 1) * 100 - by[name]["summary"]["compounded_pct"]) <= 1e-12 * 100, name
    assert by["invalid"]["summary"]["skipped_rows"] == 5 and by["invalid"]["cycles"] == 3
    assert by["same_month"]["months"][0]["partial"] and not by["same_month"]["months"][0]["gap_before"]
    assert by["same_month"]["summary"]["mean_full_pct"] is None and by["same_month"]["summary"]["full_months"] == 0
    assert by["empty"] == {"first": None, "last": None, "cycles": 0, "months": [], "summary": {
        "months": 0, "full_months": 0, "simulated_months": 0, "mean_full_pct": None, "buy_hold_mean_full_pct": None,
        "positive_full_months": 0, "compounded_pct": None, "buy_hold_compounded_pct": None, "skipped_rows": 0}}
    z = by["zero_equity"]["months"]
    assert z[1]["return_pct"] == -100.0 and z[2]["return_pct"] is None and by["zero_equity"]["summary"]["compounded_pct"] is None
    f = by["formats"]
    assert f["months"][0]["cycles"] == 4 and f["months"][0]["start"] == "2026-01-31T23:59:59Z" and f["summary"]["skipped_rows"] == 0
    assert by["gap"]["months"][2]["gap_before"] and by["gap"]["summary"]["full_months"] == 2   # February and May
    assert by["mock"]["months"][2]["simulated"] and by["mock"]["summary"]["full_months"] == 2   # February and April
    # Extreme numbers (bot months): a non-finite return, mean or compound is null, never Infinity.
    e, es = by["extreme"], by["extreme_sums"]
    assert e["months"][1]["return_pct"] is None and e["months"][3]["buy_hold_pct"] is None
    assert e["summary"]["full_months"] == 3 and e["summary"]["mean_full_pct"] == 5e305   # mean of the 2 full months with a return
    assert e["summary"]["compounded_pct"] is None and e["summary"]["buy_hold_compounded_pct"] is None
    assert es["summary"]["buy_hold_mean_full_pct"] is None and es["summary"]["buy_hold_compounded_pct"] == 1e308


def test_bot_months_rule_in_the_page_is_the_one_of_the_server():
    m = re.search(r'const BOT_MONTHS_RULE = ((?:"[^"]*"\s*\+?\s*)+);', SCRIPT)
    assert m, "BOT_MONTHS_RULE not found"
    page_rule = "".join(json.loads(x) for x in re.findall(r'"[^"]*"', m.group(1)))
    try:
        from core.bot_months import BOT_MONTHS_RULE
    except ImportError:
        BOT_MONTHS_RULE = BOT_MONTHS_RULE_TEXT   # the text the module had at import
    assert page_rule == BOT_MONTHS_RULE


def flat(markup: str) -> str:
    """Text of the markup with spaces collapsed to one and entities decoded, as someone looking at the page reads it."""
    return re.sub(r"\s+", " ", html.unescape(text_of(markup))).strip()


RELATIVE_REL = {"method": "Returns per bar…", "bars": 454, "dropped_bars": 0, "few_bars": False, "beta": 0.4703,
       "alpha_annual_pct": -3.06, "correlation": 0.6854, "tracking_error_pct": 14.74, "information_ratio": -0.541,
       "active_return_annual_pct": -7.97, "notes": []}


def _profile(**extra):
    p = {"bars": 455, "max_drawdown_pct": -14.65, "annual_volatility_pct": 13.88, "total_return_pct": -6.21,
         "recovery_factor": -0.424, "time_under_water_bars": None, "time_under_water_days": None,
         "time_under_water_text": "not recovered (below the high for 185 bars)",
         "worst_drawdown": {"depth_pct": -14.65, "peak": "2025-05-02", "trough": "2025-09-18", "recovery": None,
                            "recovered": False, "bars_under_water": 185},
         "avg_time_under_water_bars": 6.4, "drawdowns": 17, "recovered_drawdowns": 16, "level": "moderate",
         "level_text": "moderate (neither cautious nor aggressive)", "recovery": "not recovered",
         "recovery_text": "not recovered: at the end of the period equity is still below the high before the worst drawdown"}
    p.update(extra)
    return p


RELATIVE_RULES = ("Our own thresholds, to be tuned: cautious if max drawdown < 10% and annual volatility < 15%; aggressive if max drawdown > 25%; "
         "otherwise moderate.")
RELATIVE_RISK = {"thresholds": {"prudent_max_drawdown_pct": 10.0, "prudent_max_volatility_pct": 15.0, "aggressive_max_drawdown_pct": 25.0,
                       "fast_recovery_bars": 20, "slow_recovery_bars": 100, "min_bars": 30},
        "rules": RELATIVE_RULES, "strategy": _profile(),
        "benchmark": _profile(level="aggressive", level_text="aggressive (max drawdown over 25%)", time_under_water_bars=40,
                              time_under_water_days=58.0, time_under_water_text="40 bars", recovery="medium",
                              recovery_text="medium (20 to 100 bars)", max_drawdown_pct=-26.1)}
RELATIVE_SUMMARY = {"rule": "…", "months": 4, "full_months": 2, "partial_months": ["2024-11", "2025-03"], "mean_full_pct": 4.998,
           "benchmark_mean_full_pct": 6.5, "mean_all_pct": 0.37, "benchmark_mean_all_pct": None, "positive_full_months": 1,
           "benchmark_positive_full_months": 2, "compounded_pct": 0.1, "benchmark_compounded_pct": None, "note": None}


@needs_node
def test_relative_view_rows_notes_and_old_api():
    v = run_js(f"relativeView({json.dumps(RELATIVE_REL)})")
    assert v["rows"] == [["beta", "Beta", "0.4703"], ["alpha_annual_pct", "Annual alpha %", "-3.06"],
                         ["correlation", "Correlation", "0.6854"], ["tracking_error_pct", "Tracking error %", "14.74"],
                         ["information_ratio", "Information ratio", "-0.541"]]
    assert v["notes"] == [] and v["method"] == "Returns per bar…" and v["few"] is False
    flat = run_js(f'relativeView({json.dumps({**RELATIVE_REL, "beta": None, "correlation": None, "information_ratio": None, "few_bars": True, "notes": ["Buy & Hold without changes", 3]})})')
    assert [r[2] for r in flat["rows"]] == ["—", "-3.06", "—", "14.74", "—"] and flat["notes"] == ["Buy & Hold without changes"]
    assert flat["few"] is True
    assert run_js("[relativeView(undefined), relativeView(null), relativeView([]), relativeView('x')]") == [None] * 4


@needs_node
def test_risk_view_line_sides_and_missing_profile():
    v = run_js(f"riskView({json.dumps(RELATIVE_RISK)})")
    assert v["line"] == ("Risk profile: moderate · Buy & Hold: aggressive · recovery of the worst drawdown: not recovered")
    assert v["rules"] == RELATIVE_RULES
    s, b = v["strategy"], v["benchmark"]
    assert s["tuw"] == "not recovered (below the high for 185 bars)" and b["tuw"] == "40 bars (58 days)"
    assert (s["avg"], s["factor"], s["maxDD"], s["vol"], s["drawdowns"]) == ("6.4 bars", "-0.424", "-14.65", "13.88", "17 (16 recovered)")
    assert s["levelText"] == "moderate (neither cautious nor aggressive)" and b["recoveryText"] == "medium (20 to 100 bars)"
    # Fewer than 30 bars: no class; a class the page does not know does not become a color (and is written as it is).
    few = run_js(f'riskView({json.dumps({**RELATIVE_RISK, "strategy": _profile(level=None, level_text="unclassified: fewer than 30 bars", recovery=None, recovery_text="unclassified: fewer than 30 bars"), "benchmark": _profile(level="extreme", level_text="")})})')
    assert few["line"] == "Risk profile: unclassified · Buy & Hold: unclassified · recovery of the worst drawdown: unclassified"
    assert few["strategy"]["levelText"] == "unclassified: fewer than 30 bars" and few["benchmark"]["level"] is None
    assert few["benchmark"]["levelText"] == "extreme"
    assert run_js("[riskView(undefined), riskView({}), riskView({ strategy: null }), riskView([])]") == [None] * 4


MONTHS_SUM_JS = f"monthBars({MONTHS_JS}, {json.dumps(RELATIVE_SUMMARY)})"


@needs_node
def test_month_bars_from_the_backtest_and_from_the_bot():
    v = run_js(MONTHS_SUM_JS)
    assert [(b["month"], b["s"], b["b"], b["partial"]) for b in v["bars"]] == [
        ("2024-11", 1.5, -2, True), ("2024-12", -0.004, 3, False), ("2025-01", 10, 10, False), ("2025-03", -10, None, True)]
    assert (v["mean"], v["benchMean"], v["lo"], v["hi"]) == (4.998, 6.5, -10, 10)
    old = run_js(f"monthBars({MONTHS_JS})")
    assert old["mean"] is None and old["benchMean"] is None and not any(b["partial"] for b in old["bars"])
    bot = run_js("monthBars(" + json.dumps(BOT_MONTH_EXPECTED["base"]["months"]) + ", " +
                 json.dumps(BOT_MONTH_EXPECTED["base"]["summary"]) + ")")
    assert [(b["month"], b["partial"], b["simulated"], b["gap"]) for b in bot["bars"]] == [
        ("2026-01", True, False, False), ("2026-02", False, False, False), ("2026-04", True, True, True)]
    assert bot["bars"][1]["b"] == (100 / 101 - 1) * 100 and bot["mean"] == bot["bars"][1]["s"]
    assert run_js("[monthBars(null), monthBars(undefined)]") == [None, None]
    assert run_js("monthBars([], null)") == {"bars": [], "mean": None, "benchMean": None, "lo": 0, "hi": 0}


def _bars(svg):
    return [dict(re.findall(r'(data-[\w-]+|fill|stroke)="([^"]*)"', r.group(1)), title=html.unescape(r.group(2)))
            for r in re.finditer(r'<rect class="mb-bar"([^>]*)><title>(.*?)</title></rect>', svg)]


@needs_node
def test_month_bars_svg_marks_partial_and_simulated_months_and_draws_the_means():
    svg = run_js(f'monthBarsSvg({MONTHS_SUM_JS}, {{ id: "t", series: "Strategy", bench: "Buy & Hold" }})')
    bars = _bars(svg)
    assert len(bars) == 7, "two bars per month, none for the Buy & Hold without a number"
    assert [b["data-series"] for b in bars] == ["s", "b", "s", "b", "s", "b", "s"]
    partial = [b for b in bars if b.get("data-partial") == "1"]
    assert {b["data-month"] for b in partial} == {"2024-11", "2025-03"} and all(b["fill"].startswith("url(#t-p") for b in partial)
    assert all("partial" in b["title"] for b in partial) and bars[2]["title"] == "2024-12 · Strategy 0.00%"
    assert bars[1]["title"] == "2024-11 · Buy & Hold -2.00% · partial" and bars[1]["fill"] == "url(#t-pb)"
    assert re.search(r'<text class="mb-mean-label" data-series="s"[^>]*>whole-month average \+5.00%</text>', svg)
    assert re.search(r'<text class="mb-mean-label" data-series="b"[^>]*>B&amp;H \+6.50%</text>', svg)
    assert len(re.findall(r'<line class="mb-mean"[^>]*stroke-dasharray', svg)) == 2
    aria = html.unescape(re.search(r'role="img" aria-label="([^"]*)"', svg).group(1))
    assert aria == ("4 months, 2 partial; average of whole months: Strategy +5.00%, Buy & Hold +6.50%; best 2025-01 +10.00%, worst 2025-03 -10.00%")
    assert re.search(r'<svg class="month-bars" width="600" height="200" viewBox="0 0 600 200"', svg)
    old = run_js(f'monthBarsSvg(monthBars({MONTHS_JS}), {{ id: "t" }})')
    assert "mb-mean" not in old and "average of whole months not available" in old and "data-partial" not in old
    # Simulated bot months: red border and «simulated data» in the title; two years of months: 22 px per month (the region scrolls).
    ref = BOT_MONTH_EXPECTED["base"]
    bot = run_js(f'monthBarsSvg(monthBars({json.dumps(ref["months"])}, {json.dumps(ref["summary"])}), {{ id: "b", series: "Bot" }})')
    sim = [b for b in _bars(bot) if b.get("data-simulated") == "1"]
    assert len(sim) == 2 and all(b["stroke"] == "#ef4444" and b["title"].endswith("· partial, after a pause · simulated data") for b in sim)
    long = [{"month": f"{2024 + i // 12}-{i % 12 + 1:02d}", "return_pct": 1, "benchmark_pct": -1} for i in range(40)]
    assert re.search(r'width="880" height="200"', run_js(f"monthBarsSvg(monthBars({json.dumps(long)}), {{ width: 340 }})"))
    assert re.search(r'width="1200"', run_js(f"monthBarsSvg(monthBars({json.dumps(long)}), {{ width: 1200 }})"))


def test_relative_places_are_in_the_page_once_and_the_charts_scroll_inside_their_region():
    for element_id in ("bt-risk", "more-stats-relative", "more-stats-relative-body", "more-stats-relative-note", "more-stats-risk",
                       "more-stats-risk-body", "more-stats-risk-rules", "monthly-chart", "boteq-months", "boteq-months-title",
                       "boteq-months-note", "boteq-months-body"):
        assert HTML.count(f'id="{element_id}"') == 1, element_id
    assert re.search(r'<div class="bt-note" id="bt-risk" role="note" hidden>', HTML)
    assert re.search(r'<div id="monthly-chart" class="scroll" tabindex="0" role="region" aria-label="[^"]+" hidden>', HTML)
    assert re.search(r'<div id="more-stats-risk-body" class="scroll" tabindex="0" role="region" aria-labelledby="more-stats-risk-title">', HTML)
    # The bot months chart sits in a scrolling region, named by the title «Bot months».
    assert '<div id="boteq-months-chart" class="scroll" tabindex="0" role="region" aria-labelledby="boteq-months-title">' in SCRIPT
    # Class color always with the word (never color alone): the three classes have a color and the written word.
    assert re.search(r"\.risk-cautious \{ color:#22c55e; \} \.risk-moderate \{ color:#fcd34d; \} \.risk-aggressive \{ color:#f87171; \}", HTML)


def test_page_backtest_shows_relative_metrics_risk_profile_and_month_bars(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT({{}}, {{ monthly_returns: {MONTHS_JS}, monthly_summary: {json.dumps(RELATIVE_SUMMARY)},
                                     relative_metrics: {json.dumps(RELATIVE_REL)}, risk_profile: {json.dumps(RELATIVE_RISK)} }}));
      const get = (id) => ({{ html: p.el(id).innerHTML, text: p.el(id).textContent, hidden: !!p.el(id).hidden }});
      const out = Object.fromEntries(["more-stats-relative", "more-stats-relative-body", "more-stats-relative-note", "more-stats-risk",
        "more-stats-risk-body", "more-stats-risk-rules", "bt-risk", "monthly-chart", "monthly-note", "monthly", "bt-params"].map(id => [id, get(id)]));
      p.run("backtest()"); await p.settle();
      await p.backtested(BT({{}}, {{ monthly_returns: {MONTHS_JS} }}));
      const old = Object.fromEntries(["more-stats-relative", "more-stats-risk", "bt-risk", "monthly-chart", "monthly-note", "bt-params"].map(id => [id, get(id)]));
      return {{ out, old }};
    """)
    o, old = u["out"], u["old"]
    assert not o["more-stats-relative"]["hidden"] and not o["more-stats-risk"]["hidden"] and not o["bt-risk"]["hidden"]
    tiles = {f: re.sub(r"\s+", " ", text_of(t)).strip() for f, t in re.findall(r'<div class="stat" data-field="([\w]+)">(.*?)</div>', o["more-stats-relative-body"]["html"])}
    assert tiles == {"beta": "Beta 0.4703", "alpha_annual_pct": "Annual alpha % -3.06", "correlation": "Correlation 0.6854",
                     "tracking_error_pct": "Tracking error % 14.74", "information_ratio": "Information ratio -0.541"}
    assert o["more-stats-relative-note"]["text"] == "Method: Returns per bar…"
    rows = {f: [text_of(c).strip() for c in re.findall(r"<t[hd][^>]*>.*?</t[hd]>", r)]
            for f, r in re.findall(r'<tr data-field="(\w+)">(.*?)</tr>', o["more-stats-risk-body"]["html"])}
    assert rows["level"] == ["Class", "moderate (neither cautious nor aggressive)", "aggressive (max drawdown over 25%)"]
    assert rows["time_under_water"] == ["Time below the peak (worst drawdown)", "not recovered (below the high for 185 bars)",
                                        "40 bars (58 days)"]
    assert rows["recovery_factor"][1:] == ["-0.424", "-0.424"] and rows["max_drawdown_pct"][1:] == ["-14.65", "-26.10"]
    assert '<span class="risk-word risk-aggressive">aggressive (max drawdown over 25%)</span>' in o["more-stats-risk-body"]["html"]
    assert o["more-stats-risk-rules"]["text"] == RELATIVE_RULES
    assert flat(o["bt-risk"]["html"]) == "Risk profile: moderate · Buy & Hold: aggressive · recovery from the worst drawdown: not recovered"
    assert '<span class="risk-word risk-moderate">moderate</span>' in o["bt-risk"]["html"]
    assert not o["monthly-chart"]["hidden"] and len(_bars(o["monthly-chart"]["html"])) == 7
    assert "mb-mean-label" in o["monthly-chart"]["html"] and "dashed bars = partial months" in o["monthly-note"]["text"]
    assert not o["monthly"]["hidden"] and "<table" in o["monthly"]["html"], "the table stays: text alternative to the chart"
    # Older API (without the relative keys): no new block, bars without averages, no error.
    assert old["more-stats-relative"]["hidden"] and old["more-stats-risk"]["hidden"] and old["bt-risk"]["hidden"]
    assert not old["monthly-chart"]["hidden"] and "mb-mean" not in old["monthly-chart"]["html"]
    assert "average not available with this API" in old["monthly-note"]["text"] and "Error" not in old["bt-params"]["text"]


def test_page_relative_server_texts_are_never_inserted_as_markup(page):
    bad = "<img src=x onerror=alert(1)>"
    rel = {**RELATIVE_REL, "beta": None, "notes": [bad], "method": bad}
    risk = {**RELATIVE_RISK, "rules": bad, "strategy": _profile(level=bad, level_text=bad, recovery=bad, recovery_text=bad, time_under_water_text=bad)}
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT({{}}, {{ relative_metrics: {json.dumps(rel)}, risk_profile: {json.dumps(risk)},
        monthly_returns: [{{ month: "2025-01", return_pct: 1, benchmark_pct: 2 }}], monthly_summary: {{ note: {json.dumps(bad)} }} }}));
      // The markup written with innerHTML (notes and thresholds go with textContent: there the text stays text).
      return {{ markup: ["more-stats-relative-body", "more-stats-risk-body", "bt-risk", "monthly-chart"].map(id => p.el(id).innerHTML).join("\\n"),
               text: ["more-stats-relative-note", "more-stats-risk-rules", "monthly-note"].map(id => [p.el(id).innerHTML, p.el(id).textContent]) }};
    """)
    assert "<img" not in u["markup"] and "&lt;img" in u["markup"], u["markup"]
    assert all(h == "" and bad in t for h, t in u["text"]), u["text"]


BOT_MONTHS_BODY = {"symbol": "SPY", "initial_capital": 10000.0, "source": "state_db", "reserve": False, "rule": BOT_MONTHS_RULE_TEXT,
           **BOT_MONTH_EXPECTED["base"], "notes": []}


def test_page_bot_months_after_the_equity_with_chart_table_and_notes(page):
    u = page(f"""
      const p = await loaded();
      p.el("boteq-box").open = true; p.el("boteq-box").listeners.toggle.forEach(f => f({{}})); await p.settle();
      const before = p.sentTo("/api/bot/equity/monthly");
      await p.respond("/api/bot/equity?", 200, {{ symbol: "SPY", initial_capital: 10000, source: "state_db", rows: [
        {{ timestamp: "2026-12-01T10:00:00", price: 100, equity: 10000, data_source: "yahoo" }}] }});
      const q = p.calls.filter(c => c.url.includes("/api/bot/equity/monthly")).map(c => c.url);
      await p.respond("/api/bot/equity/monthly", 200, {json.dumps(BOT_MONTHS_BODY)});
      const ok = {{ hidden: p.el("boteq-months").hidden, note: p.el("boteq-months-note").textContent, html: p.el("boteq-months-body").innerHTML }};
      // Refresh with the box open: trend and then months; a 500 leaves the earlier months and gives «Retry».
      await p.tick(); await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      await p.respond("/api/bot/equity?", 200, {{ symbol: "SPY", initial_capital: 10000, source: "state_db", rows: [] }});
      await p.respond("/api/bot/equity/monthly", 500, {{}});
      const err = {{ note: p.el("boteq-months-note").textContent, kept: p.el("boteq-months-body").innerHTML === ok.html,
        button: (p.el("boteq-months-note").querySelector("button") || {{}}).textContent }};
      p.el("boteq-months-note").querySelector("button").click(); await p.settle();
      const retried = p.open("/api/bot/equity/monthly").length;
      return {{ before, q, ok, err, retried }};
    """)
    assert u["before"] == 0, "the months are requested after the trend, not together"
    assert len(u["q"]) == 1 and u["q"][0].endswith("/api/bot/equity/monthly"), u["q"]
    ok = u["ok"]
    assert not ok["hidden"] and ok["note"].startswith(BOT_MONTHS_RULE_TEXT) and "Source: from the server archive" in ok["note"]
    assert "reserve" not in ok["note"]
    assert '<span class="badge danger">simulated data</span>' in ok["html"] and "1 month with cycles on simulated data" in text_of(ok["html"])
    rows = {m: [text_of(c).strip() for c in re.findall(r"<t[hd][^>]*>.*?</t[hd]>", r)]
            for m, r in re.findall(r'<tr data-month="([\d-]+)">(.*?)</tr>', ok["html"])}
    assert rows == {"2026-01": ["2026-01", "+1.00", "+1.00", "2", "partial"], "2026-02": ["2026-02", "+2.00", "-0.99", "2", "whole"],
                    "2026-04": ["2026-04", "+0.99", "+2.00", "2", "partial: after a pause · simulated data (1 cycle)"]}
    t = flat(ok["html"])
    assert "Whole months on real data 1 of 3" in t and "Whole-month average bot +2.00% · B&H -0.99%" in t
    assert "Compounded" in t and "bot +4.04% · B&H +2.00%" in t
    assert len(_bars(ok["html"])) == 6 and 'aria-labelledby="boteq-months-title"' in ok["html"]
    e = u["err"]
    assert e["kept"] and e["button"] == "Retry" and e["note"].startswith("Months not available (error 500). Months shown: the previous ones.")
    assert u["retried"] == 1


def test_page_bot_months_404_reserve_and_empty(page):
    u = page(f"""
      const open = async (p, prefix = "") => {{ p.el("boteq-box").open = true; p.el("boteq-box").listeners.toggle.forEach(f => f({{}})); await p.settle();
        await p.respond(prefix + "/api/bot/equity?", 200, {{ symbol: "SPY", initial_capital: 10000, source: "memory", rows: [] }}); }};
      const a = await loaded(); await open(a);
      await a.respond("/api/bot/equity/monthly", 404, {{ detail: "Not Found" }});
      const notFound = {{ note: a.el("boteq-months-note").textContent, body: a.el("boteq-months-body").textContent }};
      const b = await loaded(); await open(b);
      await b.respond("/api/bot/equity/monthly", 200, {json.dumps({**BOT_MONTHS_BODY, "reserve": True, "source": "memory", "notes": ["From the server memory: only the latest cycles (at most 2000), reset on restart"]})});
      const reserve = b.el("boteq-months-note").textContent;
      const c = await loaded(); await open(c);
      await c.respond("/api/bot/equity/monthly", 200, {json.dumps({**BOT_MONTHS_BODY, **BOT_MONTH_EXPECTED["empty"]})});
      const c2 = await loaded(); await open(c2);
      await c2.respond("/api/bot/equity/monthly", 200, {{ months: "x" }});
      return {{ notFound, reserve, empty: c.el("boteq-months-body").textContent, bad: c2.el("boteq-months-note").textContent }};
    """)
    assert u["notFound"]["note"].startswith("Months not available: the server does not have /api/bot/equity/monthly yet.")
    assert u["notFound"]["body"] == ""
    assert "Backup account (Render), separate from the VM's: the months are that account's." in u["reserve"]
    assert "Source: from the server memory: only the latest cycles." in u["reserve"] and "at most 2000" in u["reserve"]
    assert u["empty"] == "No cycle recorded: months appear after the bot's first cycle."
    assert u["bad"].startswith("Months not available: invalid response.")


def test_page_bot_months_say_how_many_months_the_means_use(page):
    # full_months also counts whole months without a return: the page must not suggest that the mean is over those.
    bodies = {name: {**BOT_MONTHS_BODY, **BOT_MONTH_EXPECTED[name]} for name in ("base", "extreme", "extreme_sums")}
    bodies["edge"] = {**BOT_MONTHS_BODY, **bot_monthly(BOT_MONTH_EDGE_ROWS)}
    u = page(f"""
      const out = {{}};
      for (const [name, body] of Object.entries({json.dumps(bodies)})) {{
        const p = await loaded();
        p.el("boteq-box").open = true; p.el("boteq-box").listeners.toggle.forEach(f => f({{}})); await p.settle();
        await p.respond("/api/bot/equity?", 200, {{ symbol: "SPY", initial_capital: 10000, source: "state_db", rows: [] }});
        await p.respond("/api/bot/equity/monthly", 200, body);
        out[name] = p.el("boteq-months-body").innerHTML;
      }}
      return out;
    """)
    t = {k: flat(v) for k, v in u.items()}
    assert "Whole-month average bot +2.00% · B&H -0.99% Compound" in t["base"] and "average over" not in t["base"]
    # extreme: 3 whole months, February without a bot return and April without the B&H one; compounds null.
    assert "Whole months on real data 3 of 5" in t["extreme"]
    assert "(average over 2 months: the other whole months have no return)" in t["extreme"]
    assert "Compounded bot — · B&H —" in t["extreme"] and "—%" not in t["extreme"]
    # extreme_sums: all the whole months have a return, but the B&H sum exceeds 1.8e308: mean null, no count.
    assert "average over" not in t["extreme_sums"] and "B&H — " in t["extreme_sums"] and "Infinity" not in t["extreme_sums"]
    assert "(average over 1 month for the bot and 2 months for the B&H: the other whole months have no return)" in t["edge"]
    assert "Skipped rows 14" in t["edge"]


def test_page_static_bot_months_use_every_row_of_the_csv(page):
    # 1 500 hourly rows from January 1st: with the last 1000 (like the trend) January would disappear.
    lines = ["timestamp,price,cash,equity,position,action,data_source,orders_blocked"]
    for i in range(1500):
        day, hour = divmod(i, 24)
        month, dom = (1, day + 1) if day < 31 else (2, day - 30) if day < 59 else (3, day - 58)
        lines.append(f"2026-{month:02d}-{dom:02d}T{hour:02d}:00:00+00:00,{100 + i / 100},0,{10000 + i},1,HOLD,yahoo,false")
    csv = "\\n".join(lines)
    u = page(f"""
      const s = makePage({{ staticSite: true }}); await s.settle();
      const got = s.run('staticGet("/api/bot/equity/monthly", new URLSearchParams())');
      await s.settle();
      const call = s.calls.find(c => c.url.includes("state/equity.csv"));
      call.done = true; call.resolve({{ ok: true, status: 200, text: async () => "{csv}" }});
      const missing = s.run('staticGet("/api/bot/equity/monthly", new URLSearchParams())');
      await s.settle();
      const call2 = s.calls.filter(c => c.url.includes("state/equity.csv"))[1];
      call2.done = true; call2.resolve({{ ok: false, status: 404, text: async () => "" }});
      return {{ got: await got, missing: await missing }};
    """)
    b = u["got"]["body"]
    assert u["got"]["status"] == 200 and b["source"] == "equity.csv" and b["reserve"] is False and b["rule"] == BOT_MONTHS_RULE_TEXT
    assert [m["month"] for m in b["months"]] == ["2026-01", "2026-02", "2026-03"] and b["cycles"] == 1500
    assert b["first"] == "2026-01-01T00:00:00+00:00" and b["notes"] == [] and b["initial_capital"] is None
    m = u["missing"]
    assert m["status"] == 200 and m["body"]["months"] == [] and m["body"]["summary"]["months"] == 0


# ------------------------------------------------ Bot months: fixes after the review
BOT_OPEN_JS = """
      p.el("boteq-box").open = true; p.el("boteq-box").listeners.toggle.forEach(f => f({})); await p.settle();
      const round = async (status, body) => {
        await p.respond("/api/bot/equity?", 200, { symbol: "SPY", initial_capital: 10000, source: "state_db", rows: [] });
        await p.respond("/api/bot/equity/monthly", status, body);
      };
      const tick = async () => { await p.tick(); await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS()); };
"""


def test_page_bot_months_same_answer_does_not_redraw_the_scrolling_regions(page):
    # With the box open refresh() requests the months every 10 s: with the same response the body is not rewritten (the
    # regions #boteq-months-chart and #boteq-months-table stay the same nodes: sideways scroll and focus are not
    # lost). A different response, or the months again after «No cycle recorded», are drawn.
    other = {**BOT_MONTHS_BODY, "months": BOT_MONTHS_BODY["months"][:2]}
    u = page(f"""
      const p = await loaded();
      {BOT_OPEN_JS}
      await round(200, {json.dumps(BOT_MONTHS_BODY)});
      const box = p.el("boteq-months-body"), html = box.innerHTML, first = box.writes;
      await tick(); await round(200, {json.dumps(BOT_MONTHS_BODY)});
      await tick(); await round(200, {json.dumps(BOT_MONTHS_BODY)});
      const same = {{ writes: box.writes, html: box.innerHTML === html }};
      await tick(); await round(200, {json.dumps(other)});
      const changed = {{ writes: box.writes, html: box.innerHTML !== html }};
      await tick(); await round(200, {json.dumps({**BOT_MONTHS_BODY, **BOT_MONTH_EXPECTED["empty"]})});
      const empty = box.textContent;
      await tick(); await round(200, {json.dumps(BOT_MONTHS_BODY)});
      const back = {{ writes: box.writes, html: box.innerHTML === html }};
      // Months → «No cycle recorded» → the same months: the last drawing is the months themselves, yet the body (now text) must be rewritten.
      await tick(); await round(200, {json.dumps({**BOT_MONTHS_BODY, **BOT_MONTH_EXPECTED["empty"]})});
      const empty2 = box.textContent;
      await tick(); await round(200, {json.dumps(BOT_MONTHS_BODY)});
      return {{ first, same, changed, empty, back, empty2, again: {{ writes: box.writes, html: box.innerHTML === html,
                table: box.innerHTML.includes('id="boteq-months-table"') && box.textContent.includes("2026-") }} }};
    """)
    assert u["first"] == 1 and u["same"] == {"writes": 1, "html": True}, u
    assert u["changed"] == {"writes": 2, "html": True}, u
    assert u["empty"] == "No cycle recorded: months appear after the bot's first cycle."
    assert u["back"] == {"writes": 3, "html": True}, "after the «No cycle recorded» text the same months as before are redrawn"
    assert u["empty2"] == u["empty"], u["empty2"]
    assert u["again"] == {"writes": 4, "html": True, "table": True}, "months → «No cycle recorded» → months: the body goes back to the table"
    assert '<div id="boteq-months-body" tabindex="-1"></div>' in HTML


def test_page_bot_months_new_cycles_keep_side_scroll_and_focus(page):
    # On the VM the current month changes on every cycle (cycles, returns): the body is rewritten and the scrolling regions
    # are new nodes. Sideways scroll and focus on #boteq-months-table must stay, not return to zero / go to the body.
    more = {**BOT_MONTHS_BODY, "months": [*BOT_MONTHS_BODY["months"][:-1], {**BOT_MONTHS_BODY["months"][-1], "cycles": BOT_MONTHS_BODY["months"][-1]["cycles"] + 1}]}
    u = page(f"""
      const p = await loaded();
      {BOT_OPEN_JS}
      await round(200, {json.dumps(BOT_MONTHS_BODY)});
      const box = p.el("boteq-months-body"), region = (id) => box.querySelectorAll(".scroll[id]").find(e => e.id === id);
      const table0 = region("boteq-months-table"), chart0 = region("boteq-months-chart");
      table0.scrollLeft = 140; chart0.scrollLeft = 75; table0.focus();
      const writes0 = box.writes;
      await tick(); await round(200, {json.dumps(more)});
      const doc = p.ctx.document, table1 = region("boteq-months-table"), chart1 = region("boteq-months-chart");
      return {{ redrawn: box.writes - writes0, fresh: table1 !== table0 && chart1 !== chart0,
                table: table1.scrollLeft, chart: chart1.scrollLeft, focus: doc.activeElement === table1,
                focusId: doc.activeElement && doc.activeElement.id }};
    """)
    assert u["redrawn"] == 1 and u["fresh"], "the new cycles of the last month rewrite the body (new nodes)"
    assert u["table"] == 140 and u["chart"] == 75, u
    assert u["focus"] and u["focusId"] == "boteq-months-table", u


def test_page_bot_months_retry_says_retrying_and_keeps_the_focus(page):
    u = page(f"""
      const p = await loaded();
      {BOT_OPEN_JS}
      await round(500, {{}});
      const note = p.el("boteq-months-note"), first = note.querySelector("button");
      first.focus(); first.click(); await p.settle();
      const during = {{ text: first.textContent, aria: first.getAttribute("aria-disabled"), open: p.open("/api/bot/equity/monthly").length }};
      first.click(); await p.settle();   // a second click during the wait does not start another request
      const twice = p.open("/api/bot/equity/monthly").length;
      await p.respond("/api/bot/equity/monthly", 503, {{}});
      const second = note.querySelector("button"), active = p.run("document.activeElement");
      const failed = {{ fresh: second !== first, focused: active === second, text: second.textContent, aria: second.getAttribute("aria-disabled") }};
      second.click(); await p.settle();
      await p.respond("/api/bot/equity/monthly", 200, {json.dumps(BOT_MONTHS_BODY)});
      const ok = {{ focus: p.run("document.activeElement && document.activeElement.id"), button: !!note.querySelector("button") }};
      // While waiting the user moves to a backtest field: focus stays there, whether it goes badly or well.
      await tick(); await round(500, {{}});
      note.querySelector("button").focus(); note.querySelector("button").click(); await p.settle();
      p.el("bt-symbol").focus();
      await p.respond("/api/bot/equity/monthly", 500, {{}});
      const away1 = p.run("document.activeElement.id");
      note.querySelector("button").click(); await p.settle();
      await p.respond("/api/bot/equity/monthly", 200, {json.dumps(BOT_MONTHS_BODY)});
      return {{ during, twice, failed, ok, away1, away2: p.run("document.activeElement.id") }};
    """)
    assert u["during"] == {"text": "Retrying…", "aria": "true", "open": 1} and u["twice"] == 1, u
    assert u["failed"] == {"fresh": True, "focused": True, "text": "Retry", "aria": None}, u["failed"]
    assert u["ok"] == {"focus": "boteq-months-body", "button": False}, "succeeded: focus goes to the content, not to the body"
    assert u["away1"] == "bt-symbol" and u["away2"] == "bt-symbol", u


def test_page_bot_months_same_error_keeps_the_retry_button_and_its_focus(page):
    # With the box open refresh() requests the months every 10 s. If the error stays the same, the note is not rewritten
    # (like setState() with noteKey): the «Retry» button that has focus stays the same node, focus does not fall to the
    # body. A different error updates the note (new button).
    u = page(f"""
      const p = await loaded();
      {BOT_OPEN_JS}
      await round(500, {{}});
      const note = p.el("boteq-months-note"), first = note.querySelector("button");
      first.focus(); first.click(); await p.settle();
      await p.respond("/api/bot/equity/monthly", 500, {{}});        // «Retry» with the same error
      const retried = note.querySelector("button");
      const afterRetry = {{ same: retried === first, focused: p.run("document.activeElement") === retried,
                           text: retried.textContent, aria: retried.getAttribute("aria-disabled") }};
      await tick(); await round(500, {{}});                           // automatic round, same error
      const kept = note.querySelector("button");
      const round2 = {{ same: kept === retried, focused: p.run("document.activeElement") === kept, text: kept.textContent,
                        label: kept.getAttribute("aria-label"), note: note.textContent }};
      await tick(); await round(503, {{}});                           // different error: the note is updated
      const changed = note.querySelector("button");
      return {{ afterRetry, round2, other: {{ fresh: changed !== kept, note: note.textContent, text: changed.textContent,
                                            label: changed.getAttribute("aria-label") }} }};
    """)
    assert u["afterRetry"] == {"same": True, "focused": True, "text": "Retry", "aria": None}, u["afterRetry"]
    r = u["round2"]
    assert r["same"] and r["focused"], "same error on the next round: same button, focus still there"
    assert r["text"] == "Retry" and r["label"] == "Retry: bot months", r
    assert r["note"].startswith("Months not available (error 500).") and r["note"].count("Months not available") == 1, r
    o = u["other"]
    assert o["fresh"] and o["note"].startswith("Months not available (error 503).") and "error 500" not in o["note"], o
    assert o["text"] == "Retry" and o["label"] == "Retry: bot months", o


def test_page_risk_class_of_buy_and_hold_without_profile_is_a_dash(page):
    u = page(f"""
      const out = [];
      for (const bench of [null, "x", [1]]) {{
        const p = await loaded();
        await p.backtested(BT({{}}, {{ risk_profile: {{ ...{json.dumps(RELATIVE_RISK)}, benchmark: bench }} }}));
        out.push({{ body: p.el("more-stats-risk-body").innerHTML, line: p.el("bt-risk").innerHTML }});
      }}
      return out;
    """)
    for o in u:
        rows = {f: [text_of(c).strip() for c in re.findall(r"<t[hd][^>]*>.*?</t[hd]>", r)]
                for f, r in re.findall(r'<tr data-field="(\w+)">(.*?)</tr>', o["body"])}
        assert rows["level"] == ["Class", "moderate (neither cautious nor aggressive)", "—"], rows["level"]
        assert "null" not in o["body"] and "Buy &amp; Hold:" not in o["line"], o


def test_page_relative_note_few_bars_once_and_notes_end_with_a_period(page):
    # Reproduction: SPY 1d, period=1mo, short_window=2, long_window=3 (mock data): 18 bars, few_bars and the server's note.
    from fastapi.testclient import TestClient

    import main
    from web.report import REL_FLAT_STRATEGY_TEXT, RELATIVE_METHOD

    with TestClient(main.app) as client:
        rel = client.get("/api/backtest", params={"symbol": "SPY", "interval": "1d", "period": "1mo", "short_window": 2,
                                                  "long_window": 3}).json()["relative_metrics"]
    assert rel["few_bars"] is True and rel["notes"] == ["Fewer than 30 bars: unreliable estimates"], rel
    two = {**rel, "notes": rel["notes"] + [REL_FLAT_STRATEGY_TEXT]}
    old = {**rel, "notes": []}   # API without the note: the page itself says «Few bars»
    u = page(f"""
      const out = [];
      for (const rel of {json.dumps([rel, two, old])}) {{
        const p = await loaded();
        await p.backtested(BT({{}}, {{ relative_metrics: rel }}));
        out.push(p.el("more-stats-relative-note").textContent);
      }}
      return out;
    """)
    assert u[0] == "Fewer than 30 bars: unreliable estimates. Method: " + RELATIVE_METHOD, u[0]
    assert u[1] == ("Fewer than 30 bars: unreliable estimates. " + REL_FLAT_STRATEGY_TEXT + ". Method: " + RELATIVE_METHOD), u[1]
    assert u[2] == "Few bars: unreliable estimates. Method: " + RELATIVE_METHOD, u[2]
    assert all(t.count("unreliable estimates") == 1 for t in u), u


@needs_node
def test_month_bars_aria_label_singular_and_plural_partial():
    one = [{"month": "2025-01", "return_pct": 1, "benchmark_pct": 2}, {"month": "2025-02", "return_pct": -1, "benchmark_pct": 1}]
    a1 = run_js(f'monthBarsSvg(monthBars({json.dumps(one)}, {{ partial_months: ["2025-01"] }}), {{ id: "t" }})')
    a2 = run_js(f'monthBarsSvg(monthBars({json.dumps(one)}, {{ partial_months: ["2025-01", "2025-02"] }}), {{ id: "t" }})')
    assert 'aria-label="2 months, 1 partial;' in a1, a1[:300]
    assert 'aria-label="2 months, 2 partial;' in a2, a2[:300]


@needs_node
def test_smoke_static_bot_month_cycles_use_the_page_number_format():
    # The page writes the cycles with num() (thousands separator): the smoke compares them in the same format.
    # The simulated cycles (mock_cycles) too, in the notes, and in both smokes (with and without a server).
    for name in ("smoke_static.sh", "smoke_dashboard.sh"):
        s = (ROOT / "tools" / name).read_text(encoding="utf-8")
        assert 'str(m["cycles"])' not in s and 'it(m["cycles"], 0)' in s, name
        assert '%d %s)" % (m["mock_cycles"]' not in s and 'it(m["mock_cycles"], 0)' in s, name
        src = re.search(r"^def it\(v, d=2, sign=False\):\n(?:    .*\n)+", s, re.M).group(0)
        scope = {}
        exec(src, scope)
        for v in (0, 1, 7, 999, 1000, 1234, 1234567):
            assert scope["it"](v, 0) == run_js(f"num({v})"), (name, v)
        assert scope["it"](None, 0) == run_js("num(null)") == "—", name


# ------------------------------------------- Minimum closed trades and «small sample» in the studies
_EXCLUDED_HOLDOUT = {**HOLDOUT, "min_round_trips": 30, "chosen_index": 1, "chosen": {"short_window": 20, "long_window": 100},
                     "candidates": [{"parameters": {"short_window": 5, "long_window": 50}, "score": 0.4, "usable": True, "excluded": True,
                                     "excluded_reason": "excluded: 2 closed trades", "sample_warning": True,
                                     "training": {**_TRAIN, "round_trips": 2}},
                                    {"parameters": {"short_window": 20, "long_window": 100}, "score": 0.2, "usable": True,
                                     "excluded": False, "sample_warning": False, "training": {**_TRAIN, "round_trips": 41}}]}


def test_holdout_panel_has_the_min_trades_field():
    box = re.search(r'<details id="study-holdout"[^>]*>(.*?)</details>', HTML, re.S).group(1)
    m = re.search(r'<label>Minimum closed trades[^<]*<input id="ho-min-trades" type="text" inputmode="numeric" autocomplete="off"[^>]*>', box)
    assert m, "«Minimum closed trades» field missing"
    assert box.index('id="ho-min-trades"') < box.index('id="study-holdout-body"')


@needs_node
def test_check_holdout_sends_min_round_trips_only_when_positive():
    u = run_js("""[checkHoldout("grid", "", ""), checkHoldout("grid", "", "0"), checkHoldout("grid", "", " 30 "),
                   checkHoldout("grid", "", "500"), checkHoldout("grid", "", "501"), checkHoldout("grid", "", "-1"),
                   checkHoldout("grid", "", "x"), checkHoldout("grid", "", "2,5"), checkHoldout("genetic", "7", "12")]""")
    assert u[0] == {"value": {}} and u[1] == {"value": {}}, "empty and 0: the usual request"
    assert u[2] == {"value": {"min_round_trips": "30"}} and u[3] == {"value": {"min_round_trips": "500"}}
    for bad in u[4:8]:
        assert bad == {"error": "Minimum closed trades: enter a whole number between 0 and 500.", "field": "ho-min-trades"}, bad
    assert u[8] == {"value": {"method": "genetic", "seed": "7", "min_round_trips": "12"}}


@needs_node
def test_holdout_html_marks_small_samples_and_excluded_rows():
    esc = re.search(r"^const esc = .*$", SCRIPT, re.M).group(0).replace("const esc", "globalThis.esc")
    h = run_js("(() => { %s; return [holdoutHtml(%s), holdoutHtml(%s)]; })()" % (esc, json.dumps(_EXCLUDED_HOLDOUT), json.dumps(HOLDOUT)))
    first, plain = h
    rows = re.findall(r"<tr[^>]*>.*?</tr>", re.search(r"<tbody>.*?</tbody>", first).group(0))
    assert "excluded" in rows[0] and "excluded: 2 closed trades" in rows[0] and "small sample" in rows[0]
    assert "excluded" not in rows[1] and "excluded:" not in rows[1] and "small sample" not in rows[1] and "chosen" in rows[1]
    assert "Minimum closed trades in the training: 30" in text_of(first)
    assert "excluded" not in plain and "Minimum closed trades" not in plain, "option off: the usual page"


@needs_node
def test_holdout_html_warns_when_the_chosen_row_is_a_small_sample():
    esc = re.search(r"^const esc = .*$", SCRIPT, re.M).group(0).replace("const esc", "globalThis.esc")
    small = {**HOLDOUT, "candidates": [{**HOLDOUT["candidates"][0], "sample_warning": True}, HOLDOUT["candidates"][1]]}
    h = run_js("(() => { %s; return holdoutHtml(%s); })()" % (esc, json.dumps(small)))
    assert '<span class="badge warn">small sample</span><span>The chosen combination has fewer than 30 closed trades on the training set' in h


def test_grid_html_marks_small_samples_on_the_cells(page):
    cells = [dict(c) for c in GRID["cells"]]
    cells[1].update(round_trips=3, sample_warning=True)
    cells[0].update(round_trips=40, sample_warning=False)
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      p.el("study-grid").open = true; p.el("study-grid").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/backtest/grid", 200, {json.dumps({**GRID, "cells": cells})});
      return p.el("study-grid-body").innerHTML;
    """)
    assert u.count("small sample") == 1
    assert "6 orders, 3 closed trades" in u and "12 orders, 40 closed trades" in u
    assert 'class="badge warn">small sample</span>' in u


def test_page_min_trades_is_sent_checked_and_cleared(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-holdout"); await p.settle();
      const first = p.query("/api/backtest/holdout");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      p.el("ho-min-trades").value = " 30 "; p.change("ho-min-trades", " 30 "); await p.settle();
      const thirty = p.query("/api/backtest/holdout");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(_EXCLUDED_HOLDOUT)});
      const html = p.el("study-holdout-body").innerHTML;
      const before = p.sentTo("/api/backtest/holdout");
      p.el("ho-min-trades").value = "501"; p.change("ho-min-trades", "501"); await p.settle();
      const bad = {{ sent: p.sentTo("/api/backtest/holdout") - before, invalid: p.el("ho-min-trades").getAttribute("aria-invalid"),
                    text: p.el("study-holdout-body").textContent }};
      p.el("ho-min-trades").value = ""; p.change("ho-min-trades", ""); await p.settle();
      const cleared = p.query("/api/backtest/holdout");
      return {{ first, thirty, html, bad, cleared, valid: p.el("ho-min-trades").getAttribute("aria-invalid") }};
    """)
    assert u["first"] == FIRST_QUERY and u["cleared"] == FIRST_QUERY
    assert u["thirty"] == {**FIRST_QUERY, "min_round_trips": "30"}
    assert "excluded: 2 closed trades" in u["html"]
    assert u["bad"] == {"sent": 0, "invalid": "true", "text": "Error: Minimum closed trades: enter a whole number between 0 and 500."}
    assert u["valid"] is None


# ------------------------------------------- «Strategies to compare» in «Training and test»
_TWO = {**HOLDOUT, "chosen": {"strategy": "rsi_macd_fuzzy"}, "chosen_strategy": "rsi_macd_fuzzy", "chosen_index": 1,
        "strategy_counts": {"moving_average_crossover": 0, "rsi_macd_fuzzy": 1}, "candidates_count": 2,
        "selection_note": "More candidates make the training score more optimistic: only the test counts",
        "candidates": [{"parameters": {"strategy": "moving_average_crossover", "short_window": 5, "long_window": 50}, "score": 0.0001,
                        "usable": False, "training": _TRAIN, "sample_warning": True},
                       {"parameters": {"strategy": "rsi_macd_fuzzy"}, "score": 0.0001, "usable": False, "training": _TRAIN,
                        "sample_warning": True}]}


def test_holdout_panel_has_the_strategies_to_compare():
    box = re.search(r'<details id="study-holdout"[^>]*>(.*?)</details>', HTML, re.S).group(1)
    assert re.search(r'<label>Strategies to compare[^<]*<select id="ho-strategies" multiple', box), "multiple choice missing"
    assert box.index('id="ho-strategies"') < box.index('id="study-holdout-body"')


@needs_node
def test_check_holdout_sends_strategies_only_with_the_grid():
    u = run_js("""[checkHoldout("grid", "", "", ["moving_average_crossover", "rsi_macd_fuzzy"]), checkHoldout("grid", "", "", []),
                   checkHoldout("grid", "", "", ["a", "b", "c", "d", "e"]), checkHoldout("genetic", "7", "", ["rsi_macd_fuzzy"]),
                   checkHoldout("grid", "", "20", ["rsi_macd_fuzzy"])]""")
    assert u[0] == {"value": {"strategies": "moving_average_crossover,rsi_macd_fuzzy"}}
    assert u[1] == {"value": {}}, "no choice: the usual request (moving averages only)"
    assert u[2] == {"error": "Strategies to compare: at most 4.", "field": "ho-strategies"}
    assert u[3] == {"value": {"method": "genetic", "seed": "7"}}, "with the genetic search the strategies are not sent"
    assert u[4] == {"value": {"min_round_trips": "20", "strategies": "rsi_macd_fuzzy"}}


@needs_node
def test_holdout_html_shows_the_chosen_strategy_the_fold_table_and_the_note():
    esc = re.search(r"^const esc = .*$", SCRIPT, re.M).group(0).replace("const esc", "globalThis.esc")
    h = run_js("(() => { %s; return [holdoutHtml(%s), holdoutHtml(%s)]; })()" % (esc, json.dumps(_TWO), json.dumps(HOLDOUT)))
    t = text_of(h[0])
    assert "Chosen strategy: RSI + MACD + stochastic (fuzzy rules)." in t
    assert ("Choices per strategy: Moving-average crossover (SMA) 0, RSI + MACD + stochastic (fuzzy rules) 1" in t)
    assert "More candidates make the training score more optimistic: only the test counts." in t
    assert "Per split" in t and "single split" in t, "table per fold: the holdout is a single split"
    assert "SMA 5/50" in t and "RSI + MACD" in text_of(re.search(r"<tbody>.*?</tbody>", h[0], re.S).group(0))
    assert "Chosen strategy" not in text_of(h[1]) and "Per split" not in text_of(h[1]), "without strategies: the usual page"


def test_page_strategies_are_listed_from_the_catalog_sent_and_off_with_the_genetic_search(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const names = p.el("ho-strategies").options.map(o => o.value);
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-holdout"); await p.settle();
      const first = p.query("/api/backtest/holdout");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      p.el("ho-strategies").options.forEach(o => {{ o.selected = true; }});
      (p.el("ho-strategies").listeners.change || []).forEach(f => f({{}})); await p.settle();
      const both = p.query("/api/backtest/holdout");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(_TWO)});
      const html = p.el("study-holdout-body").innerHTML;
      p.change("ho-method", "genetic"); await p.settle();
      const genetic = p.query("/api/backtest/holdout"), off = p.el("ho-strategies").disabled;
      p.change("ho-method", "grid"); await p.settle();
      return {{ names, first, both, html, genetic, off, on: p.el("ho-strategies").disabled }};
    """)
    assert u["names"] == ["moving_average_crossover", "rsi_macd_fuzzy", "volatility_breakout"]
    assert u["first"] == FIRST_QUERY
    assert u["both"] == {**FIRST_QUERY, "strategies": "moving_average_crossover,rsi_macd_fuzzy,volatility_breakout"}
    assert "Chosen strategy: " in text_of(u["html"])
    assert u["genetic"] == {**FIRST_QUERY, "method": "genetic", "seed": "12345"} and u["off"] is True and u["on"] is False


# ------------------------------------------- «Choice of the best» (score or Empirical Bayes)
_EB_ROW = lambda raw, se, shr, n: {"raw_pct": raw, "std_error_pct": se, "shrunk_pct": shr,
                                   "reduction_pct": None if shr is None else raw - shr, "n": n}
_EB = {**HOLDOUT, "select": "eb", "chosen_reason": "eb_best",
       "eb": {"m_pct": 0.4, "tau2": 1.5, "pool": 2, "chosen_raw_pct": 2.5, "chosen_shrunk_pct": 1.25, "chosen_reduction_pct": 1.25,
              "test_avg_trade_pct": -0.75, "note": "Nearby candidates are correlated: the correction is an indication, it is not exact"},
       "candidates": [{**HOLDOUT["candidates"][0], "eb": _EB_ROW(2.5, 1.0, 1.25, 8)},
                      {**HOLDOUT["candidates"][1], "eb": None}]}


def test_holdout_panel_has_the_choice_of_the_best():
    box = re.search(r'<details id="study-holdout"[^>]*>(.*?)</details>', HTML, re.S).group(1)
    assert re.search(r'<label>Choice of the best[^<]*<select id="ho-select"', box)
    assert 'fillSelect("ho-select", { score: "Score (Jesse, Sharpe or return)", eb: "Corrected return per trade (Empirical Bayes)" }, "score", false)' in SCRIPT


@needs_node
def test_check_holdout_sends_select_only_for_eb():
    u = run_js("""[checkHoldout("grid", "", "", [], "eb"), checkHoldout("grid", "", "", [], "score"), checkHoldout("grid", "", "", []),
                   checkHoldout("genetic", "7", "", [], "eb")]""")
    assert u[0] == {"value": {"select": "eb"}} and u[1] == {"value": {}} and u[2] == {"value": {}}
    assert u[3] == {"value": {"method": "genetic", "seed": "7", "select": "eb"}}


@needs_node
def test_holdout_html_shows_raw_corrected_reduction_the_test_and_the_note_with_eb():
    esc = re.search(r"^const esc = .*$", SCRIPT, re.M).group(0).replace("const esc", "globalThis.esc")
    h = run_js("(() => { %s; return [holdoutHtml(%s), holdoutHtml(%s)]; })()" % (esc, json.dumps(_EB), json.dumps(HOLDOUT)))
    t = html.unescape(text_of(h[0]))
    for head in ("Raw per trade %", "Corrected per trade %", "Reduction %"):
        assert head in t, head
    rows = [text_of(r) for r in re.findall(r"<tr[^>]*>.*?</tr>", re.search(r"<tbody>.*?</tbody>", h[0], re.S).group(0))]
    assert "+2.50" in rows[0] and "+1.25" in rows[0] and "1.25" in rows[0], rows[0]
    assert "—" in rows[1] and "chosen" in rows[0]
    assert "Chosen by corrected average return per trade (Empirical Bayes), not by score" in t
    assert "Average return per trade in the test: -0.75%" in t, "the test next to the corrected value"
    assert "Nearby candidates are correlated: the correction is an indication, it is not exact." in t
    assert "Raw per trade" not in text_of(h[1]) and "Empirical" not in text_of(h[1]), "without eb: the usual page"


@needs_node
def test_holdout_html_says_tau2_zero_only_when_tau2_is_zero():
    esc = re.search(r"^const esc = .*$", SCRIPT, re.M).group(0).replace("const esc", "globalThis.esc")
    zero = {**_EB, "eb": {**_EB["eb"], "tau2": 0.0}}
    tie = {**_EB, "chosen_reason": "eb_tie_first_by_order", "eb": {**_EB["eb"], "tau2": 1.5}}
    h = run_js("(() => { %s; return [holdoutHtml(%s), holdoutHtml(%s), holdoutHtml(%s)]; })()"
               % (esc, json.dumps(zero), json.dumps(tie), json.dumps(_EB)))
    t = [html.unescape(text_of(x)) for x in h]
    assert ("τ²=0: all the candidates in the group coincide after the correction, so the first in order was chosen."
            in t[0])
    assert "τ²=0" not in t[1] and "τ²=0" not in t[2]


@needs_node
def test_holdout_html_explains_a_negative_reduction_with_eb():
    esc = re.search(r"^const esc = .*$", SCRIPT, re.M).group(0).replace("const esc", "globalThis.esc")
    neg = {**_EB, "eb": {**_EB["eb"], "chosen_raw_pct": 0.1, "chosen_shrunk_pct": 0.3, "chosen_reduction_pct": -0.2}}
    h = run_js("(() => { %s; return [holdoutHtml(%s), holdoutHtml(%s)]; })()" % (esc, json.dumps(neg), json.dumps(_EB)))
    t = [html.unescape(text_of(x)) for x in h]
    assert "raised by the correction by 0.20" in t[0] and "the raw value is below the average" in t[0]
    assert "(reduction 1.25)" in t[1] and "raised by the correction by" not in t[1], "positive reduction: as before"
    assert "negative = raised" in t[1], "column header"


def test_page_select_eb_is_sent_and_back_to_score_sends_nothing(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const open = (id) => {{ p.el(id).open = true; p.el(id).listeners.toggle.forEach(f => f({{}})); }};
      open("study-holdout"); await p.settle();
      const first = p.query("/api/backtest/holdout");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(HOLDOUT)});
      p.change("ho-select", "eb"); await p.settle();
      const eb = p.query("/api/backtest/holdout");
      await p.respond("/api/backtest/holdout", 200, {json.dumps(_EB)});
      const html = p.el("study-holdout-body").innerHTML;
      p.change("ho-select", "score"); await p.settle();
      return {{ first, eb, back: p.query("/api/backtest/holdout"), html }};
    """)
    assert u["first"] == FIRST_QUERY and u["back"] == FIRST_QUERY
    assert u["eb"] == {**FIRST_QUERY, "select": "eb"}
    assert "Empirical Bayes" in text_of(u["html"])


# ---------------------------------------------- Strategy with a named option (volatility breakout)
VB_DEFAULTS = {"bb_window": "20", "bb_k": "2", "squeeze_bars": "20", "squeeze_pct": "5", "channel": "20",
               "squeeze_mode": "absolute", "squeeze_recent": "10", "squeeze_ref": "20", "squeeze_drop_pct": "60"}
VB_QUERY = {k: v for k, v in FIRST_QUERY.items() if k not in ("short_window", "long_window")} | {
    "strategy": "volatility_breakout", **VB_DEFAULTS}
VB_PARAMS = {"bb_window": 20, "bb_k": 2.0, "squeeze_bars": 20, "squeeze_pct": 5.0, "channel": 20, "squeeze_mode": "relative",
             "squeeze_recent": 10, "squeeze_ref": 20, "squeeze_drop_pct": 60.0, "initial_capital": 10000.0, "fee_bps": 5.0,
             "execution": "next_open", "slippage_bps": 0.0, "position_size_pct": 100.0, "rating_filter": "off"}
VB_PICK = 'p.change("bt-strategy", "volatility_breakout");'


def test_page_breakout_has_a_select_among_the_other_parameters(page):
    u = page(SP + """
      const p = await loaded();
      await p.backtested(BT());
      """ + VB_PICK + """
      const main = p.el("bt-strategy-main").children, more = p.el("bt-strategy-more-fields").children;
      const mode = sp("squeeze_mode");
      const shape = { main: main.map(l => l.attrs.for), more: more.map(l => l.attrs.for), label: more[0].children[0].textContent,
                      tag: mode.tagName, id: mode.id, value: mode.value, described: mode.attrs["aria-describedby"],
                      options: mode.options.map(o => [o.value, o.textContent]) };
      p.el("bt-run").click(); await p.settle();
      const first = p.query("/api/backtest?");
      await p.backtested(BT({ strategy: "volatility_breakout", params: %s }));
      mode.value = "relative";
      p.el("bt-run").click(); await p.settle();
      return { shape, first, second: p.query("/api/backtest?"), text: p.el("bt-params").textContent };
    """ % json.dumps(VB_PARAMS))
    s = u["shape"]
    assert s["main"] == [f"bt-sp-{k}" for k in list(VB_DEFAULTS)[:5]]
    assert s["more"] == [f"bt-sp-{k}" for k in list(VB_DEFAULTS)[5:]]
    assert (s["label"], s["tag"], s["id"], s["value"]) == ("Squeeze mode", "SELECT", "bt-sp-squeeze_mode", "absolute")
    assert s["described"] == "bt-strategy-note"
    assert s["options"] == [["absolute", "absolute"], ["relative", "relative"]]
    assert u["first"] == VB_QUERY and u["second"] == {**VB_QUERY, "squeeze_mode": "relative"}


def test_page_breakout_wrong_option_is_not_sent(page):
    u = page(SP + """
      const p = await loaded();
      await p.backtested(BT());
      """ + VB_PICK + """
      sp("squeeze_mode").value = "other";
      const before = p.sentTo("/api/backtest");
      p.el("bt-run").click(); await p.settle();
      return { sent: p.sentTo("/api/backtest") - before, focus: p.look().focus, text: p.el("bt-params").textContent,
               open: p.el("bt-strategy-more").open };
    """)
    assert u["sent"] == 0 and u["focus"] == "bt-sp-squeeze_mode" and u["open"] is True
    assert "Squeeze mode: choose one of absolute, relative." in u["text"]


def test_page_bot_configuration_restores_the_squeeze_mode(page):
    u = page(SP + """
      const p = await loaded({}, STATUS({ strategy: "volatility_breakout", strategy_params: %s }));
      await p.backtested(BT());
      p.el("bt-bot").click(); await p.settle();
      const q = p.query("/api/backtest?"), value = sp("squeeze_mode").value;
      // A status without the option (or with an unknown one): the default.
      const r = await loaded({}, STATUS({ strategy: "volatility_breakout", strategy_params: { squeeze_mode: "<b>" } }));
      await r.backtested(BT());
      r.el("bt-bot").click(); await r.settle();
      return { q, value, other: r.query("/api/backtest?").squeeze_mode };
    """ % json.dumps(VB_PARAMS))
    assert u["value"] == "relative" and u["q"]["squeeze_mode"] == "relative" and u["q"]["strategy"] == "volatility_breakout"
    assert u["other"] == "absolute"


def test_page_history_keeps_both_modes_and_redo_restores_them(page):
    absolute = {**VB_PARAMS, "squeeze_mode": "absolute"}
    u = page(f"""
      const p = await loaded({{ local: "real" }});
      const sp = (k) => p.run(`spInputs[${{JSON.stringify(k)}}]`);
      await p.backtested(BT());
      {VB_PICK}
      for (const params of [{json.dumps(VB_PARAMS)}, {json.dumps(absolute)}]) {{
        sp("squeeze_mode").value = params.squeeze_mode;
        p.el("bt-run").click(); await p.settle();
        await p.backtested(BT({{ strategy: "volatility_breakout", params }}, {{ assumptions: {{ dataset_sha256: "{SHA_A}" }} }}));
      }}
      const entries = JSON.parse(p.localMap.get("{HKEY}")).filter(e => e.strategy === "volatility_breakout");
      {OPEN_HISTORY}
      const relative = entries.find(e => e.strategy_params.squeeze_mode === "relative");
      p.el("history-table").listeners.click.forEach(f => f({{ target: {{ closest: (sel) =>
        sel === "button[data-redo]" ? {{ dataset: {{ redo: relative.id }} }} : null }} }}));
      await p.settle();
      return {{ modes: entries.map(e => e.strategy_params.squeeze_mode), value: sp("squeeze_mode").value,
               q: p.query("/api/backtest", -1) }};
    """)
    assert u["modes"] == ["absolute", "relative"]
    assert u["value"] == "relative" and u["q"]["squeeze_mode"] == "relative"


@pytest.mark.parametrize("choices", [None, [], "absolute", ["<b>"], [1], [f"c{i}" for i in range(21)]])
def test_page_catalog_with_malformed_choices_drops_the_strategy(choices):
    catalog = {"strategies": [
        {"name": "moving_average_crossover", "params": []},
        {"name": "volatility_breakout", "params": [{"name": "squeeze_mode", "type": "choice", "choices": choices}]}]}
    good = run_js("cleanCatalog(%s)" % json.dumps(catalog))
    assert [s["name"] for s in good["strategies"]] == ["moving_average_crossover"]


def test_page_strategy_texts_show_the_option():
    assert run_js('[strategyParamsText("volatility_breakout", { squeeze_mode: "relative", channel: 20, fee_bps: 5 }), '
                  'strategyLabel("volatility_breakout")]') == ["channel 20 · squeeze_mode relative",
                                                               "Breakout after a volatility squeeze"]


@needs_node
def test_history_names_the_breakout_and_shows_the_active_mode_only():
    common = {"bb_window": 20, "bb_k": 2.0, "squeeze_bars": 15, "squeeze_pct": 5.0, "channel": 30,
              "squeeze_recent": 10, "squeeze_ref": 40, "squeeze_drop_pct": 60.0}
    entries = [hist_entry(i, strategy="volatility_breakout", strategy_params={**common, "squeeze_mode": mode})
               for i, mode in enumerate(("absolute", "relative"), 1)]
    absolute = "Breakout 30 · BB 20/2 · width ≤ 5% for 15"
    relative = "Breakout 30 · BB 20 · volatility drop 60% (10/40)"
    cmp = run_js(f"historyCompare(historySanitize({json.dumps(entries)}).entries)")
    assert [h["sub"] for h in cmp["heads"]] == [f"SPY 1d · {absolute}", f"SPY 1d · {relative}"]
    rows = {r["label"]: [c["text"] for c in r["cells"]] for g in cmp["groups"] for r in g["rows"]}
    assert rows["Strategy parameters"] == [absolute, relative]
    text = json.dumps(cmp["chart"], ensure_ascii=False)
    assert f"Run 1: SPY {absolute}" in text and f"Run 2: SPY {relative}" in text


# ------------------------------------------ Strategy fitness and bot results
FITNESS = {"state": "not suitable", "days": 60, "long_days": 60, "short_days": 30, "paper_days": 20,
           "backtest_days": 40, "sum_long_pct": 3.5, "sum_short_pct": -1.25, "monthly_long_pct": 1.75,
           "monthly_short_pct": -1.25, "mostly_backtest": True, "reason": None, "note": "course rule, unproven"}
BOT_PROFIT = {"symbol": "SPY", "source": "store", "reserve": False, "notes": [], "first": "2026-12-01T10:00:00",
              "last": "2026-12-09T10:00:00", "equity": 10100.0, "pnl": 100.0, "total_return_pct": 1.0,
              "buy_and_hold_return_pct": 2.0, "realized_pnl": 60.0, "unrealized_pnl": 40.0, "fees": 3.5, "num_trades": 3,
              "mock_cycles": 0, "stats": {"round_trips": 1, "win_rate_pct": 100.0, "expectancy_pct": 0.6, "profit_factor": None}}
BOT_DAY = {"date": "2026-12-08", "return_pct": 0.5, "buy_hold_pct": -0.2, "pnl": 50.0, "end_equity": 10100.0, "trades": 1,
           "simulated": False, "reset": False, "complete": True}
BOT_DAILY = {"symbol": "SPY", "source": "store", "reserve": False, "notes": [], "days": 30,
             "rows": [BOT_DAY, {**BOT_DAY, "date": "2026-12-09", "complete": False, "simulated": True}]}
BOT_TRIP = {"entry_time": "2026-12-02T10:00:00", "exit_time": None, "quantity": 2.0, "entry_price": 100.0,
            "exit_price": 101.0, "net_pct": 1.0, "pnl": 2.0, "fees": 0.5, "status": "open", "exit_reason": "<b>x"}
BOT_TRADES = {"symbol": "SPY", "source": "store", "reserve": False, "notes": [], "total": 120, "offset": 0, "limit": 50,
              "trades": [BOT_TRIP]}


def test_fitness_and_bot_results_are_in_the_page():
    order = ('id="rating-card"', 'id="fitness"', 'id="boteq-box"', 'id="botres-box"', 'id="bt-symbol"')
    assert [HTML.index(x) for x in order] == sorted(HTML.index(x) for x in order)
    assert '<details id="botres-box" class="fold">' in HTML
    assert "nformation only: the bot does not pause" in HTML
    assert HTML.index('id="study-gap"') < HTML.index('id="study-fitness"')
    for element_id in ("fitness-note", "botres", "botres-note", "study-fitness-body", "study-fitness-lock"):
        assert HTML.count(f'id="{element_id}"') == 1, element_id
    assert re.search(r'const JOB_KINDS = \{[^}]*\}', HTML).group(0).count("fitness") == 0


@needs_node
def test_page_fitness_card_shows_the_status_and_copes_with_an_older_server(page):
    u = page(f"""
      const p = await loaded({{}}, STATUS({{ fitness: {json.dumps(FITNESS)} }}));
      const shown = p.el("fitness").innerHTML, sent = p.sentTo("/api/status");
      await p.tick(); await p.respond("/api/status", 200, STATUS()); await p.respond("/api/logs", 200, LOGS());
      return {{ shown, sent, older: p.el("fitness").innerHTML }};
    """)
    t = text_of(u["shown"])
    assert u["sent"] == 1 and "Not suitable" in t and "(mostly from backtest)" in t
    assert "+3.50%" in t and "-1.25%" in t and "+1.75%" in t and "20 paper, 40 backtest" in t
    assert "Strategy fitness not available" in u["older"]


@needs_node
def test_page_bot_results_load_on_opening_escape_and_page(page):
    u = page(f"""
      const p = await loaded();
      await p.backtested(BT());
      const answer = async () => {{ await p.respond("/api/profit", 200, {json.dumps(BOT_PROFIT)});
        await p.respond("/api/daily", 200, {json.dumps(BOT_DAILY)});
        await p.respond("/api/trades", 200, {json.dumps(BOT_TRADES)}); }};
      const closed = p.sentTo("/api/profit") + p.sentTo("/api/daily") + p.sentTo("/api/trades");
      p.el("botres-box").open = true; p.el("botres-box").listeners.toggle.forEach(f => f({{}})); await p.settle();
      const queries = [p.query("/api/daily"), p.query("/api/trades")];
      await answer();
      const html = p.el("botres").innerHTML;
      const target = {{ closest: () => ({{ getAttribute: () => "50" }}) }};
      p.el("botres").listeners.click.forEach(f => f({{ target }})); await p.settle();
      const next = p.query("/api/trades");
      await p.respond("/api/profit", 500, {{}}); await p.respond("/api/daily", 200, {json.dumps(BOT_DAILY)});
      await p.respond("/api/trades", 200, {json.dumps(BOT_TRADES)});
      return {{ closed, queries, html, next, kept: p.el("botres").innerHTML === html, note: p.el("botres-note").textContent }};
    """)
    assert u["closed"] == 0 and u["queries"] == [{"days": "30"}, {"limit": "50", "offset": "0"}]
    html, t = u["html"], text_of(u["html"])
    assert "Last backtest" in t and "2025-03-03 to 2026-11-27" in t and "2026-12-01 to 2026-12-09" in t
    assert "+13.96%" in t and "+2.00%" in t and "in progress" in t and "simulated data" in t
    assert "&lt;b&gt;x" in html and "<b>x" not in html and "1–1 of 120" in t
    assert html.count('class="scroll" tabindex="0" role="region"') == 3
    assert u["next"]["offset"] == "50" and u["kept"]
    assert u["note"].startswith("Bot results not available (error 500). Data shown: the previous ones.")


@needs_node
def test_page_bot_results_red_badge_for_simulated_cycles(page):
    u = page(f"""
      const p = await loaded();
      p.el("botres-box").open = true; p.el("botres-box").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/profit", 200, {json.dumps({**BOT_PROFIT, "mock_cycles": 4})});
      await p.respond("/api/daily", 200, {json.dumps({**BOT_DAILY, "rows": []})});
      await p.respond("/api/trades", 200, {json.dumps({**BOT_TRADES, "trades": [], "total": 0})});
      return p.el("botres").innerHTML;
    """)
    assert '<span class="badge danger">simulated data</span>' in u and "4 cycles on" in u
    assert "No day recorded yet." in u and "No trade yet." in u


@needs_node
def test_page_static_new_paths_are_computed_by_the_local_python(page):
    u = page("""
      const s = makePage({ staticSite: true }); await s.settle();
      s.run(`loadPython = async () => ({ py: { toPy: (x) => x }, json: { dumps: (x) => JSON.stringify(x), loads: (x) => JSON.parse(x) },
        api: { bot_trades: (status, limit, offset) => ({ fn: "trades", symbol: status.symbol, limit, offset }),
               bot_profit: (status, csv) => ({ fn: "profit", csv }),
               bot_daily: (status, csv, days, today) => ({ fn: "daily", csv, days, today: today.length }) } })`);
      const out = [];
      for (const path of ["/api/trades", "/api/profit", "/api/daily"]) {
        const got = s.run(`staticGet("${path}", new URLSearchParams({ days: "30", limit: "50", offset: "50" }))`);
        for (let i = 0; i < 4; i++) {
          await s.settle();
          for (const c of s.calls.filter(c => !c.done && /state\\/(status\\.json|equity\\.csv)/.test(c.url))) {
            c.done = true;
            c.resolve({ ok: true, status: 200, json: async () => ({ symbol: "SPY" }),
                        text: async () => c.url.includes("status") ? '{"symbol":"SPY"}' : "the csv" });
          }
        }
        out.push((await got).body);
      }
      return out;
    """)
    assert u == [{"fn": "trades", "symbol": "SPY", "limit": 50, "offset": 50}, {"fn": "profit", "csv": "the csv"},
                 {"fn": "daily", "csv": "the csv", "days": 30, "today": 10}]


@needs_node
def test_page_fitness_study_box(page):
    block = {"final_equity": 10500.0, "total_return_pct": 5.0, "max_drawdown_pct": -3.0}
    study = {"days": 3, "start": "2026-01-01", "end": "2026-01-03", "pauses": 1, "paused_days": 2, "insufficient_days": 0,
             "with_rule": block, "without_rule": block, "buy_and_hold": block,
             "curve": [{"rule": 100, "strategy": 100, "buy_hold": 100}, {"rule": 101, "strategy": 99, "buy_hold": 102},
                       {"rule": 101, "strategy": 98, "buy_hold": 103}]}
    u = page("""
      const p = await loaded();
      await p.backtested(BT());
      """ + RSI_PICK + """
      p.el("bt-run").click(); await p.settle();
      await p.backtested(BT({ strategy: "rsi_macd_fuzzy", params: %s }));
      p.el("study-fitness").open = true; p.el("study-fitness").listeners.toggle.forEach(f => f({})); await p.settle();
      const q = p.query("/api/backtest/fitness-study");
      await p.respond("/api/backtest/fitness-study", 200, %s);
      return { q, lock: p.el("study-fitness-lock").hidden, html: p.el("study-fitness-body").innerHTML };
    """ % (json.dumps(RSI_PARAMS), json.dumps(study)))
    assert u["q"]["strategy"] == "rsi_macd_fuzzy" and u["lock"] is True
    assert u["html"].count("<polyline") == 3
    t = text_of(u["html"])
    assert "With the rule" in t and "Without the rule" in t and "Buy &amp; Hold" in t
    assert "1 pauses, 2 days paused" in t and "10,500.00" in t


@needs_node
def test_page_fitness_card_shows_when_it_was_computed_and_one_cycle_is_singular(page):
    u = page(f"""
      const p = await loaded({{}}, STATUS({{ fitness: {json.dumps({**FITNESS, "computed_at": "2026-12-09T08:15:42.5+00:00"})} }}));
      const shown = p.el("fitness").innerHTML;
      p.el("botres-box").open = true; p.el("botres-box").listeners.toggle.forEach(f => f({{}})); await p.settle();
      await p.respond("/api/profit", 200, {json.dumps({**BOT_PROFIT, "mock_cycles": 1})});
      await p.respond("/api/daily", 200, {json.dumps(BOT_DAILY)});
      await p.respond("/api/trades", 200, {json.dumps(BOT_TRADES)});
      await p.tick(); await p.respond("/api/status", 200, STATUS({{ fitness: {json.dumps(FITNESS)} }}));
      await p.respond("/api/logs", 200, LOGS());
      return {{ shown, without: p.el("fitness").innerHTML, bot: p.el("botres").innerHTML }};
    """)
    assert "computed 2026-12-09 08:15 UTC" in text_of(u["shown"]) and "computed" not in text_of(u["without"])
    assert "1 cycle on simulated data" in u["bot"] and "1 cycles" not in u["bot"]
