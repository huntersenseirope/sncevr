# free signals: https://194-242-56-10.sslip.io/m/gh
"""
Lens in the API and in the site without a server.

`lens` (off, 1m, 5m, 15m, 30m, 1h) on GET /api/backtest and POST /api/jobs kind=backtest: finer candles that
decide only the ambiguous bars (stop and target in the same candle). Without `lens`, or with `lens=off`, the
response is the one from before (no new key). An unknown choice or a lens not finer than the
backtest's candles is a 422 with the same text in the site; a lens that cannot be used (without stop and
target, simulated data, failed or empty download) is a 200 with the reason in `assumptions.lens.reason` and the
cautious rule (stop). The fetcher is replaced with `monkeypatch`: no network calls.
"""

from __future__ import annotations

import pickle

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from strategy.quant_model import MovingAverageCrossover, StrategyParams
from tests.test_jobs import _Ctx, poll_done, post_job
from utils.data_fetcher import DataInfo, max_period
from web import job_worker, static_api
from web import jobs as jobs_mod
from web.jobs import JobManager
from web.report import (
    LENS_CHOICES,
    LENS_EMPTY_REASON,
    LENS_FETCH_REASON,
    LENS_INCOMPLETE_REASON,
    LENS_MOCK_REASON,
    LENS_NO_AMBIGUITY_REASON,
    check_lens_request,
    dataset_sha256,
    run_engine,
)

CHOICE_TEXT = "lens must be one of ['off', '1m', '5m', '15m', '30m', '1h'], received {received!r}"
FINER_TEXT = "lens={lens} is not finer than the backtest candles ({interval}): choose shorter candles"
STOPS = {"stop_loss_pct": "5", "take_profit_pct": "5"}
LEVELS = {"stop_loss_pct": 5.0, "take_profit_pct": 5.0, "trailing_pct": None}

# Constructed daily candles (like tests/test_exits.py): with SMA 1/2 the signal is close_t > close_{t-1}.
# Signal at bar 2, entry at the open of bar 3 (100), bar 4 to be replaced in the cases below.
#          open   high   low   close
BASE = [(100.0, 101.0, 99.0, 100.0),
        (100.0, 101.0, 99.0, 100.0),
        (100.0, 101.0, 99.0, 101.0),
        (100.0, 102.0, 99.0, 101.5),
        (101.5, 102.0, 100.0, 101.0),
        (100.0, 100.5, 99.5, 100.0),
        (100.0, 100.5, 99.5, 100.0),
        (100.0, 100.5, 99.5, 100.0)]
DAY = pd.Timestamp("2024-01-05")                    # date of bar 4
STOP_TOUCHED = (101.0, 102.0, 94.0, 96.0)           # only the stop (95): exit at 95
GAP_BELOW = (93.0, 96.0, 92.0, 95.0)                # opens below the stop: exit at the open (93)
AMBIGUOUS = (101.0, 106.0, 94.0, 100.0)             # touches stop (95) and target (105)
TARGET_FIRST = [(840, 103, 100), (845, 106, 101), (850, 102, 94)]   # minutes from midnight: 14:00, 14:05, 14:10
QUERY = {"symbol": "SPY", "period": "1mo", "interval": "1d", "short_window": "1", "long_window": "2",
         "fee_bps": "0", "slippage_bps": "0", "initial_capital": "10000", "position_size_pct": "100"}


def _daily(bar4=None) -> pd.DataFrame:
    rows = [list(r) for r in BASE]
    if bar4 is not None:
        rows[4] = list(bar4)
    frame = pd.DataFrame(rows, columns=["open", "high", "low", "close"],
                         index=pd.date_range("2024-01-01", periods=len(rows), freq="D"))
    frame["volume"] = 1000.0
    return frame


def _lens_frame(rows) -> pd.DataFrame:
    idx = pd.DatetimeIndex([DAY + pd.Timedelta(minutes=r[0]) for r in rows])
    frame = pd.DataFrame({"high": [float(r[1]) for r in rows], "low": [float(r[2]) for r in rows]}, index=idx)
    frame["open"], frame["close"], frame["volume"] = frame["low"], frame["high"], 10.0
    return frame[["open", "high", "low", "close", "volume"]]


