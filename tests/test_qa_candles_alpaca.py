# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
QA (anomalous candle and Alpaca as a second source): edge cases not covered by the main files.
No network: fake server of `tests/test_alpaca_source.py`, candles built by hand.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import utils.data_fetcher as df_mod
from tests.test_alpaca_source import KEY_ID, NOW, SECRET, _bar, _page, clock, keys, server  # noqa: F401 (fixture)
from tests.test_suspicious_bars import SPIKE, _frame, _spiked, _wave
from utils.candle_checks import suspicious_bars, validate_ohlcv
from utils.data_fetcher import DataFetchError, MarketDataFetcher, fetch_alpaca

ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ Edge cases of the mask
@pytest.mark.parametrize("n", [0, 1, 5, 19, 20])
def test_series_not_longer_than_the_window_are_never_flagged(n):
    close = np.full(n, 100.0)
    if n:
        close[-1] = 150.0
    assert suspicious_bars(pd.DataFrame({"close": close})).tolist() == [False] * n


def test_first_flaggable_bar_is_the_21st_and_window_and_k_are_parameters():
    close = _wave(30)
    close[20] *= SPIKE
    assert suspicious_bars(_frame(close))[20]
    assert not suspicious_bars(_frame(close), window=25).any()                 # too few candles for window=25
    assert not suspicious_bars(_frame(close), k=10_000).any()                 # huge threshold
    assert not suspicious_bars(_frame(close), window=0).any()                 # invalid window: no mask


def test_nullable_and_object_dtypes_do_not_crash():
    # pandas 3 / Pyodide: Float64 with pd.NA and object columns with None must give False on the non-finite rows.
    close = _wave(60)
    close[40] *= SPIKE
    frame = _frame(close)
    for dtype in ("Float64", object):
        f = frame.copy()
        f["close"] = f["close"].astype(dtype)
        f.iloc[10, f.columns.get_loc("close")] = pd.NA if dtype == "Float64" else None
        mask = suspicious_bars(f)
        assert mask[40] and mask.sum() == 1 and not mask[10]


def test_a_non_finite_close_inside_the_window_hides_the_candles_that_follow():
    # Current behavior (documented): a NaN in the middle switches the check off for the next 20 candles.
    # After normalize_ohlcv the rows without a close do not exist, so it does not happen with downloaded data.
    close = _wave(80)
    close[30] = np.nan
    close[40] *= SPIKE
    assert not suspicious_bars(_frame(close))[40]
    close[70] *= SPIKE                                   # beyond the 20 candles after the NaN: flagged
    assert suspicious_bars(_frame(close))[70]


def test_downward_spike_is_flagged_as_well():
    close = _wave(60)
    close[40] /= SPIKE
    assert np.flatnonzero(suspicious_bars(_frame(close))).tolist() == [40]


def test_validate_with_a_timezone_aware_index_and_unsorted_rows():
    frame = _spiked()
    aware = frame.copy()
    aware.index = aware.index.tz_localize("UTC")
    out = validate_ohlcv(aware, "5m", "crypto")
    assert out["suspicious_bars"] == 1 and out["last_suspicious_bar"].startswith(frame.index[40].isoformat()[:19])
    shuffled = validate_ohlcv(frame.iloc[::-1], "5m", "crypto")      # decreasing index: no exception
    assert isinstance(shuffled["suspicious_bars"], (int, type(None)))


def test_validate_without_close_column_or_empty_frame_does_not_crash():
    empty = _frame(_wave(5)).iloc[:0]
    assert validate_ohlcv(empty, "5m", "crypto")["suspicious_bars"] in (0, None)


def test_the_check_never_changes_ok_or_errors():
    plain = validate_ohlcv(_frame(_wave(60)), "5m", "crypto")
    spiked = validate_ohlcv(_spiked(), "5m", "crypto")
    assert plain["ok"] is spiked["ok"] and plain["errors"] == spiked["errors"] == []
    assert plain["suspicious_bars"] == 0 and plain["last_suspicious_bar"] is None
    assert not any("anomal" in w for w in plain["warnings"]) and any("anomal" in w for w in spiked["warnings"])


def test_known_limit_a_true_overnight_gap_on_a_quiet_stock_is_flagged_once():
    # QA note (not a code error): the first 5m bar after a real opening gap (+1.5% on a calm stock) is
    # «anomalous» for the rule; the candle after is not. For such an opening that cycle's BUY is skipped.
    close = np.concatenate([_wave(40), 100.0 * 1.015 + 0.05 * np.sin(np.arange(40))])
    mask = suspicious_bars(_frame(close))
    assert np.flatnonzero(mask).tolist() == [40]


# ------------------------------------------------------------------ Dashboard
def test_dashboard_knows_the_suspicious_bar_block_reason():
    html = (ROOT / "templates" / "dashboard.html").read_text(encoding="utf-8")
    line = next(r for r in html.splitlines() if r.startswith("const BLOCK_REASONS"))
    assert "suspicious_bar" in line


# ------------------------------------------------------------------ Pages and errors
def test_429_on_the_second_page_waits_and_the_wait_restarts_per_page(server, clock):  # noqa: F811
    server.responses = [_page([_bar("2026-12-14 05:00")], "tok"), (429, {}, b""), (429, {}, b""),
                        _page([_bar("2026-12-15 05:00")])]
    data = fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    assert len(data) == 2 and clock.sleeps == [1.0, 2.0]
    assert server.calls[1]["params"]["page_token"] == "tok" == server.calls[3]["params"]["page_token"]


def test_429_always_on_the_second_page_is_a_declared_error_not_a_burst(server, clock):  # noqa: F811
    server.responses = [_page([_bar("2026-12-14 05:00")], "tok")] + [(429, {}, b"")] * 4
    with pytest.raises(DataFetchError, match="429"):
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    assert len(server.calls) == 5 and clock.sleeps == [1.0, 2.0, 4.0]


