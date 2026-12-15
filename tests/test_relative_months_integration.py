# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
Relative metrics, risk profile and monthly summary of the backtest and months of the bot's
paper account, together with the page.

1. With the bot defaults, /api/status, /api/backtest (fields from before), /api/backtest/costs, /api/bot/equity and the site
   without a server are those of the earlier commit 86f6501 (same fingerprint as 1cd0334): the only
   difference is the three new backtest keys and the new endpoint GET /api/bot/equity/monthly.
2. GET /api/backtest = static_api.backtest = POST /api/jobs kind=backtest in the three new keys, vectorized and
   event-driven engine, also with RSI/MACD, stops and 5m lens on mock data; the page's views (node) read those values.
3. Always-invested strategy along the API's path (`backtest_response` → `run_engine`): beta 1 and alpha 0 with the
   vectorized engine, almost with the event-driven engine (broker rounding).
4. Bot with archive, cycles over several months (fake clock, one pause, simulated cycles): composed /api/bot/equity/monthly =
   final equity / first − 1, and equal to the page's function (botMonthly, node) on a state/equity.csv written with
   the same rows, as the site without a server reads it.
5. No network, FastAPI, `config` or server import at module level in the PY_FILES files (the site in Pyodide),
   and every project module they import is also in the site; core/bot_months.py stays out (it serves the server).

