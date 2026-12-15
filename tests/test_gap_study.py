# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Opening gap study: after an opening that gaps sharply down or up, does the price recover during the day?"""

import numpy as np
import pandas as pd
import pytest

from strategy.research import gap_study
from utils.data_fetcher import generate_mock_ohlcv

FEE, SLIP = 5.0, 5.0


def _df(open_, close) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(close), freq="D")
    o, c = np.asarray(open_, dtype=float), np.asarray(close, dtype=float)
    return pd.DataFrame({"open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c, "volume": 1.0},
                        index=idx)


def _flat_with(n=10, day=5, open_=95.0, close=95.95):
    """Close 100 with no gap, except the day `day`: it opens at `open_` and closes at `close`; the following stays at `close`."""
    opens, closes = [100.0] * n, [100.0] * n
    opens[day] = open_
    for t in range(day, n):
        closes[t] = close
        if t > day:
            opens[t] = close
    return _df(opens, closes)


def _out(open_, close, c, s):
    """Outcome of a day: close(1 - s) / (open(1 + s)) · (1 - c)² − 1, in percentage points."""
    return (close * (1 - s) / (open_ * (1 + s)) * (1 - c) ** 2 - 1) * 100


def _row(out, threshold, direction):
    return next(r for r in out["rows"] if r["threshold"] == threshold and r["direction"] == direction)


def _event_days(k, gap_open=95.0, close=100.0):
    """1 + 2k days: the odd days open down 5% and close at 100 (k events)."""
    n = 1 + 2 * k
    opens = [100.0 if t % 2 == 0 else gap_open for t in range(n)]
    return _df(opens, [close] * n)


# a) a -5% gap with a close +1% above the open
def test_a_gap_of_minus_five_percent_is_one_event_for_thresholds_two_and_four():
    out = gap_study(_flat_with(), (2, 4, 6), fee_bps=FEE, slippage_bps=SLIP)
    expected = _out(95.0, 95.95, FEE / 1e4, SLIP / 1e4)
    for threshold in (2, 4):
        row = _row(out, threshold, "down")
        assert row["events"] == 1
        assert row["mean_pct"] == pytest.approx(expected, abs=1e-4)
        assert row["positive_pct"] == 100.0 and row["mean_ci95_pct"] is None
    assert _row(out, 6, "down")["events"] == 0
    assert all(_row(out, s, "up")["events"] == 0 for s in (2, 4, 6))
    assert [e["gap_pct"] for e in out["events"]] == [-5.0]
    assert out["events"][0]["date"] == "2024-01-06"
    assert out["events"][0]["outcome_pct"] == pytest.approx(expected, abs=1e-4)
    assert [(r["threshold"], r["direction"]) for r in out["rows"]] == [
        (2, "down"), (2, "up"), (4, "down"), (4, "up"), (6, "down"), (6, "up")]


# b) costs, excess and down/up separation
def test_b_zero_costs_give_exactly_one_percent_and_higher_costs_lower_the_outcome():
    data = _flat_with()
    gross = gap_study(data, (2,), fee_bps=0, slippage_bps=0)
    assert _row(gross, 2, "down")["mean_pct"] == pytest.approx(1.0, abs=1e-9)
    assert gross["events"][0]["outcome_pct"] == 1.0
    net = gap_study(data, (2,), fee_bps=FEE, slippage_bps=0)
    both = gap_study(data, (2,), fee_bps=FEE, slippage_bps=SLIP)
    assert _row(both, 2, "down")["mean_pct"] < _row(net, 2, "down")["mean_pct"] < _row(gross, 2, "down")["mean_pct"]


def test_b_excess_mean_is_the_event_mean_minus_the_baseline_mean_of_all_valid_days():
    data = _flat_with(n=10)
    out = gap_study(data, (2,), fee_bps=0, slippage_bps=0)
    # 9 valid days (t >= 1): the event returns +1%, the others 0% (open = close); the baseline includes the event.
    baseline = 1.0 / 9
    assert out["days"] == 9 and out["baseline"]["days"] == 9
    assert out["baseline"]["mean_pct"] == pytest.approx(baseline, abs=1e-4)
    assert _row(out, 2, "down")["excess_mean_pct"] == pytest.approx(1.0 - baseline, abs=1e-4)
    assert out["start"] == "2024-01-02" and out["end"] == "2024-01-10"
    assert out["fee_bps"] == 0 and out["slippage_bps"] == 0 and out["thresholds"] == [2]


def test_b_down_and_up_gaps_are_separate():
    opens = [100.0, 106.0, 100.0, 94.0, 93.0]
    closes = [100.0, 107.0, 100.0, 93.0, 93.0]
    # day 1: gap +6% (opens 106 over close 100); day 2: gap -6.5% (100 over 107); day 3: -6% (94 over 100)
    out = gap_study(_df(opens, closes), (2, 6), fee_bps=0, slippage_bps=0)
    assert _row(out, 6, "up")["events"] == 1
    assert _row(out, 6, "up")["mean_pct"] == pytest.approx((107 / 106 - 1) * 100, abs=1e-4)
    assert _row(out, 6, "down")["events"] == 2     # days 2 and 3
    assert _row(out, 2, "up")["events"] == 1 and _row(out, 2, "down")["events"] == 2
    down_outcomes = [(100 / 100 - 1) * 100, (93 / 94 - 1) * 100]
    assert _row(out, 6, "down")["mean_pct"] == pytest.approx(np.mean(down_outcomes), abs=1e-4)
    assert _row(out, 6, "down")["worst_pct"] == pytest.approx(min(down_outcomes), abs=1e-4)
    assert _row(out, 6, "down")["median_pct"] == pytest.approx(np.median(down_outcomes), abs=1e-4)
    assert _row(out, 6, "down")["positive_pct"] == 0.0


def test_b_confidence_interval_is_mean_plus_minus_normal_95_percent():
    out = gap_study(_event_days(5), (2,), fee_bps=0, slippage_bps=0)
    row = _row(out, 2, "down")
    assert row["events"] == 5 and row["mean_ci95_pct"] == [row["mean_pct"], row["mean_pct"]]   # sd = 0
    opens = [100.0, 95.0, 100.0, 95.0, 100.0, 95.0]
    closes = [100.0, 95.0, 100.0, 95.0 * 1.04, 100.0, 95.0 * 0.98]
    out = gap_study(_df(opens, closes), (2,), fee_bps=0, slippage_bps=0)
    vals = np.array([0.0, 4.0, -2.0])
    half = 1.96 * vals.std(ddof=1) / np.sqrt(3)
    assert _row(out, 2, "down")["mean_ci95_pct"] == pytest.approx([vals.mean() - half, vals.mean() + half], abs=1e-3)


# c) small sample
def test_c_sample_warning_below_thirty_events():
    assert _row(gap_study(_event_days(29), (2,), fee_bps=0, slippage_bps=0), 2, "down")["sample_warning"] is True
    out = gap_study(_event_days(30), (2,), fee_bps=0, slippage_bps=0)
    assert _row(out, 2, "down")["events"] == 30 and _row(out, 2, "down")["sample_warning"] is False
    assert _row(out, 2, "up")["sample_warning"] is True       # 0 events: small sample


# d) no look-ahead
def _noisy(n=120, seed=3):
    rng = np.random.default_rng(seed)
    close = 100 * np.cumprod(1 + rng.normal(0, 0.02, n))
    opens = np.empty(n)
    opens[0] = close[0]
    opens[1:] = close[:-1] * (1 + rng.normal(0, 0.035, n - 1))
    return _df(opens, close)


def test_d_truncating_the_data_only_cuts_the_end_of_the_events():
    data = _noisy()
    full = gap_study(data, (2, 4, 6), fee_bps=FEE, slippage_bps=SLIP)["events"]
    assert len(full) > 10
    for k in range(2, len(data) + 1):
        part = gap_study(data.iloc[:k], (2, 4, 6), fee_bps=FEE, slippage_bps=SLIP)["events"]
        assert part == full[:len(part)]
        assert [e["date"] for e in part] == [e["date"] for e in full if e["date"] <= str(data.index[k - 1].date())]


def test_d_changing_the_data_after_t_does_not_change_the_event_in_t():
    data = _noisy()
    full = gap_study(data, (2, 4, 6), fee_bps=FEE, slippage_bps=SLIP)["events"]
    for event in full[:8]:
        t = data.index.get_loc(pd.Timestamp(event["date"]))
        changed = data.copy()
        changed.iloc[t + 1:, changed.columns.get_indexer(["open", "high", "low", "close"])] *= 3.7
        again = gap_study(changed, (2, 4, 6), fee_bps=FEE, slippage_bps=SLIP)["events"]
        assert next(e for e in again if e["date"] == event["date"]) == event


def test_d_truncation_holds_on_the_daily_mock_series():
    data = generate_mock_ohlcv("MOCK", "2y", "1d", seed=5)
    full = gap_study(data, (0.5, 1), fee_bps=FEE, slippage_bps=SLIP)["events"]
    for k in (50, 200, 400, len(data)):
        part = gap_study(data.iloc[:k], (0.5, 1), fee_bps=FEE, slippage_bps=SLIP)["events"]
        assert part == full[:len(part)]


# e) invalid thresholds and data
@pytest.mark.parametrize("thresholds", [(), (0,), (-1,), (100,), (2, 2), (float("nan"),), (True,), ("2",)])
def test_e_invalid_thresholds_are_rejected(thresholds):
    with pytest.raises(ValueError):
        gap_study(_flat_with(), thresholds, fee_bps=0, slippage_bps=0)


def test_e_days_with_invalid_open_are_skipped_and_invalid_close_is_an_error():
    data = _flat_with()
    data.iloc[5, data.columns.get_loc("open")] = np.nan          # the gap day loses its open
    out = gap_study(data, (2,), fee_bps=0, slippage_bps=0)
    assert out["events"] == [] and out["days"] == 8
    data = _flat_with()
    data.iloc[3, data.columns.get_loc("close")] = np.nan
    with pytest.raises(ValueError, match="close"):
        gap_study(data, (2,), fee_bps=0, slippage_bps=0)


def test_e_costs_are_required_by_name():
    with pytest.raises(TypeError):
        gap_study(_flat_with(), (2, 4, 6), 5, 5)


# e) API and site without a server: same result, no network
import json  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from strategy.quant_model import StrategyParams  # noqa: E402
from web import studies  # noqa: E402

GAP_URL = "/api/backtest/gap-study"
Q = {"symbol": "SPY", "period": "1y", "interval": "1d", "short_window": "10", "long_window": "30"}


def _dump(obj) -> str:
    return json.dumps(obj, sort_keys=True, allow_nan=False)


def _api(params):
    import main

    with TestClient(main.app) as client:
        return client.get(GAP_URL, params=params)


@pytest.mark.parametrize("extra", [{"symbols": "SPY,QQQ"}, {"symbols": "SPY"}, {}, {"symbols": "SPY,QQQ", "fee_bps": "9",
                                                                                      "slippage_bps": "5"}])
def test_e_api_and_static_site_give_the_same_json(extra):
    q = {**Q, **extra}
    r = _api(q)
    assert r.status_code == 200, r.text
    texts = {s.upper(): None for s in studies.gap_symbols(q)}
    mine = studies.gap_study(q, texts)
    assert _dump(r.json()) == _dump(mine)
    body = r.json()
    assert body["thresholds"] == [2, 4, 6] and body["interval"] == "1d" and body["period"] == "1y"
    assert [row["symbol"] for row in body["rows"]] == studies.gap_symbols(q)
    assert body["failed_count"] == 0 and body["mock_count"] == len(body["rows"])
    assert body["pooled"] is not None and body["pooled"]["days"] == sum(row["days"] for row in body["rows"])
    assert body["fee_bps"] == float(extra.get("fee_bps", 5)) and body["slippage_bps"] == float(extra.get("slippage_bps", 0))


def test_e_without_symbols_the_backtest_symbol_is_used():
    assert studies.gap_symbols(Q) == ["SPY"]
    assert studies.gap_symbols({**Q, "symbols": "spy, qqq"}) == ["SPY", "QQQ"]
    assert studies.gap_symbols({**Q, "symbols": ""}) == ["SPY"]


def test_e_a_single_row_equals_gap_study_on_the_same_data():
    from utils.data_fetcher import generate_mock_ohlcv

    body = _api({**Q, "symbols": "SPY"}).json()
    data = generate_mock_ohlcv("SPY", "1y", "1d")
    direct = gap_study(data, (2, 4, 6), fee_bps=5.0, slippage_bps=0.0)
    row = body["rows"][0]
    assert {k: row[k] for k in ("days", "start", "end", "baseline", "rows", "events")} == \
        {k: direct[k] for k in ("days", "start", "end", "baseline", "rows", "events")}


@pytest.mark.parametrize("interval", ["5m", "1h"])
def test_e_intraday_candles_are_a_422_with_the_same_text_on_api_and_site(interval):
    q = {**Q, "interval": interval, "period": "5d", "symbols": "SPY"}
    r = _api(q)
    assert r.status_code == 422
    with pytest.raises(ValueError) as site:
        studies.gap_study(q, None)
    with pytest.raises(ValueError) as site_symbols:
        studies.gap_symbols(q)
    assert r.json()["detail"] == str(site.value) == str(site_symbols.value)
    assert "The gap study only applies to daily candles (interval=1d)" in str(site.value)
    assert interval in str(site.value)


def test_e_default_interval_of_the_bot_is_five_minutes_so_the_study_answers_422_until_1d_is_chosen():
    r = _api({"symbol": "SPY", "symbols": "SPY"})
    assert r.status_code == 422 and "interval=1d" in r.json()["detail"]


@pytest.mark.parametrize("extra, text", [
    ({"symbols": "SPY,SPY"}, "repetitions"),
    ({"symbols": "SPY,,QQQ"}, "empty entries"),
    ({"symbols": "A,B,C,D,E,F,G"}, "at most 6"),
    ({"dataset": "a" * 64}, "dataset does not apply with several symbols"),
    ({"symbols": "SPY", "dataset": "a" * 64}, "dataset does not apply with several symbols"),
])
def test_e_bad_options_are_422_with_the_same_text(extra, text):
    q = {**Q, **extra}
    r = _api(q)
    assert r.status_code == 422 and text in r.json()["detail"]
    with pytest.raises(ValueError) as site:
        studies.gap_study(q, None)
    assert r.json()["detail"] == str(site.value)


def test_e_thresholds_are_fixed_and_not_an_option():
    r = _api({**Q, "symbols": "SPY", "levels": "1,2"})
    assert r.status_code == 200 and r.json()["thresholds"] == [2, 4, 6]


def _frames_loader(frames):
    def load(symbol):
        if symbol not in frames:
            raise ValueError("data not available")
        data, source = frames[symbol]
        return data, 365, source
    return load


def test_e_pooled_leaves_out_mock_series_when_there_is_real_data_and_failures_do_not_stop_the_others():
    real = _flat_with()
    mock = _event_days(5)
    load = _frames_loader({"AAA": (real, "yahoo"), "BBB": (mock, "mock")})
    out = studies.run_gap_study(StrategyParams(fee_bps=0, slippage_bps=0), {"symbols": ("AAA", "BBB", "CCC")}, load)
    assert [r["symbol"] for r in out["rows"]] == ["AAA", "BBB", "CCC"]
    assert out["failed_count"] == 1 and out["mock_count"] == 1
    assert out["rows"][2]["error"] == "data not available" and out["rows"][2]["rows"] is None
    assert out["rows"][1]["data_warning"] is True and out["rows"][0]["data_warning"] is False
    assert out["pooled"]["days"] == out["rows"][0]["days"]                 # only AAA (real data)
    assert out["pooled"]["mock_excluded"] == 1
    direct = gap_study(real, (2, 4, 6), fee_bps=0, slippage_bps=0)
    assert out["pooled"]["rows"] == direct["rows"] and out["pooled"]["baseline"] == direct["baseline"]


def test_e_pooled_uses_all_rows_when_all_are_mock_and_is_null_when_all_fail():
    a, b = _flat_with(), _event_days(4)
    out = studies.run_gap_study(StrategyParams(fee_bps=0, slippage_bps=0), {"symbols": ("AAA", "BBB")},
                                _frames_loader({"AAA": (a, "mock"), "BBB": (b, "mock")}))
    assert out["pooled"]["days"] == 9 + 8 and out["pooled"]["mock_excluded"] == 0
    from strategy.research import gap_pool
    assert out["pooled"]["rows"] == gap_pool([a, b], (2, 4, 6), fee_bps=0, slippage_bps=0)["rows"]
    none = studies.run_gap_study(StrategyParams(), {"symbols": ("ZZZ",)}, _frames_loader({}))
    assert none["pooled"] is None and none["failed_count"] == 1


def test_e_gap_study_is_in_the_built_static_site(tmp_path):
    import subprocess
    import sys

    from tools import build_static_site

    out = tmp_path / "_site"
    assert build_static_site.main(["--out", str(out)]) == 0
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); sys.modules['config'] = None\n"
        "from web import studies\n"
        "q = {'symbol': 'SPY', 'period': '1y', 'interval': '1d'}\n"
        "g = studies.gap_study({**q, 'symbols': 'SPY,QQQ'}, {'SPY': None, 'QQQ': None})\n"
        "assert [r['symbol'] for r in g['rows']] == ['SPY', 'QQQ'] and g['pooled'] is not None, g\n"
        "assert studies.gap_symbols(q) == ['SPY']\n"
        "print('ok')\n"
    )
    work = tmp_path / "empty"
    work.mkdir()
    r = subprocess.run([sys.executable, "-I", "-c", code, str(out / "py")], cwd=work, capture_output=True,
                       text=True, timeout=180)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr[-2000:]