class _Fetcher:
    """Test `get_ohlcv_with_info`: backtest and lens candles by interval, with the calls."""

    def __init__(self, daily: pd.DataFrame, lens: pd.DataFrame | None = None, lens_source: str = "yahoo",
                 requested: str = "yahoo", error: Exception | None = None) -> None:
        self.daily, self.lens, self.lens_source, self.requested, self.error = daily, lens, lens_source, requested, error
        self.calls: list[tuple] = []

    def __call__(self, symbol, period="2y", interval="1d", use_cache=True):
        self.calls.append((symbol, period, interval))
        if interval == "1d":
            frame, source = self.daily, "yahoo"
        else:
            if self.error is not None:
                raise self.error
            frame = self.lens if self.lens is not None else _lens_frame([])
            source = self.lens_source
        info = DataInfo(symbol=symbol.upper(), interval=interval, requested_source=self.requested, source=source,
                        rows=len(frame), last_bar=None, fetched_at=0.0)
        return frame.copy(), info

    def lens_calls(self) -> list[tuple]:
        return [c for c in self.calls if c[2] != "1d"]


@pytest.fixture
def fetch(monkeypatch):
    import main

    def install(**kwargs) -> _Fetcher:
        stub = _Fetcher(**kwargs)
        monkeypatch.setattr(main.engine.fetcher, "get_ohlcv_with_info", stub)
        return stub
    return install


@pytest.fixture
def jobs_thread(monkeypatch):
    """main.jobs replaced by a `thread` manager with the same slot as the studies (like `api_jobs` of test_jobs)."""
    import main

    mgr = JobManager(runner="thread", gate=main._STUDY_GATE, poll_seconds=0.02)
    monkeypatch.setattr(main, "jobs", mgr)
    yield mgr
    mgr.shutdown()
    assert not main._STUDY_GATE.locked()


def _get(params: dict):
    import main

    with TestClient(main.app) as client:
        return client.get("/api/backtest", params=params)


def _exit(body: dict) -> tuple:
    trip = body["round_trips"][0]
    return trip["exit_reason"], trip["exit_price"]


def _without_lens(body: dict) -> dict:
    out = {**body, "assumptions": {k: v for k, v in body["assumptions"].items() if k != "lens"}}
    return out


# ------------------------------------------------------- 1. Without lens: response as before
@pytest.mark.parametrize("engine", ["vectorized", "events"])
def test_without_lens_or_with_off_nothing_changes(engine):
    q = {"symbol": "SPY", "period": "1y", "short_window": "10", "long_window": "30", "engine": engine, **STOPS}
    plain = _get(q)
    off = _get({**q, "lens": "off"})
    assert plain.status_code == 200 and off.status_code == 200
    body = plain.json()
    assert off.json() == body
    assert "lens" not in body["assumptions"] and "lens" not in body["metrics"]
    assert static_api.backtest(q, None) == body
    assert static_api.backtest({**q, "lens": "off"}, None) == body


# ------------------------------------------------------- 2. Unknown choice or lens not finer: 422
BAD = [({"lens": "2m"}, CHOICE_TEXT.format(received="2m")),
       ({"lens": "1d"}, CHOICE_TEXT.format(received="1d")),
       ({"lens": "OFF"}, CHOICE_TEXT.format(received="OFF")),
       ({"lens": ""}, CHOICE_TEXT.format(received="")),
       ({"lens": " 5m"}, CHOICE_TEXT.format(received=" 5m")),
       ({"lens": "5m "}, CHOICE_TEXT.format(received="5m ")),
       ({"lens": "1h", "interval": "1h", "period": "1mo"}, FINER_TEXT.format(lens="1h", interval="1h")),
       ({"lens": "1h", "interval": "60m", "period": "1mo"}, FINER_TEXT.format(lens="1h", interval="60m")),
       ({"lens": "5m", "interval": "5m", "period": "5d"}, FINER_TEXT.format(lens="5m", interval="5m")),
       ({"lens": "30m", "interval": "15m", "period": "5d"}, FINER_TEXT.format(lens="30m", interval="15m"))]