Only mock or constructed data: no network calls.
"""

from __future__ import annotations

import ast
import csv
import io
import json
import math
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from tests import test_strategy_lens_exits_integration as reference
from tests.conftest import FixedSignal
from tests.test_dashboard_page import _same_json, needs_node, run_js
from tests.test_jobs import api_jobs, poll_done, post_job  # noqa: F401  (api_jobs is a fixture)

ROOT = Path(__file__).resolve().parent.parent
RELATIVE_KEYS = reference.RELATIVE_KEYS
NEW_ROUTE = ("GET", "/api/bot/equity/monthly")
# Routes of 86f6501 (the round's base), read from main.app.routes of the commit extracted with git archive (without HEAD).
ROUTES_86F6501 = {
    ("GET", "/"), ("GET", "/api/backtest"), ("GET", "/api/backtest/costs"), ("GET", "/api/backtest/grid"),
    ("GET", "/api/backtest/holdout"), ("GET", "/api/backtest/monte-carlo"), ("GET", "/api/backtest/multi"),
    ("GET", "/api/backtest/signal-study"), ("GET", "/api/bot/equity"), ("GET", "/api/data-health"),
    ("GET", "/api/jobs/stats"), ("GET", "/api/jobs/{job_id}"), ("GET", "/api/logs"), ("GET", "/api/rating"),
    ("GET", "/api/signals"), ("GET", "/api/status"), ("GET", "/api/strategies"), ("GET", "/config.js"), ("GET", "/docs"),
    ("GET", "/docs/oauth2-redirect"), ("GET", "/health"), ("GET", "/openapi.json"), ("GET", "/redoc"),
    ("POST", "/api/bot/run-once"), ("POST", "/api/bot/start"), ("POST", "/api/bot/stop"), ("POST", "/api/jobs"),
    ("POST", "/api/jobs/{job_id}/cancel"),
}
# Emergency commands (protected), the only extra routes besides NEW_ROUTE.
CONTROL_ROUTES = {("POST", "/api/bot/unblock"), ("POST", "/api/bot/flatten"), ("POST", "/api/bot/resume")}
# The bot's results and the fitness study.
RESULT_ROUTES = {("GET", "/api/trades"), ("GET", "/api/profit"), ("GET", "/api/daily"),
                 ("GET", "/api/backtest/fitness-study")}
BOT_EQUITY_KEYS = {"symbol", "initial_capital", "source", "rows"}


# ------------------------------------------------ 1. Defaults: as 86f6501, except the new keys and the endpoint
def test_defaults_are_those_of_86f6501_except_the_relative_keys_and_endpoint(ref_now):
    import main
    from core.engine import EQUITY_ROW_FIELDS
    from web import static_api

    got = reference.fingerprint()
    # Bot, status, fields from before of the backtest (API and site, costs included): identical to the reference fingerprint.
    for where in (("status", "keys"), ("bot", "status_keys")):
        ref_keys, new_keys = reference.REFERENCE[where[0]][where[1]], got[where[0]][where[1]]
        # emergency switch and, in /api/status only
        extra = {"strategy_exits", "rules"} | (reference.CONTROL_STATUS_KEYS if where == ("status", "keys") else set())
        assert set(new_keys) - set(ref_keys) == extra and not set(ref_keys) - set(new_keys), where
        got[where[0]][where[1]] = ref_keys
    reference._close(reference.REFERENCE, got)
    assert got["site"] == {k: v["digest"] for k, v in got["api"].items()}
    with TestClient(main.app) as client:
        # The whole response's keys are those from before plus the three new ones, nothing else (API and site).
        for name, q in reference.VARIANTS.items():
            body = client.get("/api/backtest", params={**reference.REF_QUERY, **q}).json()
            site = static_api.backtest({**reference.REF_QUERY, **q}, None)
            want = set(reference.REFERENCE["api"][name]["keys"]) | set(RELATIVE_KEYS)
            if {"stop_loss_pct", "take_profit_pct", "trailing_pct"} & set(q):   # only with an exit level set
                want.add("trade_levels")
            assert set(body) == want and set(site) == want, (name, set(body) ^ want)
            assert all(isinstance(body[k], dict) for k in RELATIVE_KEYS)
        # /api/backtest/costs: no new key (the fingerprint fixes it entirely).
        costs = client.get("/api/backtest/costs", params=reference.REF_QUERY).json()
        assert not set(costs) & set(RELATIVE_KEYS)
        # /api/bot/equity unchanged; the new endpoint is there and is the only extra route.
        eq = client.get("/api/bot/equity", params={"limit": 5}).json()
        assert set(eq) == BOT_EQUITY_KEYS and all(set(r) == set(EQUITY_ROW_FIELDS) for r in eq["rows"])
        assert client.get("/api/bot/equity/monthly").status_code == 200
    routes = {(m, rt.path) for rt in main.app.routes for m in (getattr(rt, "methods", None) or ()) if m != "HEAD"}
    # Now there is also the opening-gap study.
    expected = ROUTES_86F6501 | {NEW_ROUTE, ("GET", "/api/backtest/gap-study")} | CONTROL_ROUTES | RESULT_ROUTES
    assert routes == expected, routes ^ expected


@pytest.fixture
def ref_now(monkeypatch):
    """Mock series with the reference fingerprint's dates; the API's data cache is emptied before and after."""
    import main
    import utils.data_fetcher as df_mod

    monkeypatch.setattr(df_mod, "utc_now", lambda: reference.REF_NOW)
    main.engine.fetcher.clear_cache()
    yield reference.REF_NOW
    main.engine.fetcher.clear_cache()


# ------------------------------------------------ 2. API = site = jobs in the three new keys
RSI_LENS = {**{k: v for k, v in reference.REF_QUERY.items() if k not in ("short_window", "long_window")},
            "strategy": "rsi_macd_fuzzy", **{k: str(v) for k, v in reference.TUNED.items()}, "stop_loss_pct": "2",
            "take_profit_pct": "2", "lens": "5m"}
PARITY = {
    "vectorized": reference.REF_QUERY,
    "events": {**reference.REF_QUERY, "engine": "events"},
    "rsi_stops_lens": RSI_LENS,
    "rsi_stops_lens_events": {**RSI_LENS, "engine": "events"},
}


@pytest.mark.parametrize("name", list(PARITY))
def test_relative_keys_are_the_same_on_the_api_the_site_and_the_jobs(name, ref_now, api_jobs):  # noqa: F811
    import main
    from web import static_api

    q = PARITY[name]
    api_jobs()
    with TestClient(main.app) as client:
        r = client.get("/api/backtest", params=q)
        assert r.status_code == 200, r.text
        job = post_job(client, "backtest", q)
        assert job.status_code == 202, job.text
        done = poll_done(client, job.json()["id"])
    api, site = r.json(), static_api.backtest(q, None)
    assert done["status"] == "done", done
    for key in RELATIVE_KEYS:
        assert api[key] == site[key] == done["result"][key], key
    json.dumps({k: api[k] for k in RELATIVE_KEYS}, allow_nan=False)
    # Same period and capital as Buy & Hold: returns from the bar after t0, compound of the months = the curve's return.
    curve = api["equity_curve"]
    rel, summ = api["relative_metrics"], api["monthly_summary"]
    assert rel["bars"] + rel["dropped_bars"] == len(curve) - 1
    capital = api["metrics"]["initial_capital"]
    # (the curve's equity in the response is rounded to the cent: 0.005 on 10,000 = 5e-5 percentage points)
    assert abs(summ["compounded_pct"] - (curve[-1]["equity"] / capital - 1) * 100) <= 1e-4
    bench = api["risk_profile"]["benchmark"]
    assert bench["max_drawdown_pct"] == api["benchmark_metrics"]["max_drawdown_pct"]
    assert api["risk_profile"]["strategy"]["max_drawdown_pct"] == api["metrics"]["max_drawdown_pct"]


def _it(v, d=2, sign=False):
    """Number as the page writes it (num()/signed(): fixed decimals, dot decimal separator, comma thousands; null = «—»)."""
    if v is None:
        return "—"
    r = float(f"{v:.{d}f}")
    s = f"{abs(r):,.{d}f}"
    return ("+" if sign and r > 0 else "-" if r < 0 else "") + s


@needs_node
@pytest.mark.parametrize("name", ["vectorized", "rsi_stops_lens_events"])
def test_the_page_views_read_the_real_relative_keys(name, ref_now):
    """The page's pure views on the real contracts, not on fake responses."""
    from web import static_api

    body = static_api.backtest(PARITY[name], None)
    rel, risk, summ = body["relative_metrics"], body["risk_profile"], body["monthly_summary"]
    got = run_js(f"[relativeView({json.dumps(rel)}), riskView({json.dumps(risk)}), "
                 f"monthBars({json.dumps(body['monthly_returns'])}, {json.dumps(summ)})]")
    view, rv, bars = got
    assert [r[0] for r in view["rows"]] == ["beta", "alpha_annual_pct", "correlation", "tracking_error_pct", "information_ratio"]
    assert [r[2] for r in view["rows"]] == [_it(rel["beta"], 4), _it(rel["alpha_annual_pct"], 2, True), _it(rel["correlation"], 4),
                                            _it(rel["tracking_error_pct"], 2), _it(rel["information_ratio"], 3, True)]
    assert view["notes"] == rel["notes"] and view["method"] == rel["method"] and view["few"] == rel["few_bars"]
    word = lambda p: p["level"] or "unclassified"   # noqa: E731
    assert rv["line"] == "Risk profile: %s · Buy & Hold: %s · recovery of the worst drawdown: %s" % (
        word(risk["strategy"]), word(risk["benchmark"]), risk["strategy"]["recovery"] or "unclassified")
    assert rv["rules"] == risk["rules"] and rv["strategy"]["levelText"] == risk["strategy"]["level_text"]
    assert [b["month"] for b in bars["bars"] if b["partial"]] == summ["partial_months"]
    assert [b["month"] for b in bars["bars"]] == [r["month"] for r in body["monthly_returns"]]
    assert _same_json([bars["mean"], bars["benchMean"]], [summ["mean_full_pct"], summ["benchmark_mean_full_pct"]])