def test_empty_pages_with_and_without_token(server):  # noqa: F811
    server.responses = [_page([], "tok"), _page([_bar("2026-12-15 05:00")])]
    assert len(fetch_alpaca("SPY", "1mo", "1d", now=NOW)) == 1
    server.responses = [(200, {}, json.dumps({"bars": None, "next_page_token": None}).encode())]
    with pytest.raises(DataFetchError, match="no bar"):
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    server.responses = [(200, {}, b"{}")]
    with pytest.raises(DataFetchError, match="no bar"):
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)


def test_a_token_that_never_ends_stops_at_the_page_limit(server):  # noqa: F811
    server.always = _page([_bar("2026-12-15 05:00")], "same")
    with pytest.raises(DataFetchError, match="pages"):
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    assert len(server.calls) == df_mod.ALPACA_MAX_PAGES


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'{"bars": [{"t": "2026-12-15T05:00:00Z"}]}',
                                  b'{"bars": [{"t": "yesterday", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}',
                                  b'{"bars": [{"t": "2026-12-15T05:00:00Z", "o": 1, "h": 1, "l": 1, "c": "x", "v": 1}]}'])
def test_malformed_answers_are_declared_errors(server, body):  # noqa: F811
    server.always = (200, {}, body)
    with pytest.raises(DataFetchError):
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)


def test_network_errors_become_declared_errors_without_the_keys(server, caplog, monkeypatch):  # noqa: F811
    caplog.set_level(logging.DEBUG)

    def down(url, params, headers, timeout=30):
        raise TimeoutError(f"timed out {headers}")        # even if the message contained the headers

    monkeypatch.setattr(df_mod, "_alpaca_request", down)
    with pytest.raises(DataFetchError) as err:
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    assert KEY_ID not in str(err.value) and SECRET not in str(err.value) and "TimeoutError" in str(err.value)
    data, info = MarketDataFetcher(source="alpaca").get_ohlcv_with_info("SPY", "1mo", "1d", use_cache=False)
    assert info.source == "mock" and info.requested_source == "alpaca-iex" and info.fallback
    assert KEY_ID not in json.dumps(info.to_dict()) and SECRET not in caplog.text


def test_http_error_text_is_cut_and_keeps_no_headers(server):  # noqa: F811
    server.always = (500, {"APCA-API-SECRET-KEY": SECRET}, ("x" * 5000).encode())
    with pytest.raises(DataFetchError) as err:
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    assert len(str(err.value)) <= df_mod.ALPACA_ERROR_CHARS and SECRET not in str(err.value)


def test_intraday_index_is_naive_utc_and_one_day_range_starts_in_the_past(server):  # noqa: F811
    server.responses = [_page([_bar("2026-12-16 14:35"), _bar("2026-12-16 14:30")])]
    data = fetch_alpaca("SPY", "5d", "5m", now=NOW)
    assert data.index.tz is None and data.index.is_monotonic_increasing
    assert data.index[0] == pd.Timestamp("2026-12-16 14:30")
    assert list(data.columns) == ["open", "high", "low", "close", "volume"]
    assert pd.Timestamp(server.calls[0]["params"]["start"]).tz_localize(None) < NOW


def test_cache_keeps_alpaca_calls_down_and_clear_cache_reaches_the_server_again(server):  # noqa: F811
    server.always = _page([_bar("2026-12-15 05:00")])
    f = MarketDataFetcher(source="alpaca", cache_ttl_seconds=300)
    f.get_ohlcv_with_info("SPY", "1mo", "1d")
    f.get_ohlcv_with_info("SPY", "1mo", "1d")
    assert len(server.calls) == 1
    f.clear_cache()
    f.get_ohlcv_with_info("SPY", "1mo", "1d")
    assert len(server.calls) == 2


def test_settings_reject_blank_keys(monkeypatch):
    from config import Settings
    monkeypatch.setenv("DATA_SOURCE", "alpaca")
    monkeypatch.setenv("ALPACA_API_KEY_ID", "   ")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", SECRET)
    with pytest.raises(ValueError, match="ALPACA_API_KEY_ID"):
        Settings()
    monkeypatch.setenv("DATA_SOURCE", "yahoo")           # options off: the keys are not needed
    monkeypatch.setenv("DATA_FALLBACK", "yahoo")
    assert Settings().data_source == "yahoo"


@pytest.mark.parametrize("error", [ValueError, RuntimeError, KeyError])
def test_non_oserror_failures_become_a_fixed_declared_error_without_the_original_text(
        server, caplog, monkeypatch, error):  # noqa: F811
    # A key with a newline makes http.client raise ValueError quoting the header's value: the original
    # text must appear neither in the message, nor in the logs, nor in DataInfo.
    sentinel = "SENTINEL-NEWLINE-KEY\nzz"
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("ALPACA_API_KEY_ID", sentinel)

    def broken(url, params, headers, timeout=30):
        raise error(f"Invalid header value {headers!r}")

    monkeypatch.setattr(df_mod, "_alpaca_request", broken)
    with pytest.raises(DataFetchError) as err:
        fetch_alpaca("SPY", "1mo", "1d", now=NOW)
    assert "SENTINEL" not in str(err.value) and "SENTINEL" not in repr(err.value)
    assert err.value.__cause__ is None and err.value.__suppress_context__
    data, info = MarketDataFetcher(source="alpaca").get_ohlcv_with_info("SPY", "1mo", "1d", use_cache=False)
    assert info.fallback and "SENTINEL" not in json.dumps(info.to_dict()) and "SENTINEL" not in caplog.text
