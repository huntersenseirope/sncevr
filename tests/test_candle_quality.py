"""
Candle quality in the bot.

`utils.candle_checks.validate_ohlcv` on every download of the cycle: the result goes in
/api/status["data"]["quality"] and in /api/data-health["quality"]. Orders are suspended only with
DATA_QUALITY_BLOCK=true (off by default) and only for errors (prices ≤ 0 or non-numeric,
high < low); gaps and zero volume stay warnings.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from config import Settings
from core.engine import TradingEngine
from utils.candle_checks import validate_ohlcv
from utils.data_fetcher import DataInfo, generate_mock_ohlcv


class _Reveal:
    last_source_used = "mock"

    def __init__(self, full, k):
        self.full, self.k = full, k

    def pin(self, *a):
        pass

    def now(self):
        return self.full.index[self.k - 1] + pd.Timedelta(minutes=30)

    def get_ohlcv_with_info(self, symbol, period, interval):
        df = self.full.iloc[: self.k].copy()
        fetched = (self.now() - pd.Timestamp(0)).total_seconds()
        return df, DataInfo(symbol=symbol, interval=interval, requested_source="mock", source="mock",
                            rows=len(df), last_bar=df.index[-1].isoformat(), fetched_at=fetched)


K = 200          # downloaded candles; the signal (20/50 cross) uses the last 50 closed ones


def _engine(monkeypatch, full, block=False, symbol="BTC-USD", signals=None, interval="1h", **extra):
    cfg = replace(Settings(), data_source="mock", symbol=symbol, data_interval=interval, data_period="60d",
                  broker="paper", state_db_path="", data_quality_block=block, **extra)
    fetcher = _Reveal(full, K)
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    seq = list(signals or [1])
    monkeypatch.setattr(eng.strategy, "latest_signal", lambda data: {
        "timestamp": data.index[-1].isoformat(), "close": float(data["close"].iloc[-1]),
        "signal": seq[min(eng.cycles, len(seq) - 1)], "action": "HOLD"})
    return eng, fetcher


def _broken(at=K - 5):
    """Series with high < low on candle `at` (by default recent: inside the last 50 closed)."""
    full = generate_mock_ohlcv("BTC-USD", "60d", "1h").copy()
    full.iloc[at, full.columns.get_loc("high")] = full["low"].iloc[at] - 1.0
    return full


def _recent_gap(at=K - 2, full=None):
    """Series without candle `at`: with k = K the gap comes one hour before the last downloaded candle."""
    full = generate_mock_ohlcv("BTC-USD", "60d", "1h") if full is None else full
    return full.drop(full.index[at]).copy()


def test_quality_in_status_and_off_by_default(monkeypatch):
    eng, _ = _engine(monkeypatch, generate_mock_ohlcv("BTC-USD", "60d", "1h"))
    assert eng.cfg.data_quality_block is False
    eng.run_cycle()
    q = eng.status()["data"]["quality"]
    assert q["ok"] is True and q["market"] == "crypto" and q["interval"] == "1h" and q["block"] is False
    # block window: the signal's 50 closed candles plus the cycle-price bar
    assert q["window"]["bars"] == 51 and q["window"]["ok"] is True and q["window"]["errors"] == []
    # calendar, gaps of the last hour, block reasons
    assert q["calendar"] == {"name": "24/7", "label": "Crypto 24/7", "holidays_through": None}
    assert q["window"]["recent_gaps"]["gaps"] == 0 and q["window"]["recent_gaps"]["window_minutes"] == 60
    assert q["block_reasons"] == [] and q["blocked_since"] is None


def test_bad_candles_are_reported_but_do_not_block_by_default(monkeypatch):
    eng, _ = _engine(monkeypatch, _broken())
    sig = eng.run_cycle()
    assert sig["action"] == "BUY" and sig["orders_blocked"] is None
    q = eng.status()["data"]["quality"]
    assert q["ok"] is False and q["high_below_low"] == 1 and q["block"] is False
    assert eng.status()["data"]["orders_blocked"] is None


def test_recent_bad_candle_blocks_the_buy(monkeypatch):
    eng, _ = _engine(monkeypatch, _broken(), block=True)
    sig = eng.run_cycle()
    assert sig["action"] == "HOLD" and sig["order"] is None
    assert "invalid candles" in sig["orders_blocked"] and "high < low" in sig["orders_blocked"]
    st = eng.status()["data"]
    assert st["quality"]["block"] is True and "invalid candles" in st["orders_blocked"]
    assert st["quality"]["window"]["ok"] is False


def test_old_bad_candle_does_not_block_but_is_reported(monkeypatch, caplog):
    eng, _ = _engine(monkeypatch, _broken(at=30), block=True)
    caplog.set_level("WARNING")
    sig = eng.run_cycle()
    assert sig["action"] == "BUY" and sig["orders_blocked"] is None
    q = eng.status()["data"]["quality"]
    assert q["ok"] is False and q["high_below_low"] == 1          # information on the whole series
    assert q["window"]["ok"] is True                               # but not in the signal's candles
    assert "high < low" in caplog.text                             # the notice in the logs stays


def test_bad_price_bar_blocks(monkeypatch):
    """The cycle-price bar (forming) is in the block window."""
    eng, _ = _engine(monkeypatch, _broken(at=K - 1), block=True)
    sig = eng.run_cycle()
    assert sig["action"] == "HOLD" and "invalid candles" in sig["orders_blocked"]


def test_exits_pass_with_the_block_on(monkeypatch):
    """Choice: with the block on, new BUYs are suspended, exits (SELL, stops) pass."""
    full = _broken(at=K + 2)                     # broken only after the BUY
    eng, fetcher = _engine(monkeypatch, full, block=True, signals=[1, 0])
    assert eng.run_cycle()["action"] == "BUY"
    fetcher.k += 3
    sig = eng.run_cycle()
    assert sig["signal"] == 0 and "invalid candles" in sig["orders_blocked"]
    assert sig["action"] == "SELL" and eng.broker.get_position("BTC-USD") == 0


def test_risk_stop_passes_with_the_block_on(monkeypatch):
    full = _broken(at=K + 2)
    cfg = replace(Settings(), data_source="mock", symbol="BTC-USD", data_interval="1h", data_period="60d",
                  broker="paper", state_db_path="", data_quality_block=True, risk_stop_loss_pct=0.0001,
                  slippage_bps=50.0)
    fetcher = _Reveal(full, K)
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    monkeypatch.setattr(eng.strategy, "latest_signal", lambda data: {
        "timestamp": data.index[-1].isoformat(), "close": float(data["close"].iloc[-1]), "signal": 1,
        "action": "HOLD"})
    assert eng.run_cycle()["action"] == "BUY"
    fetcher.k += 3
    sig = eng.run_cycle()
    assert "invalid candles" in sig["orders_blocked"]
    assert sig["action"] == "SELL" and sig["order"]["reason"] == "risk_stop_loss"


def test_block_on_with_clean_candles_changes_nothing(monkeypatch):
    eng, _ = _engine(monkeypatch, generate_mock_ohlcv("BTC-USD", "60d", "1h"), block=True)
    assert eng.run_cycle()["action"] == "BUY"


def test_old_gaps_and_warnings_never_block(monkeypatch):
    """Stale warnings (gap outside the last hour, zero volume) or with the block off: no block."""
    full = generate_mock_ohlcv("BTC-USD", "60d", "1h").copy()
    full.iloc[K - 5, full.columns.get_loc("volume")] = 0
    full = full.drop(full.index[K - 10])
    eng, _ = _engine(monkeypatch, full, block=True)
    assert eng.run_cycle()["action"] == "BUY"
    q = eng.status()["data"]["quality"]
    assert q["ok"] is True and q["gaps"] == 1 and q["zero_volume"] == 1
    assert q["window"]["recent_gaps"]["gaps"] == 0 and q["block_reasons"] == [] and q["blocked_since"] is None
    # recent gap but block off: only the warning, with the counts in window.recent_gaps
    eng, _ = _engine(monkeypatch, _recent_gap(), block=False)
    sig = eng.run_cycle()
    assert sig["action"] == "BUY" and sig["orders_blocked"] is None
    q = eng.status()["data"]["quality"]
    assert q["window"]["recent_gaps"]["gaps"] == 1 and q["block_reasons"] == [] and q["blocked_since"] is None


def test_check_failure_does_not_stop_the_cycle(monkeypatch):
    import core.engine as ce

    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(ce, "validate_ohlcv", boom)
    eng, _ = _engine(monkeypatch, generate_mock_ohlcv("BTC-USD", "60d", "1h"), block=True)
    assert eng.run_cycle()["action"] == "BUY"
    q = eng.status()["data"]["quality"]
    # empty quality dictionary with ok None, plus error, block and window
    from utils.candle_checks import REPORT_KEYS
    assert set(REPORT_KEYS) <= set(q) and q["ok"] is None and "RuntimeError" in q["error"]
    assert q["block"] is True and q["window"]["ok"] is None


@pytest.mark.parametrize("raw,expected", [("", False), ("false", False), ("true", True), ("1", True)])
def test_setting_from_env(monkeypatch, raw, expected):
    monkeypatch.setenv("DATA_QUALITY_BLOCK", raw)
    assert Settings().data_quality_block is expected


def test_data_health_reports_quality():
    from fastapi.testclient import TestClient

    import main

    with TestClient(main.app) as client:
        body = client.get("/api/data-health").json()
        assert body["quality"]["bars"] > 0 and "block" in body["quality"]


# gap rules per market
def _series(index, **cols):
    n = len(index)
    base = {"open": np.full(n, 10.0), "high": np.full(n, 11.0), "low": np.full(n, 9.0),
            "close": np.full(n, 10.0), "volume": np.full(n, 100.0)}
    base.update(cols)
    return pd.DataFrame(base, index=pd.DatetimeIndex(index))


def test_stocks_daily_weekend_is_not_a_gap():
    idx = pd.bdate_range("2024-01-01", periods=30)       # Monday-Friday
    assert validate_ohlcv(_series(idx), "1d", "stocks")["gaps"] == 0
    assert validate_ohlcv(_series(idx), "1d", "crypto")["gaps"] > 0


def test_stocks_intraday_night_is_not_a_gap_but_a_hole_in_the_session_is():
    day1 = pd.date_range("2024-01-02 14:30", "2024-01-02 20:30", freq="1h")
    day2 = pd.date_range("2024-01-03 14:30", "2024-01-03 20:30", freq="1h")
    idx = day1.append(day2)
    assert validate_ohlcv(_series(idx), "1h", "stocks")["gaps"] == 0
    assert validate_ohlcv(_series(idx.delete(3)), "1h", "stocks")["gaps"] == 1


def test_forex_weekend_is_not_a_gap():
    idx = pd.date_range("2024-01-05 18:00", "2024-01-05 21:00", freq="1h").append(
        pd.date_range("2024-01-07 22:00", "2024-01-08 02:00", freq="1h"))
    q = validate_ohlcv(_series(idx, volume=np.zeros(len(idx))), "1h", "forex")
    assert q["gaps"] == 0 and q["zero_volume"] is None and q["ok"] is True


def test_monthly_gaps_not_checked_and_bad_interval_rejected():
    idx = pd.date_range("2024-01-01", periods=5, freq="MS")
    assert validate_ohlcv(_series(idx), "1mo", "stocks")["gaps"] is None
    with pytest.raises(ValueError):
        validate_ohlcv(_series(idx), "1y", "stocks")


def test_timezone_aware_index_and_empty_data():
    idx = pd.date_range("2024-01-01", periods=10, freq="1h", tz="Europe/Rome")
    assert validate_ohlcv(_series(idx), "1h", "crypto")["gaps"] == 0
    empty = validate_ohlcv(_series(idx).iloc[:0], "1h", "crypto")
    assert empty["ok"] is True and empty["bars"] == 0


def test_does_not_modify_the_input():
    df = _series(pd.date_range("2024-01-01", periods=10, freq="1h"))
    before = df.copy()
    validate_ohlcv(df, "1h", "crypto")
    pd.testing.assert_frame_equal(df, before)


@pytest.mark.parametrize("n", [1, 2])
def test_messages_singular_and_plural(n):
    idx = pd.date_range("2024-01-01", periods=12, freq="1h")
    df = _series(idx)
    for i in range(n):
        df.iloc[2 + i, df.columns.get_loc("high")] = 1.0          # high < low
        df.iloc[5 + i, df.columns.get_loc("close")] = 0.0         # price ≤ 0
        df.iloc[8 + i, df.columns.get_loc("volume")] = 0.0
    df = df.drop(df.index[[10]] if n == 1 else df.index[[4, 10]])
    q = validate_ohlcv(df, "1h", "crypto")
    text = " | ".join(q["errors"] + q["warnings"])
    if n == 1:
        assert "1 candle with high < low" in text and "1 candle with prices" in text
        assert "1 candle with volume 0" in text and "1 gap in the series" in text
    else:
        assert "2 candles with high < low" in text and "2 candles with prices" in text
        assert "2 candles with volume 0" in text and "2 gaps in the series" in text


# ------------------------------------------------------------- recent gaps
def test_recent_gap_blocks_new_buys_with_the_block_on(monkeypatch):
    eng, fetcher = _engine(monkeypatch, _recent_gap(), block=True)
    sig = eng.run_cycle()
    assert sig["action"] == "HOLD" and sig["order"] is None
    assert "gaps in the candles of the last hour (1, latest from" in sig["orders_blocked"]
    assert "no new BUY (DATA_QUALITY_BLOCK; exits go through)" in sig["orders_blocked"]
    assert eng.last_hard_block is None                       # it is not a real suspension (blocked_cycles)
    st = eng.status()["data"]
    assert st["quality"]["block_reasons"] == ["recent_gaps"]
    # ISO in UTC with «+00:00», like evaluated_at
    assert st["quality"]["blocked_since"] == fetcher.now().tz_localize("UTC").isoformat()
    assert "gaps in the candles of the last hour" in st["orders_blocked"]


def test_exits_pass_with_a_recent_gap(monkeypatch):
    eng, fetcher = _engine(monkeypatch, _recent_gap(at=K + 1), block=True, signals=[1, 0])
    assert eng.run_cycle()["action"] == "BUY"
    fetcher.k += 3
    sig = eng.run_cycle()
    assert "gaps in the candles of the last hour" in sig["orders_blocked"]
    assert sig["action"] == "SELL" and eng.broker.get_position("BTC-USD") == 0


def test_risk_stop_passes_with_a_recent_gap(monkeypatch):
    cfg = replace(Settings(), data_source="mock", symbol="BTC-USD", data_interval="1h", data_period="60d",
                  broker="paper", state_db_path="", data_quality_block=True, risk_stop_loss_pct=0.0001,
                  slippage_bps=50.0)
    fetcher = _Reveal(_recent_gap(at=K + 1), K)
    eng = TradingEngine(cfg, fetcher=fetcher, clock=fetcher.now)
    monkeypatch.setattr(eng.strategy, "latest_signal", lambda data: {
        "timestamp": data.index[-1].isoformat(), "close": float(data["close"].iloc[-1]), "signal": 1,
        "action": "HOLD"})
    assert eng.run_cycle()["action"] == "BUY"
    fetcher.k += 3
    sig = eng.run_cycle()
    assert "gaps in the candles of the last hour" in sig["orders_blocked"]
    assert sig["action"] == "SELL" and sig["order"]["reason"] == "risk_stop_loss"


def test_errors_and_recent_gaps_give_two_reasons(monkeypatch):
    eng, _ = _engine(monkeypatch, _recent_gap(full=_broken()), block=True)
    sig = eng.run_cycle()
    q = eng.status()["data"]["quality"]
    assert q["block_reasons"] == ["candle_errors", "recent_gaps"]
    assert "invalid candles" in sig["orders_blocked"] and "gaps in the candles" in sig["orders_blocked"]
    assert sig["action"] == "HOLD"


def test_block_log_warning_once_then_info_and_blocked_since(monkeypatch, caplog):
    eng, fetcher = _engine(monkeypatch, _recent_gap(), block=True)
    t0 = fetcher.now()
    caplog.set_level("INFO")
    eng.run_cycle()
    eng.clock = lambda: t0 + pd.Timedelta(hours=1)
    eng.run_cycle()
    hits = [r for r in caplog.records if "New BUYs suspended" in r.getMessage()]
    assert [r.levelname for r in hits] == ["WARNING", "INFO"]
    assert not [r for r in caplog.records if r.getMessage().startswith("Orders suspended")]
    assert eng.status()["data"]["quality"]["blocked_since"] == t0.tz_localize("UTC").isoformat()  # that of the first cycle
    fetcher.k += 3                                        # the gap leaves the last hour: unblock
    eng.clock = fetcher.now
    sig = eng.run_cycle()
    assert sig["orders_blocked"] is None and sig["action"] == "BUY"
    q = eng.status()["data"]["quality"]
    assert q["block_reasons"] == [] and q["blocked_since"] is None


def test_error_after_two_hours_then_every_two_hours(monkeypatch, caplog):
    eng, fetcher = _engine(monkeypatch, _recent_gap(), block=True)
    t0 = fetcher.now()
    caplog.set_level("INFO")
    alerts = []
    for minutes in (0, 60, 121, 180, 242, 300):
        eng.clock = lambda m=minutes: t0 + pd.Timedelta(minutes=m)
        caplog.clear()
        eng.run_cycle()
        errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        alerts.append(bool(errors))
        if errors:
            assert "new BUYs suspended for more than 2 hours because of candle quality: gaps in the candles" in errors[0]
            assert eng.quality_alert == errors[0].split(": ", 1)[1]
        else:
            assert eng.quality_alert is None
    assert alerts == [False, False, True, False, True, False]


def test_data_health_503_with_a_recent_gap_and_the_block_on(monkeypatch):
    from fastapi.testclient import TestClient

    import main
    from utils.data_fetcher import utc_now

    cfg = main.engine.cfg
    data = generate_mock_ohlcv(cfg.symbol, cfg.data_period, cfg.data_interval)
    data = data.drop(data.index[-2])
    info = DataInfo(symbol=cfg.symbol, interval=cfg.data_interval, requested_source="mock", source="mock",
                    rows=len(data), last_bar=data.index[-1].isoformat(),
                    fetched_at=(utc_now() - pd.Timestamp(0)).total_seconds())
    monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", lambda *a, **k: (data.copy(), info))
    with TestClient(main.app) as client:
        monkeypatch.setattr(main.engine, "cfg", replace(cfg, data_quality_block=False))
        off = client.get("/api/data-health")
        assert off.status_code == 200, off.json()
        assert off.json()["quality"]["block_reasons"] == []
        assert off.json()["quality"]["window"]["recent_gaps"]["gaps"] == 1
        monkeypatch.setattr(main.engine, "cfg", replace(cfg, data_quality_block=True))
        on = client.get("/api/data-health")
        body = on.json()
        assert on.status_code == 503 and body["ok"] is False
        assert "gaps in the candles of the last hour" in body["orders_blocked"]
        assert body["quality"]["block_reasons"] == ["recent_gaps"] and body["quality"]["blocked_since"]


# ------------------------------------------------------------- fixes after QA and review
def _quality_errors(caplog):
    return [r.getMessage() for r in caplog.records if r.levelname == "ERROR" and "candle quality" in r.getMessage()]


def test_no_quality_alert_while_another_block_is_on_and_the_wait_restarts(monkeypatch, caplog):
    """Market closed, stale data or other: the other suspension takes precedence and the warning wait restarts."""
    import core.engine as ce

    eng, fetcher = _engine(monkeypatch, _recent_gap(), block=True)
    t0 = fetcher.now()
    hard = {"on": False}
    real = ce._block_reason
    monkeypatch.setattr(ce, "_block_reason", lambda info, now=None: "stopped for test" if hard["on"] else real(info, now))
    caplog.set_level("INFO")
    for minutes, on, alert in ((0, False, False), (180, True, False), (240, False, False), (301, False, True)):
        hard["on"] = on
        eng.clock = lambda m=minutes: t0 + pd.Timedelta(minutes=m)
        caplog.clear()
        sig = eng.run_cycle()
        assert bool(_quality_errors(caplog)) is alert, minutes
        assert (eng.quality_alert is not None) is alert, minutes
        if on:
            assert "stopped for test" in sig["orders_blocked"]


def test_stale_data_three_hours_later_give_only_the_stale_block(monkeypatch, caplog):
    full = generate_mock_ohlcv("BTC-USD", "60d", "5m")
    eng, fetcher = _engine(monkeypatch, _recent_gap(full=full), block=True, interval="5m")
    t0 = fetcher.now()
    caplog.set_level("INFO")
    assert "gaps in the candles" in eng.run_cycle()["orders_blocked"]
    eng.clock = lambda: t0 + pd.Timedelta(hours=3)                 # stalled data: stale for the 5-minute candles
    caplog.clear()
    sig = eng.run_cycle()
    assert "stale data" in sig["orders_blocked"]
    assert _quality_errors(caplog) == [] and eng.quality_alert is None


def test_daily_alert_waits_two_candles(monkeypatch, caplog):
    full = generate_mock_ohlcv("BTC-USD", "2y", "1d")
    # daily: the window is the last pair, so the candle right before the last one is missing
    eng, fetcher = _engine(monkeypatch, _recent_gap(at=K - 1, full=full), block=True, interval="1d")
    t0 = fetcher.now()
    caplog.set_level("INFO")
    alerts = []
    for hours in (0, 3, 25, 49):
        eng.clock = lambda h=hours: t0 + pd.Timedelta(hours=h)
        caplog.clear()
        sig = eng.run_cycle()
        assert "gaps in the candles" in sig["orders_blocked"]
        alerts.append(_quality_errors(caplog))
    assert [bool(a) for a in alerts] == [False, False, False, True]
    assert "new BUYs suspended for more than 2 days because of candle quality" in alerts[-1][0]


def test_info_at_most_once_an_hour(monkeypatch, caplog):
    eng, fetcher = _engine(monkeypatch, _recent_gap(), block=True)
    t0 = fetcher.now()
    caplog.set_level("INFO")
    levels = []
    for minutes in (0, 10, 20, 70, 80):
        eng.clock = lambda m=minutes: t0 + pd.Timedelta(minutes=m)
        caplog.clear()
        eng.run_cycle()
        levels.append([r.levelname for r in caplog.records if "New BUYs suspended" in r.getMessage()])
    assert levels == [["WARNING"], [], [], ["INFO"], []]


def test_failed_check_is_not_reported_as_quality_back_to_normal(monkeypatch, caplog):
    import core.engine as ce

    eng, _ = _engine(monkeypatch, _recent_gap(), block=True)
    eng.run_cycle()
    assert eng.status()["data"]["quality"]["blocked_since"]

    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(ce, "validate_ohlcv", boom)
    caplog.set_level("INFO")
    caplog.clear()
    eng.run_cycle()
    text = caplog.text
    assert "failed" in text and "all good" not in text


def test_entry_after_new_cross_is_armed_by_a_zero_with_only_the_quality_block(monkeypatch):
    """ENTRY_AFTER_NEW_CROSS: the 0 arms the cross even with the quality block (it suspends only BUYs)."""
    eng, fetcher = _engine(monkeypatch, _recent_gap(), block=True, signals=[0, 1], entry_after_new_cross=True)
    sig = eng.run_cycle()
    assert sig["signal"] == 0 and "gaps in the candles" in sig["orders_blocked"] and eng.last_hard_block is None
    assert eng._await_cross is False
    fetcher.k += 3
    eng.clock = fetcher.now
    sig = eng.run_cycle()
    assert sig["signal"] == 1 and sig["action"] == "BUY", sig


def test_warning_once_when_data_go_past_the_holiday_tables(monkeypatch, caplog):
    idx = pd.date_range("2028-03-06 14:30", periods=80, freq="5min")
    data = _series(idx)
    eng, _ = _engine(monkeypatch, generate_mock_ohlcv("SPY", "60d", "5m"), symbol="SPY", interval="5m")
    caplog.set_level("INFO")
    eng.candle_quality(data)
    eng.candle_quality(data)
    hits = [r for r in caplog.records if "utils/market_calendar.py" in r.getMessage()]
    assert len(hits) == 1 and hits[0].levelname == "WARNING" and "2027" in hits[0].getMessage()