# ------------------------------------------------ 3. Always invested along the API's path
@pytest.mark.parametrize("engine", ["vectorized", "events"])
def test_always_invested_through_backtest_response_has_beta_one(engine):
    from strategy.quant_model import StrategyParams
    from utils.data_fetcher import generate_mock_ohlcv
    from web import report

    data = generate_mock_ohlcv("SPY", "2y", "1d").assign(sig=1)
    strategy = FixedSignal(StrategyParams(fee_bps=5, slippage_bps=5, position_size_pct=100))
    body = report.backtest_response(strategy, data, 252, {"symbol": "SPY", "interval": "1d"}, engine=engine)
    rel = body["relative_metrics"]
    assert rel["information_ratio"] is None and report.REL_SAME_TEXT in rel["notes"]
    if engine == "vectorized":
        assert (rel["beta"], rel["alpha_annual_pct"], rel["correlation"], rel["tracking_error_pct"]) == (1.0, 0.0, 1.0, 0.0)
    else:   # the broker's rounding: almost
        assert abs(rel["beta"] - 1) < 1e-4 and abs(rel["alpha_annual_pct"]) < 1e-2 and rel["tracking_error_pct"] < 0.01
    # The strategy's profile and Buy & Hold's are on the same curve (except for the entry costs).
    s, b = body["risk_profile"]["strategy"], body["risk_profile"]["benchmark"]
    assert s["bars"] == b["bars"] and s["drawdowns"] == b["drawdowns"] and s["level"] == b["level"]