@pytest.mark.parametrize(("extra", "detail"), BAD)
def test_bad_lens_is_422_with_the_same_text_in_the_site_and_no_download(extra, detail, fetch, jobs_thread):
    import main

    stub = fetch(daily=_daily())
    q = {**QUERY, **STOPS, **extra}
    r = _get(q)
    assert r.status_code == 422 and r.json()["detail"] == detail
    assert stub.calls == []                                   # check before loading the data
    with pytest.raises(ValueError) as exc:
        static_api.backtest(q, None)
    assert str(exc.value) == detail
    with TestClient(main.app) as client:
        job = post_job(client, "backtest", q)
    assert job.status_code == 422 and job.json()["detail"] == detail
    assert main.jobs.stats()["queued"] == 0 and stub.calls == []


@pytest.mark.parametrize("extra", [{"short_window": "60", "long_window": "30"},     # parameters before the lens
                                   {"dataset": "abc"},                                # dataset before the lens
                                   {"sizer": "x"}, {"engine": "rocket"},              # lens before the engine
                                   {"period": "9y"}])
def test_error_order_with_a_bad_lens_is_the_same_in_the_site(extra, fetch):
    stub = fetch(daily=_daily())
    q = {**QUERY, **STOPS, "lens": "2m", **extra}
    r = _get(q)
    assert r.status_code == 422
    with pytest.raises(ValueError) as exc:
        static_api.backtest(q, None)
    assert str(exc.value) == r.json()["detail"] and stub.calls == []


def test_long_lens_is_echoed_with_repr_and_cut_at_40_characters():
    # In the API a lens over 10 characters is pydantic's 422 (max_length, like engine and sizer); the site
    # uses the choice's text with the received value cut to 40 characters, like engine and parse_flag.
    q = {**QUERY, **STOPS, "lens": "x" * 200}
    with pytest.raises(ValueError) as exc:
        static_api.backtest(q, None)
    assert str(exc.value) == CHOICE_TEXT.format(received="x" * 40 + "…")
    with pytest.raises(ValueError) as exc:
        check_lens_request("y" * 41, "1d", LEVELS)
    assert str(exc.value) == CHOICE_TEXT.format(received="y" * 40 + "…")
    with pytest.raises(ValueError) as exc:
        check_lens_request("z" * 40, "1d", LEVELS)
    assert str(exc.value) == CHOICE_TEXT.format(received="z" * 40)
    r = _get(q)
    assert r.status_code == 422 and r.json()["detail"][0]["type"] == "string_too_long"


def test_check_lens_request_rules():
    assert LENS_CHOICES == ("off", "1m", "5m", "15m", "30m", "1h")
    assert check_lens_request(None, "1d", LEVELS) == (None, None)
    assert check_lens_request("off", "1d", LEVELS) == (None, None)
    assert check_lens_request("5m", "1d", LEVELS) == ("5m", None)
    assert check_lens_request("1h", "1wk", LEVELS) == ("1h", None)
    assert check_lens_request("1m", "5m", LEVELS) == ("1m", None)
    trailing = {"stop_loss_pct": None, "take_profit_pct": 5.0, "trailing_pct": 3.0}
    assert check_lens_request("5m", "1d", trailing) == ("5m", None)
    for levels in ({"stop_loss_pct": 5.0, "take_profit_pct": None, "trailing_pct": 3.0},
                   {"stop_loss_pct": None, "take_profit_pct": 5.0, "trailing_pct": None},
                   {"stop_loss_pct": None, "take_profit_pct": None, "trailing_pct": None}):
        assert check_lens_request("5m", "1d", levels) == (None, LENS_NO_AMBIGUITY_REASON)
    # The choice is checked before the fineness, the fineness before the exits.
    with pytest.raises(ValueError, match="received '2m'"):
        check_lens_request("2m", "1d", {})
    with pytest.raises(ValueError, match="not finer"):
        check_lens_request("1h", "1h", {})


def test_max_period_is_what_the_source_gives_for_the_lens():
    assert max_period("2y", "5m") == "60d" and max_period("2y", "1h") == "2y" and max_period("1mo", "1m") == "7d"
    assert max_period("5d", "5m") == "5d" and max_period("10y", "1h") == "2y"