# ------------------------------------------------ 4. Bot months from the archive = the page's function on the CSV
class _Clock:
    """Fake engine clock: `evaluated_at` (core.engine._now) and therefore the timestamp of the equity rows."""

    def __init__(self):
        self.iso = None

    def __call__(self):
        return self.iso


class _Source:
    """Like tests.test_bot_equity._Reveal, but the source of each cycle is chosen (yahoo = real data, mock = simulated)."""

    last_source_used = "yahoo"

    def __init__(self, full, k):
        self.full, self.k, self.source = full, k, "yahoo"

    def pin(self, *a):
        pass

    def now(self):
        return self.full.index[self.k - 1] + pd.Timedelta(minutes=30)

    def get_ohlcv_with_info(self, symbol, period, interval):
        from utils.data_fetcher import DataInfo

        df = self.full.iloc[: self.k].copy()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source=self.source, source=self.source,
                            rows=len(df), last_bar=df.index[-1].isoformat(),
                            fetched_at=(self.now() - pd.Timestamp(0)).total_seconds())


# UTC instants of the cycles: January-March, April without cycles (bot off), May with a cycle on simulated data, June.
CYCLE_TIMES = ["2026-01-12T10:00:00+00:00", "2026-01-20T10:00:00+00:00", "2026-01-31T23:00:00+00:00",
               "2026-02-03T10:00:00+00:00", "2026-02-27T10:00:00+00:00", "2026-03-02T10:00:00+00:00",
               "2026-03-16T10:00:00+00:00", "2026-03-31T10:00:00+00:00", "2026-05-04T10:00:00+00:00",
               "2026-05-12T10:00:00+00:00", "2026-05-29T10:00:00+00:00", "2026-06-01T10:00:00+00:00",
               "2026-06-15T10:00:00+00:00", "2026-06-30T10:00:00+00:00", "2026-07-03T10:00:00+00:00"]
MOCK_CYCLES = {"2026-05-12T10:00:00+00:00"}