# ------------------------------------------------------- 3. No ambiguity possible: reason, no download
@pytest.mark.parametrize("levels", [{"stop_loss_pct": "5"}, {"take_profit_pct": "5"}, {}])
def test_lens_without_both_levels_downloads_nothing(levels, fetch):
    stub = fetch(daily=_daily(AMBIGUOUS), lens=_lens_frame(TARGET_FIRST))
    body = _get({**QUERY, **levels, "lens": "5m"}).json()
    lens = body["assumptions"]["lens"]
    assert lens == {"requested": "5m", "used": False, "reason": LENS_NO_AMBIGUITY_REASON, "interval": "5m",
                    "period": "1mo", "data_source": None, "rows": 0, "start": None, "end": None, "sha256": None}
    assert stub.lens_calls() == [] and "lens" not in body["metrics"]
    assert _without_lens(body) == _get({**QUERY, **levels}).json()


# 4. The four rules, with the two engines
@pytest.mark.parametrize("engine", ["vectorized", "events"])
@pytest.mark.parametrize(("bar4", "expected"), [(STOP_TOUCHED, ("stop_loss", 95.0)),
                                                (GAP_BELOW, ("stop_loss", 93.0)),
                                                (AMBIGUOUS, ("stop_loss", 95.0))])
def test_rules_without_a_lens_that_decides(bar4, expected, engine, fetch):
    fetch(daily=_daily(bar4))
    body = _get({**QUERY, **STOPS, "engine": engine}).json()
    assert _exit(body) == expected


@pytest.mark.parametrize("engine", ["vectorized", "events"])
def test_lens_with_target_first_takes_the_target(engine, fetch):
    lens = _lens_frame(TARGET_FIRST)
    stub = fetch(daily=_daily(AMBIGUOUS), lens=lens)
    body = _get({**QUERY, **STOPS, "engine": engine, "lens": "5m"}).json()
    assert _exit(body) == ("take_profit", 105.0)
    assert body["metrics"]["lens"] == {"used": True, "ambiguous_bars": 1, "resolved": 1, "unresolved": 0}
    expected_frame = lens[["high", "low"]]
    assert body["assumptions"]["lens"] == {
        "requested": "5m", "used": True, "reason": None, "interval": "5m", "period": "1mo", "data_source": "yahoo",
        "rows": 3, "start": "2024-01-05T14:00:00", "end": "2024-01-05T14:10:00",
        "sha256": dataset_sha256(expected_frame)}
    assert stub.lens_calls() == [("SPY", "1mo", "5m")]
    # The rest of the response describes the backtest's data, not the lens.
    assert body["assumptions"]["dataset_sha256"] == dataset_sha256(_daily(AMBIGUOUS))


def test_lens_period_is_clamped_to_what_the_source_gives(fetch):
    stub = fetch(daily=_daily(AMBIGUOUS), lens=_lens_frame(TARGET_FIRST))
    body = _get({**QUERY, **STOPS, "period": "2y", "lens": "5m"}).json()
    assert stub.lens_calls() == [("SPY", "60d", "5m")] and body["assumptions"]["lens"]["period"] == "60d"


def test_lens_with_a_timezone_is_read_in_utc_without_timezone(fetch):
    lens = _lens_frame(TARGET_FIRST)
    lens.index = lens.index.tz_localize("UTC").tz_convert("America/New_York")
    fetch(daily=_daily(AMBIGUOUS), lens=lens)
    body = _get({**QUERY, **STOPS, "lens": "5m"}).json()
    assert _exit(body) == ("take_profit", 105.0) and body["assumptions"]["lens"]["start"] == "2024-01-05T14:00:00"