@needs_node
def test_bot_months_from_the_archive_equal_the_page_on_the_same_equity_csv(tmp_path, monkeypatch):
    import core.engine as engine_mod
    import main
    from config import Settings
    from core.bot_months import bot_monthly
    from core.engine import TradingEngine
    from tools.bot_once import EQUITY_FIELDS
    from utils.data_fetcher import generate_mock_ohlcv

    full = generate_mock_ohlcv("X", "60d", "1h")
    clock = _Clock()
    monkeypatch.setattr(engine_mod, "_now", clock)
    cfg = replace(Settings(), data_source="mock", symbol="X", data_interval="1h", data_period="60d", broker="paper",
                  state_db_path=str(tmp_path / "bot.db"))
    fetcher = _Source(full, 60)
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    signals = [1, 1, 0, 1, 1, 0, 0, 1, 1, 1, 0, 1, 1, 0, 1]

    def latest(data):
        return {"timestamp": data.index[-1].isoformat(), "close": float(data["close"].iloc[-1]),
                "signal": signals[min(eng.cycles, len(signals) - 1)], "action": "HOLD"}

    monkeypatch.setattr(eng.strategy, "latest_signal", latest)
    for ts in CYCLE_TIMES:
        clock.iso = ts
        fetcher.source = "mock" if ts in MOCK_CYCLES else "yahoo"
        eng.run_cycle()
        fetcher.k += 7
    rows = eng.equity(limit=5000)["rows"]
    assert eng.equity()["source"] == "state_db" and [r["timestamp"] for r in rows] == CYCLE_TIMES
    assert len({r["equity"] for r in rows}) > 3, "the account must move: the test would prove nothing"

    monkeypatch.setattr(main, "engine", eng)
    body = TestClient(main.app).get("/api/bot/equity/monthly").json()
    assert body["source"] == "state_db" and body["reserve"] is False and body["notes"] == []
    months, summ = body["months"], body["summary"]
    assert [m["month"] for m in months] == ["2026-01", "2026-02", "2026-03", "2026-05", "2026-06", "2026-07"]
    may = months[3]
    assert may["gap_before"] and may["partial"] and may["simulated"] and may["mock_cycles"] == 1
    assert [m["month"] for m in months if not m["partial"] and not m["simulated"]] == ["2026-02", "2026-03", "2026-06"]
    # Compound = final equity / first − 1 (also across the pause), and = product of the months.
    first, last = rows[0], rows[-1]
    assert summ["compounded_pct"] == (last["equity"] / first["equity"] - 1) * 100 + 0.0
    assert summ["buy_hold_compounded_pct"] == (last["price"] / first["price"] - 1) * 100 + 0.0
    prod = math.prod(1 + m["return_pct"] / 100 for m in months)
    assert math.isclose((prod - 1) * 100, summ["compounded_pct"], rel_tol=1e-9, abs_tol=1e-9)
    pure = bot_monthly(rows)
    assert {k: body[k] for k in ("first", "last", "cycles", "months", "summary")} == pure

    # The site without a server: the same rows in state/equity.csv (as tools/bot_once.py writes them), read by the page.
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=EQUITY_FIELDS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in EQUITY_FIELDS})
    page = run_js(f"botMonthly(parseEquityCsv({json.dumps(buf.getvalue())}))")
    assert _same_json(page, pure), (page, pure)


# ------------------------------------------------ 5. Files of the site without a server: no server or network
SERVER_ONLY = {"fastapi", "starlette", "uvicorn", "yfinance", "requests", "httpx", "aiohttp", "urllib3", "socket",
               "config", "main", "core.engine", "core.state_store", "core.bot_months", "core.standby",
               "urllib.request", "http.client", "sqlite3"}


def _module_level_imports(tree: ast.Module) -> set[str]:
    """Modules imported outside functions and classes (also inside module-level if/try)."""
    found: set[str] = set()

    def visit(nodes):
        for n in nodes:
            if isinstance(n, ast.Import):
                found.update(a.name for a in n.names)
            elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                found.add(n.module)
                found.update(f"{n.module}.{a.name}" for a in n.names)
            elif isinstance(n, ast.If) and ast.unparse(n.test) in ("TYPE_CHECKING", "typing.TYPE_CHECKING"):
                visit(n.orelse)          # «if TYPE_CHECKING:» never runs (only for types, as in execution/broker.py)
            elif isinstance(n, (ast.If, ast.Try, ast.With)) or type(n).__name__ == "TryStar":
                for field in ("body", "orelse", "finalbody"):
                    visit(getattr(n, field, []) or [])
                for h in getattr(n, "handlers", []) or []:
                    visit(h.body)
    visit(tree.body)
    return found


def test_static_site_files_import_nothing_of_the_server_at_module_level():
    from tools.build_static_site import PY_FILES

    assert "core/bot_months.py" not in PY_FILES, "the bot's months in the site are in JavaScript (botMonthly)"
    site_modules = {f[:-3].replace("/", ".").removesuffix(".__init__") for f in PY_FILES}
    project = {p.name for p in ROOT.iterdir() if p.is_dir() and (p / "__init__.py").exists()} | {"config", "main"}
    for f in PY_FILES:
        names = _module_level_imports(ast.parse((ROOT / f).read_text(encoding="utf-8")))
        bad = {n for n in names if n in SERVER_ONLY or n.split(".")[0] in SERVER_ONLY}
        assert not bad, (f, bad)
        # Every project module imported at module level must be in the site (in Pyodide there is nothing else).
        for n in names:
            parts = n.split(".")
            if parts[0] not in project:
                continue
            candidates = {".".join(parts[:i]) for i in range(1, len(parts) + 1)}
            assert candidates & site_modules, (f, n)