# ------------------------------------------------------- 5. Lens not usable: reason and cautious rule
@pytest.mark.parametrize("engine", ["vectorized", "events"])
@pytest.mark.parametrize(("kwargs", "reason", "source"), [
    ({"lens_source": "mock", "requested": "mock"}, LENS_MOCK_REASON.format(lens="5m"), None),
    ({"lens_source": "mock", "requested": "yahoo"}, LENS_MOCK_REASON.format(lens="5m"), None),     # fallback
    ({"lens": _lens_frame([])}, LENS_EMPTY_REASON.format(lens="5m"), None),
    ({"error": RuntimeError("Yahoo does not respond " + "x" * 300)},
     LENS_FETCH_REASON.format(lens="5m", error=("RuntimeError: Yahoo does not respond " + "x" * 300)[:120]), None),
])
def test_unusable_lens_keeps_the_prudent_rule(kwargs, reason, source, engine, fetch):
    kwargs.setdefault("lens", _lens_frame(TARGET_FIRST))
    fetch(daily=_daily(AMBIGUOUS), **kwargs)
    r = _get({**QUERY, **STOPS, "engine": engine, "lens": "5m"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["assumptions"]["lens"] == {"requested": "5m", "used": False, "reason": reason, "interval": "5m",
                                           "period": "1mo", "data_source": source, "rows": 0, "start": None,
                                           "end": None, "sha256": None}
    assert _exit(body) == ("stop_loss", 95.0) and "lens" not in body["metrics"]
    assert _without_lens(body) == _get({**QUERY, **STOPS, "engine": engine}).json()


@pytest.mark.parametrize("engine", ["vectorized", "events"])
@pytest.mark.parametrize("lens", [
    _lens_frame(TARGET_FIRST).drop(columns=["high"]),                              # high is missing
    _lens_frame(TARGET_FIRST)[["open", "close", "volume"]],                         # high and low are missing
    _lens_frame(TARGET_FIRST).assign(low=["a", "b", "c"]),                          # low not numeric
])
def test_incomplete_lens_has_a_plain_reason_in_the_get_and_in_jobs(lens, engine, fetch, jobs_thread):
    import main

    fetch(daily=_daily(AMBIGUOUS), lens=lens)
    q = {**QUERY, **STOPS, "engine": engine, "lens": "5m"}
    body = _get(q).json()
    reason = LENS_INCOMPLETE_REASON.format(lens="5m")
    assert body["assumptions"]["lens"]["reason"] == reason and body["assumptions"]["lens"]["used"] is False
    assert "Error" not in reason and _exit(body) == ("stop_loss", 95.0)
    with TestClient(main.app) as client:
        st = poll_done(client, post_job(client, "backtest", q).json()["id"])
    assert st["status"] == "done" and st["result"] == body


def _with_index(index) -> pd.DataFrame:
    return _lens_frame(TARGET_FIRST).set_axis(pd.Index(index, dtype=object) if isinstance(index, list) else index)


_STAMPS = list(_lens_frame(TARGET_FIRST).index)
BAD_INDEXES = {
    "mixed": [_STAMPS[0], "abc", _STAMPS[2]],                                        # not sorted
    "mixed_time_zones": [_STAMPS[0].tz_localize("UTC"), _STAMPS[1], _STAMPS[2]],           # with and without a time zone
    "text": pd.Index(["a", "b", "c"]),                                              # not a date one
    "integers": pd.RangeIndex(3),
    "dates_as_text": pd.Index([str(s) for s in _STAMPS]),
    "nat": pd.DatetimeIndex([_STAMPS[0], pd.NaT, _STAMPS[2]]),                     # one missing date
    "nat_first": pd.DatetimeIndex([pd.NaT, _STAMPS[1], _STAMPS[2]]),
    "nat_with_time_zone": pd.DatetimeIndex([_STAMPS[0], pd.NaT, _STAMPS[2]]).tz_localize("Europe/Rome"),
    "all_nat": pd.DatetimeIndex([pd.NaT] * 3),
    "year_2500": pd.DatetimeIndex(np.array(["2500-01-01T09:30", "2500-01-01T09:35", "2500-01-01T09:40"],
                                           dtype="datetime64[s]")),                 # outside the nanoseconds
}


@pytest.mark.parametrize("engine", ["vectorized", "events"])
@pytest.mark.parametrize("name", sorted(BAD_INDEXES))
def test_lens_with_an_unreadable_index_is_200_with_the_plain_reason(name, engine, fetch, jobs_thread, monkeypatch):
    """Index of the lens candles that cannot be sorted or is not a date one: 200, reason and stop, GET and jobs."""
    import main

    fetch(daily=_daily(AMBIGUOUS), lens=_with_index(BAD_INDEXES[name]))
    q = {**QUERY, **STOPS, "engine": engine, "lens": "5m"}
    r = _get(q)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["assumptions"]["lens"] == {"requested": "5m", "used": False,
                                           "reason": LENS_INCOMPLETE_REASON.format(lens="5m"), "interval": "5m",
                                           "period": "1mo", "data_source": None, "rows": 0, "start": None,
                                           "end": None, "sha256": None}
    assert _exit(body) == ("stop_loss", 95.0) and "lens" not in body["metrics"]
    with TestClient(main.app) as client:
        st = poll_done(client, post_job(client, "backtest", q).json()["id"])
    assert st["status"] == "done" and st["result"] == body

    captured = {}                                   # runner process: the spec goes to the child via pickle

    def fake_submit(kind_, spec_):
        captured["spec"] = spec_
        return {k: None for k in jobs_mod.SUBMIT_KEYS}

    monkeypatch.setattr(main.jobs, "submit", fake_submit)
    with TestClient(main.app) as client:
        assert post_job(client, "backtest", q).status_code == 202
    spec_ = captured["spec"]
    args, kwargs = spec_.load(_Ctx())
    payload = pickle.loads(pickle.dumps({"func": spec_.func, "args": tuple(args), "kwargs": dict(kwargs),
                                         "what": spec_.what}, protocol=pickle.HIGHEST_PROTOCOL))
    reply = job_worker.execute(payload)
    assert reply["ok"], reply
    assert main._encode_result(reply["result"]) == main._encode_result(body)


def test_lens_warning_writes_symbol_and_error_with_repr(fetch, caplog):
    fetch(daily=_daily(AMBIGUOUS), error=RuntimeError("line 1\nfake ERROR"))
    with caplog.at_level("WARNING", logger="quant.main"):
        r = _get({**QUERY, **STOPS, "symbol": "SPY\nFAKE", "lens": "5m"})
    assert r.status_code == 200, r.text
    records = [rec for rec in caplog.records if "Lens" in rec.getMessage()]
    assert len(records) == 1
    text = records[0].getMessage()
    assert "\n" not in text and "'SPY\\nFAKE'" in text and "line 1\\nfake ERROR" in text


# ------------------------------------------------------- 6. Site = API on the mock data
@pytest.mark.parametrize("extra", [{"engine": "vectorized"}, {"engine": "events"},
                                   {"trailing_pct": "3", "stop_loss_pct": None, "costs_breakdown": "true"},
                                   {"lens": "1h", "period": "5y"}, {"interval": "1wk", "period": "5y", "lens": "1m"}])
def test_static_site_matches_the_api_on_mock_data(extra):
    q = {"symbol": "SPY", "period": "2y", "short_window": "10", "long_window": "30", **STOPS, "lens": "5m", **extra}
    q = {k: v for k, v in q.items() if v is not None}
    r = _get(q)
    assert r.status_code == 200, r.text
    api = r.json()
    lens = api["assumptions"]["lens"]
    assert lens["used"] is False and lens["reason"] == LENS_MOCK_REASON.format(lens=q["lens"])
    assert lens["period"] == max_period(q["period"], q["lens"]) and lens["data_source"] is None
    assert static_api.backtest(q, None) == api


def test_static_site_does_not_generate_lens_data(monkeypatch):
    calls = []
    real = static_api.generate_mock_ohlcv

    def spy(symbol, period, interval, *args, **kwargs):
        calls.append(interval)
        return real(symbol, period, interval, *args, **kwargs)

    monkeypatch.setattr(static_api, "generate_mock_ohlcv", spy)
    out = static_api.backtest({"symbol": "SPY", "period": "1y", **STOPS, "lens": "5m"}, None)
    assert calls == ["1d"] and out["assumptions"]["lens"]["reason"] == LENS_MOCK_REASON.format(lens="5m")


def test_static_costs_ignore_lens_like_the_api():
    q = {"symbol": "SPY", "period": "1y", **STOPS}
    assert static_api.costs({**q, "lens": "5m"}, None) == static_api.costs(q, None)
    assert _get_costs({**q, "lens": "2m"}) == _get_costs(q)


def _get_costs(params: dict) -> dict:
    import main

    with TestClient(main.app) as client:
        r = client.get("/api/backtest/costs", params=params)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------- 7. Cost detail and jobs
@pytest.mark.parametrize("engine", ["vectorized", "events"])
def test_costs_breakdown_uses_the_same_lens(engine, fetch):
    fetch(daily=_daily(AMBIGUOUS), lens=_lens_frame(TARGET_FIRST))
    q = {**QUERY, **STOPS, "fee_bps": "10", "slippage_bps": "5", "engine": engine, "costs_breakdown": "true",
         "lens": "5m"}
    body = _get(q).json()
    c = body["costs_breakdown"]
    assert c["gross_pnl"] - c["fees"] - c["slippage"] == pytest.approx(c["net_pnl"], rel=1e-9, abs=1e-9)
    assert _exit(body)[0] == "take_profit"
    # The gross (without costs) exits at the target with the lens: +5% on the capital (without the lens it would be −5%).
    assert c["gross_pnl"] == pytest.approx(500.0, abs=1e-6)


@pytest.mark.parametrize("engine", ["vectorized", "events"])
def test_job_with_lens_matches_the_get(engine, fetch, jobs_thread):
    import main

    stub = fetch(daily=_daily(AMBIGUOUS), lens=_lens_frame(TARGET_FIRST))
    q = {**QUERY, **STOPS, "engine": engine, "lens": "5m", "costs_breakdown": "true"}
    with TestClient(main.app) as client:
        st = poll_done(client, post_job(client, "backtest", q).json()["id"])
        get = client.get("/api/backtest", params=q)
    assert st["status"] == "done", st
    assert st["result"] == get.json() and _exit(st["result"]) == ("take_profit", 105.0)
    assert len(stub.lens_calls()) == 2


def test_job_with_lens_survives_the_trip_to_the_child(fetch, monkeypatch):
    """The process runner sends the lens to the child with pickle: same result as the GET."""
    import main

    fetch(daily=_daily(AMBIGUOUS), lens=_lens_frame(TARGET_FIRST))
    captured = {}

    def fake_submit(kind_, spec_):
        captured["spec"] = spec_
        return {k: None for k in jobs_mod.SUBMIT_KEYS}

    monkeypatch.setattr(main.jobs, "submit", fake_submit)
    q = {**QUERY, **STOPS, "lens": "5m"}
    with TestClient(main.app) as client:
        assert post_job(client, "backtest", q).status_code == 202
        get = client.get("/api/backtest", params=q)
    spec_ = captured["spec"]
    args, kwargs = spec_.load(_Ctx())
    payload = pickle.loads(pickle.dumps({"func": spec_.func, "args": tuple(args), "kwargs": dict(kwargs),
                                         "what": spec_.what}, protocol=pickle.HIGHEST_PROTOCOL))
    reply = job_worker.execute(payload)
    assert reply["ok"], reply
    reply = pickle.loads(pickle.dumps(reply, protocol=pickle.HIGHEST_PROTOCOL))
    assert main._encode_result(reply["result"]) == main._encode_result(get.json())
    assert reply["result"]["assumptions"]["lens"]["used"] is True


def test_job_with_lens_and_other_kinds_ignore_it(fetch, jobs_thread):
    import main

    fetch(daily=_daily(AMBIGUOUS))
    with TestClient(main.app) as client:
        r = post_job(client, "costs", {**QUERY, **STOPS, "lens": "2m"})
    assert r.status_code == 202


# ------------------------------------------------------- 8. Prefix with the lens
@pytest.mark.parametrize("engine", ["vectorized", "events"])
def test_lens_results_are_prefix_invariant(engine):
    daily = _daily(AMBIGUOUS)
    lens = _lens_frame(TARGET_FIRST)[["high", "low"]]
    strat = MovingAverageCrossover(StrategyParams(short_window=1, long_window=2, fee_bps=0, stop_loss_pct=5,
                                                  take_profit_pct=5))
    whole = run_engine(strat, daily, 252, engine, lens=lens, lens_interval="1d")
    assert whole.metrics["lens"]["resolved"] == 1
    for t in range(4, len(daily)):
        part = run_engine(strat, daily.iloc[:t + 1], 252, engine, lens=lens, lens_interval="1d")
        n = len(part.equity_curve)
        pd.testing.assert_series_equal(part.equity_curve, whole.equity_curve.iloc[:n], check_freq=False)
        assert part.metrics["lens"]["resolved"] == 1
