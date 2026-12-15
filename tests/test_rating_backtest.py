"""
Technical consensus filter in the backtest: daily labels, alignment on the backtest's
bars (same close as `last_closed`, without the minute of margin), modes allowed as in the bot.
Only constructed or simulated data: no network calls.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.pipeline import _RATING_ALLOWED
from strategy.rating import (
    INSUFFICIENT_TEXT,
    RATING_FILTER_ALLOWED,
    RATING_SKIP_TEXT,
    daily_rating_labels,
    labels_at,
    rating_allowed,
    rating_votes,
    summarize,
)
from tests.test_jobs import api_jobs  # noqa: F401  (fixture)
from utils.data_fetcher import generate_mock_ohlcv


def _daily(n=300, seed=7):
    return generate_mock_ohlcv("SPY", "2y", "1d", seed=seed).iloc[:n].copy()


def test_daily_rating_labels_match_summarize():
    daily = _daily()
    labels = daily_rating_labels(daily)
    votes = rating_votes(daily)
    assert labels.index.equals(daily.index) and labels.dtype == object
    expected = [summarize(votes.iloc[i])["label"] for i in range(len(votes))]
    assert list(labels) == expected
    assert labels.isna().any() and labels.notna().any(), "at the start there are not enough voters"
    assert set(labels.dropna()) <= {"strong_buy", "buy", "neutral", "sell", "strong_sell"}


def test_rating_allowed_sets_match_the_bot():
    assert RATING_FILTER_ALLOWED == _RATING_ALLOWED


def test_daily_label_of_d_starts_at_d_plus_one():
    daily = _daily()
    labels = daily_rating_labels(daily)
    day = daily.index[250]
    index = pd.DatetimeIndex([day, day + pd.Timedelta(hours=23), day + pd.Timedelta(days=1),
                              day + pd.Timedelta(days=1, minutes=5)], name="date")
    got = labels_at(index, labels)
    # day D becomes readable from the first bar with time >= D + 1 day
    assert got.iloc[0] == labels.iloc[249] and got.iloc[1] == labels.iloc[249]
    assert got.iloc[2] == labels.iloc[250] and got.iloc[3] == labels.iloc[250]
    assert list(got.index) == list(index)


def test_intraday_10am_of_next_day_uses_the_label_of_d():
    daily = _daily()
    labels = daily_rating_labels(daily)
    d = daily.index[260]
    ten = d + pd.Timedelta(days=1, hours=10)
    assert labels_at(pd.DatetimeIndex([ten]), labels).iloc[0] == labels.iloc[260]
    # 23:00 of day D: day D is not yet closed, D-1's counts
    assert labels_at(pd.DatetimeIndex([d + pd.Timedelta(hours=23)]), labels).iloc[0] == labels.iloc[259]
    # with a time zone: same result (the index is brought to UTC without a time zone)
    aware = pd.DatetimeIndex([ten], tz="UTC")
    assert labels_at(aware, labels).iloc[0] == labels.iloc[260]


def test_labels_before_the_first_key_are_missing():
    daily = _daily()
    labels = daily_rating_labels(daily)
    early = pd.DatetimeIndex([daily.index[0] - pd.Timedelta(days=5), daily.index[0]])
    assert labels_at(early, labels).isna().all()


def test_rating_allowed_follows_the_mode_and_missing_is_never_allowed():
    daily = _daily()
    labels = daily_rating_labels(daily)
    index = pd.DatetimeIndex(daily.index[30:] + pd.Timedelta(days=1))
    aligned = labels_at(index, labels)
    for mode, ok in RATING_FILTER_ALLOWED.items():
        got = rating_allowed(index, daily, mode)
        assert got.dtype == bool and len(got) == len(index)
        assert list(got) == [x in ok for x in aligned]
    missing = rating_allowed(pd.DatetimeIndex([daily.index[0]]), daily, "not_sell")
    assert not missing[0]


def test_skip_text_names_the_label_and_the_mode():
    text = RATING_SKIP_TEXT.format(label_text="sell", mode="not_sell")
    assert "BUY skipped" in text and "“sell”" in text and "rating_filter=not_sell" in text
    assert INSUFFICIENT_TEXT


# ------------------------------------------------------------------ Vectorized backtest

from strategy.lookahead import assert_no_lookahead  # noqa: E402
from strategy.quant_model import (  # noqa: E402
    COMMON_PARAM_FIELDS,
    RATING_DAILY_MISSING,
    RATING_FILTER_TEXT,
    StrategyParams,
    check_rating_filter,
    rating_gate,
)
from strategy.rsi_macd import RsiMacdParams  # noqa: E402
from tests.conftest import FixedSignal  # noqa: E402


def test_rating_gate_by_hand():
    want = np.array([0, 1, 1, 1, 0, 1, 1], dtype=float)
    allowed = np.array([True, False, False, True, True, False, True])
    out, skipped = rating_gate(want, allowed)
    # the BUY of 1 and 2 is denied (and retried), passes on 3; after the sell the BUY of 5 is denied, passes on 6
    assert list(out) == [0, 0, 0, 1, 0, 0, 1]
    assert list(skipped) == [False, True, True, False, False, True, False]
    # sells and open positions do not consult the filter: everything denied, but whoever is already in stays in
    out2, skipped2 = rating_gate(np.array([1, 1, 1, 0, 0], dtype=float), np.array([True, False, False, False, False]))
    assert list(out2) == [1, 1, 1, 0, 0] and not skipped2.any()


def test_rating_gate_does_not_touch_its_arguments_and_off_never_reads_allowed():
    want = np.array([0, 1, 1], dtype=float)
    allowed = np.array([False, False, True])
    before = (want.copy(), allowed.copy())
    rating_gate(want, allowed)
    assert (want == before[0]).all() and (allowed == before[1]).all()


def test_check_rating_filter_has_the_same_rule_and_text_as_the_bot_settings():
    from config import Settings

    assert [check_rating_filter(x) for x in ("off", " NOT_SELL ", "buy", "", "  ")] == ["off", "not_sell", "buy", "off", "off"]
    for bad in ("sell", "on", "1", 3, None):
        with pytest.raises(ValueError) as mine:
            check_rating_filter(bad)
        assert str(mine.value) == RATING_FILTER_TEXT.format(name="rating_filter", raw=bad)
    with pytest.raises(ValueError) as theirs:
        Settings(rating_filter="sell")
    assert str(theirs.value) == RATING_FILTER_TEXT.format(name="RATING_FILTER", raw="sell")


def test_params_have_the_field_last_and_normalized():
    assert "rating_filter" in COMMON_PARAM_FIELDS
    for cls in (StrategyParams, RsiMacdParams):
        assert list(cls.__dataclass_fields__)[-1] == "rating_filter"
        assert cls().rating_filter == "off" and cls(rating_filter=" Buy ").rating_filter == "buy"
        with pytest.raises(ValueError, match="rating_filter must be off, not_sell or buy"):
            cls(rating_filter="sell")


def _signal_frame(start, n=300, end=None):
    data = _daily(n)
    sig = np.zeros(len(data), dtype=int)
    sig[start:end] = 1
    return data.assign(sig=sig)


def _strategy(mode="off", **extra):
    return FixedSignal(StrategyParams(short_window=1, long_window=2, execution="close", rating_filter=mode, **extra))


def _first_blocked_start(mode, data):
    """A bar s (signal at 1 from s) for which the BUY on s+1 is denied but a bar shortly after is allowed."""
    allowed = rating_allowed(data.index, data, mode)
    for s in range(60, len(data) - 40):
        if not allowed[s + 1] and allowed[s + 2:s + 30].any():
            return s, allowed
    pytest.fail(f"no day with the BUY denied by the {mode!r} mode in the simulated data: did the mock generator change? "
                "A series with a denied day followed by an allowed one is needed.")


@pytest.mark.parametrize("mode", ["not_sell", "buy"])
def test_denied_buy_is_skipped_and_retried_until_allowed(mode):
    base = _daily()
    s, allowed = _first_blocked_start(mode, base)
    data = _signal_frame(s)
    res = _strategy(mode).backtest(data, rating_daily=data)
    held = res.signals["in_market"].to_numpy()
    first_ok = next(i for i in range(s + 1, len(data)) if allowed[i])
    assert held[:first_ok].sum() == 0 and held[first_ok] == 1, "the BUY goes out at the first allowed bar"
    assert res.metrics["rating_skipped_buys"] == first_ok - (s + 1)
    # off: the BUY goes out at once, and the key is not there
    off = _strategy("off").backtest(data)
    assert off.signals["in_market"].to_numpy()[s + 1] == 1 and "rating_skipped_buys" not in off.metrics


def test_open_position_and_sell_never_ask_the_filter():
    base = _daily()
    allowed = rating_allowed(base.index, base, "buy")
    s = next((i for i in range(60, len(base) - 80) if allowed[i + 1]), None)
    assert s is not None
    data = _signal_frame(s, end=s + 70)
    on = _strategy("buy").backtest(data, rating_daily=data)
    off = _strategy("off").backtest(data)
    assert (on.signals["in_market"].to_numpy() == off.signals["in_market"].to_numpy()).all()
    assert on.metrics["rating_skipped_buys"] == 0


def test_off_never_reads_the_daily_candles():
    data = _signal_frame(100)
    ref = _strategy("off").backtest(data)
    junk = _strategy("off").backtest(data, rating_daily="unreadable")
    assert ref.metrics == junk.metrics


def test_filter_on_without_daily_is_an_error():
    data = _signal_frame(100)
    with pytest.raises(ValueError) as e:
        _strategy("not_sell").backtest(data)
    assert str(e.value) == RATING_DAILY_MISSING


def test_stopped_run_is_not_reopened_by_the_filter():
    base = _daily()
    allowed = rating_allowed(base.index, base, "not_sell")
    s = next(i for i in range(60, len(base) - 100) if allowed[i + 1])
    data = _signal_frame(s)
    stops = {"stop_loss_pct": 0.2}
    on = _strategy("not_sell", **stops).backtest(data, rating_daily=data)
    off = _strategy("off", **stops).backtest(data)
    assert off.metrics["exit_reasons"]["stop_loss"] >= 1, "the stop is needed for the test"
    assert (on.signals["in_market"].to_numpy() == off.signals["in_market"].to_numpy()).all()
    assert on.metrics["rating_skipped_buys"] == 0


def test_filter_is_prefix_invariant_and_ignores_the_future_candles():
    base = _daily()
    s, _ = _first_blocked_start("not_sell", base)
    data = _signal_frame(s)
    full = _strategy("not_sell").backtest(data, rating_daily=data)
    full_held = full.signals["in_market"].to_numpy()
    for t in (s + 5, s + 20, 200, 250):
        cut = data.iloc[: t + 1]
        part = _strategy("not_sell").backtest(cut, rating_daily=cut)
        assert (part.signals["in_market"].to_numpy() == full_held[: t + 1]).all(), t
        # daily candles changed from bar t on: no effect up to t
        future = data.copy()
        future.iloc[t:, future.columns.get_indexer(["open", "high", "low", "close"])] *= 1.7
        again = _strategy("not_sell").backtest(data.iloc[: t + 1], rating_daily=future)
        assert (again.signals["in_market"].to_numpy() == full_held[: t + 1]).all(), t


def test_strategy_with_filter_has_no_lookahead():
    from strategy.quant_model import MovingAverageCrossover

    assert_no_lookahead(MovingAverageCrossover(StrategyParams(rating_filter="not_sell")), _daily(200))


# ------------------------------------------------------------------ Event-driven backtest (75c)
from backtest.event_driven import run_event_backtest  # noqa: E402
from strategy.rating import LABELS  # noqa: E402


def _event(mode, data, execution="close", daily=None, **extra):
    strat = FixedSignal(StrategyParams(short_window=1, long_window=2, execution=execution, rating_filter=mode, **extra))
    return run_event_backtest(strat, data, strict=False, **({"rating_daily": daily} if daily is not None else {}))


def test_events_off_never_reads_the_daily_candles_and_on_needs_them():
    data = _signal_frame(100)
    ref = _event("off", data)
    junk = run_event_backtest(FixedSignal(StrategyParams(short_window=1, long_window=2, execution="close")), data,
                              strict=False, rating_daily="unreadable")
    assert ref.metrics == junk.metrics and "rating_skipped_buys" not in ref.metrics
    with pytest.raises(ValueError) as e:
        _event("buy", data)
    assert str(e.value) == RATING_DAILY_MISSING


@pytest.mark.parametrize("execution", ["close", "next_open"])
@pytest.mark.parametrize("mode", ["not_sell", "buy"])
@pytest.mark.parametrize("stops", [{}, {"stop_loss_pct": 1.5, "take_profit_pct": 6.0, "trailing_pct": 2.0}])
def test_vectorized_matches_events_with_filter(execution, mode, stops):
    base = _daily()
    s, _ = _first_blocked_start(mode, base)
    data = _signal_frame(s).assign(sig=lambda d: ((np.arange(len(d)) % 60) < 45).astype(int) * (np.arange(len(d)) >= s))
    strat = FixedSignal(StrategyParams(short_window=1, long_window=2, execution=execution, rating_filter=mode, **stops))
    vec = strat.backtest(data, rating_daily=data)
    ev = run_event_backtest(strat, data, strict=False, rating_daily=data)
    t0 = len(data) - len(ev.positions)
    assert (ev.positions.to_numpy() == vec.signals["in_market"].to_numpy()[t0:]).all()
    assert ev.metrics["rating_skipped_buys"] == vec.metrics["rating_skipped_buys"] > 0
    assert ev.metrics["skipped_buys"] >= ev.metrics["rating_skipped_buys"]


def test_events_skip_reason_names_the_label_and_the_mode():
    base = _daily()
    s, allowed = _first_blocked_start("not_sell", base)
    data = _signal_frame(s)
    ev = _event("not_sell", data, daily=data)
    labels = labels_at(data.index, daily_rating_labels(data))
    first = ev.skipped[ev.skipped["reason"].str.startswith("BUY skipped: 1d technical consensus")].iloc[0]
    label = labels.iloc[s + 1]
    assert first["reason"] == RATING_SKIP_TEXT.format(label_text=LABELS[label] if label else INSUFFICIENT_TEXT,
                                                      mode="not_sell")
    assert first["side"] == "BUY"


def test_events_stopped_run_is_not_reopened_and_never_asks_the_filter():
    base = _daily()
    allowed = rating_allowed(base.index, base, "not_sell")
    s = next(i for i in range(60, len(base) - 100) if allowed[i + 1])
    data = _signal_frame(s)
    on = _event("not_sell", data, daily=data, stop_loss_pct=0.2)
    off = _event("off", data, stop_loss_pct=0.2)
    assert off.metrics["exit_reasons"]["stop_loss"] >= 1
    assert (on.positions.to_numpy() == off.positions.to_numpy()).all()
    assert on.metrics["rating_skipped_buys"] == 0


# Report, API, site, jobs (75d)
RQ = {"symbol": "SPY", "period": "2y", "short_window": "5", "long_window": "20", "execution": "close"}


def _api():
    import main
    from fastapi.testclient import TestClient

    return TestClient(main.app)


def test_static_matches_api_with_filter_on_daily_bars():
    from web import static_api

    with _api() as client:
        for mode in ("not_sell", "buy"):
            for extra in ({}, {"engine": "events"}, {"stop_loss_pct": "3", "take_profit_pct": "8"},
                          {"costs_breakdown": "true"}):
                q = {**RQ, **extra, "rating_filter": mode}
                r = client.get("/api/backtest", params=q)
                assert r.status_code == 200, r.text
                body = r.json()
                assert body == static_api.backtest(q, None)
                a = body["assumptions"]["rating_filter"]
                assert a["mode"] == mode and a["used"] is True and a["daily"] == "same_bars" and a["reason"] is None
                assert a["rule"] and isinstance(body["metrics"]["rating_skipped_buys"], int)
                assert body["metrics"]["params"]["rating_filter"] == mode
    # off or absent: no new key, only the off field of the parameters
    with _api() as client:
        plain = client.get("/api/backtest", params=RQ).json()
        off = client.get("/api/backtest", params={**RQ, "rating_filter": "off"}).json()
        blank = client.get("/api/backtest", params={**RQ, "rating_filter": " "})
    assert "rating_filter" not in plain["assumptions"] and "rating_skipped_buys" not in plain["metrics"]
    assert plain == off and blank.status_code == 200 and blank.json() == plain
    assert plain["metrics"]["params"]["rating_filter"] == "off"


def test_intraday_without_real_daily_candles_turns_the_filter_off_with_the_reason():
    from web import static_api
    from web.report import RATING_MOCK_REASON

    q = {"symbol": "SPY", "interval": "5m", "period": "5d", "short_window": "5", "long_window": "20",
         "rating_filter": "not_sell"}
    with _api() as client:
        r = client.get("/api/backtest", params=q)
        base = client.get("/api/backtest", params={k: v for k, v in q.items() if k != "rating_filter"})
    assert r.status_code == 200, r.text
    body = r.json()
    a = body["assumptions"]["rating_filter"]
    assert a["mode"] == "not_sell" and a["used"] is False and a["reason"] == RATING_MOCK_REASON and a["daily"] is None
    assert "filter off, no BUY skipped" in a["reason"]
    assert "rating_skipped_buys" not in body["metrics"] and body["metrics"]["total_return_pct"] == base.json()["metrics"]["total_return_pct"]
    assert body == static_api.backtest(q, None)


def test_api_intraday_downloads_daily_candles(monkeypatch):
    import main
    from utils.data_fetcher import DataInfo

    daily = generate_mock_ohlcv("SPY", "2y", "1d", seed=3)
    calls = []

    class Fake:
        def get_ohlcv_with_info(self, symbol, period, interval):
            calls.append((symbol, period, interval))
            return daily.copy(), DataInfo(symbol=symbol, interval=interval, requested_source="yahoo", source="yahoo",
                                          rows=len(daily), last_bar=daily.index[-1].isoformat(), fetched_at=0.0)

    monkeypatch.setattr(main.engine, "_rating_fetcher", Fake())
    q = {"symbol": "SPY", "interval": "1h", "period": "1mo", "short_window": "5", "long_window": "20",
         "rating_filter": "not_sell"}
    with _api() as client:
        r = client.get("/api/backtest", params=q)
        off = client.get("/api/backtest", params={k: v for k, v in q.items() if k != "rating_filter"})
    assert r.status_code == 200, r.text
    a = r.json()["assumptions"]["rating_filter"]
    assert calls == [("SPY", "2y", "1d")], "like the bot: 2-year 1d candles from the consensus fetcher"
    assert a["used"] is True and a["daily"] == "download" and a["data_source"] == "yahoo" and a["reason"] is None
    assert isinstance(r.json()["metrics"]["rating_skipped_buys"], int)
    assert "rating_filter" not in off.json()["assumptions"] and len(calls) == 1, "off downloads nothing"


@pytest.mark.parametrize("bad", ["sell", "on", "1", "BUYY"])
def test_api_and_static_reject_the_same_rating_filter(bad):
    from web import static_api

    q = {**RQ, "rating_filter": bad}
    with _api() as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 422
    with pytest.raises(ValueError) as e:
        static_api.backtest(q, None)
    assert r.json()["detail"] == str(e.value) == RATING_FILTER_TEXT.format(name="rating_filter", raw=bad)


def test_filter_is_normalized_like_the_bot_setting():
    from web import static_api

    q = {**RQ, "rating_filter": " Not_Sell "}
    with _api() as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200 and r.json()["assumptions"]["rating_filter"]["mode"] == "not_sell"
    assert r.json() == static_api.backtest(q, None)


def test_studies_and_costs_ignore_rating_filter():
    from web import static_api, studies

    q = {**RQ, "rating_filter": "buy"}
    plain = {k: v for k, v in q.items() if k != "rating_filter"}
    with _api() as client:
        for path in ("/api/backtest/costs", "/api/backtest/signal-study", "/api/backtest/monte-carlo"):
            a, b = client.get(path, params=q), client.get(path, params=plain)
            assert a.status_code == 200 and a.json() == b.json(), path
    assert static_api.costs(q, None) == static_api.costs(plain, None)
    assert studies.signal_study(q, None) == studies.signal_study(plain, None)


def test_jobs_backtest_with_rating_filter(api_jobs):
    import main
    from fastapi.testclient import TestClient
    from tests.test_jobs import BASE as JOB_BASE, poll_done, post_job

    api_jobs()
    q = {**JOB_BASE, "rating_filter": "not_sell"}
    with TestClient(main.app) as client:
        r = post_job(client, "backtest", q)
        assert r.status_code == 202, r.text
        st = poll_done(client, r.json()["id"])
        get = client.get("/api/backtest", params=q)
        assert st["status"] == "done" and st["result"] == get.json()
        assert get.json()["assumptions"]["rating_filter"]["used"] is True
        bad = post_job(client, "backtest", {**JOB_BASE, "rating_filter": "sell"})
        assert bad.status_code == 422
        # the other kinds ignore it like their GETs
        other = post_job(client, "costs", q)
        assert other.status_code == 202


def test_report_helpers():
    from web.report import (
        RATING_EMPTY_REASON,
        RATING_FETCH_REASON,
        RATING_INCOMPLETE_REASON,
        RATING_MOCK_REASON,
        rating_daily_spec,
        rating_frame,
    )
    from utils.data_fetcher import DataInfo

    data = _daily()
    assert rating_daily_spec("off", "1d", data, "yahoo") is None
    same = rating_daily_spec("buy", "1d", data, "mock")
    assert same["mode"] == "buy" and same["frame"].index.equals(data.index) and same["daily"] == "same_bars" and same["reason"] is None
    assert rating_daily_spec("buy", "1h", data, "yahoo")["reason"] == RATING_MOCK_REASON

    def info(source):
        return DataInfo(symbol="X", interval="1d", requested_source="yahoo", source=source, rows=1,
                        last_bar="2026-01-01", fetched_at=0.0)

    recent = data.iloc[260:]          # the backtest starts when the downloaded consensus is already there
    ok = rating_daily_spec("buy", "1h", recent, "yahoo", fetch=lambda: (data, info("yahoo")))
    assert ok["daily"] == "download" and ok["data_source"] == "yahoo" and ok["frame"] is not None
    assert rating_daily_spec("buy", "5d", data, "yahoo", fetch=lambda: (data, info("mock")))["reason"] == RATING_MOCK_REASON
    assert rating_daily_spec("buy", "1h", data, "yahoo", fetch=lambda: (data.iloc[:0], info("yahoo")))["reason"] == RATING_EMPTY_REASON
    broken = rating_daily_spec("buy", "1h", data, "yahoo", fetch=lambda: (data[["close"]], info("yahoo")))
    assert broken["reason"] == RATING_INCOMPLETE_REASON and broken["frame"] is None

    def boom():
        raise OSError("network")

    failed = rating_daily_spec("buy", "1h", data, "yahoo", fetch=boom)
    assert failed["frame"] is None and failed["reason"] == RATING_FETCH_REASON.format(error="OSError: network")
    for text in (RATING_MOCK_REASON, RATING_EMPTY_REASON, RATING_INCOMPLETE_REASON, failed["reason"]):
        assert "filter off, no BUY skipped" in text
    frame = rating_frame(data.tz_localize("UTC"))
    assert frame.index.tz is None and list(frame.columns) == ["high", "low", "close", "volume"]


def test_downloaded_daily_candles_must_cover_the_backtest_period():
    from utils.data_fetcher import DataInfo
    from web.report import RATING_COVERAGE_REASON, rating_daily_spec

    daily = _daily(300)
    info = DataInfo(symbol="X", interval="1d", requested_source="yahoo", source="yahoo", rows=300,
                    last_bar="2026-01-01", fetched_at=0.0)
    weekly = daily.iloc[::5]
    early = daily.index[0] - pd.Timedelta(days=30)          # the backtest starts before the downloaded consensus
    long_backtest = weekly.copy()
    long_backtest.index = long_backtest.index - pd.Timedelta(days=365 * 3)
    spec = rating_daily_spec("not_sell", "1wk", long_backtest, "yahoo", fetch=lambda: (daily, info))
    assert spec["frame"] is None and spec["daily"] is None
    assert spec["reason"].startswith("Consensus filter not used: the downloaded 1d candles only give a consensus from")
    assert "filter off, no BUY skipped" in spec["reason"]
    first = daily_rating_labels(daily).first_valid_index().date().isoformat()
    assert spec["reason"] == RATING_COVERAGE_REASON.format(first=first, start=long_backtest.index[0].date().isoformat())
    # covers: the backtest starts after the first label
    ok = rating_daily_spec("not_sell", "1wk", weekly.iloc[-20:], "yahoo", fetch=lambda: (daily, info))
    assert ok["daily"] == "download" and ok["reason"] is None and ok["frame"] is not None
    assert early < daily.index[0]


def test_api_calendar_intervals_download_the_whole_history_and_say_when_it_does_not_cover(monkeypatch):
    import main
    from utils.data_fetcher import DataInfo

    daily = generate_mock_ohlcv("SPY", "2y", "1d", seed=3)
    calls = []

    class Fake:
        def get_ohlcv_with_info(self, symbol, period, interval):
            calls.append((symbol, period, interval))
            return daily.copy(), DataInfo(symbol=symbol, interval=interval, requested_source="yahoo", source="yahoo",
                                          rows=len(daily), last_bar=daily.index[-1].isoformat(), fetched_at=0.0)

    monkeypatch.setattr(main.engine, "_rating_fetcher", Fake())
    q = {"symbol": "SPY", "interval": "1wk", "period": "10y", "short_window": "5", "long_window": "20",
         "rating_filter": "not_sell"}
    with _api() as client:
        r = client.get("/api/backtest", params=q)
    assert r.status_code == 200, r.text
    assert calls == [("SPY", "max", "1d")], "5d, 1wk and 1mo: the whole history, not the bot's 2 years"
    a = r.json()["assumptions"]["rating_filter"]
    assert a["used"] is False and "only give a consensus from" in a["reason"]
    assert "rating_skipped_buys" not in r.json()["metrics"]


def test_long_rating_filter_value_is_echoed_cut_in_the_422():
    from web import static_api

    bad = "x" * 5000
    q = {**RQ, "rating_filter": bad}
    with _api() as client:
        r = client.get("/api/backtest", params=q)
        job = client.post("/api/jobs", params={**q, "kind": "backtest"})
    assert r.status_code == 422 and len(r.json()["detail"]) < 200
    assert r.json()["detail"] == RATING_FILTER_TEXT.format(name="rating_filter", raw="x" * 40 + "…")
    with pytest.raises(ValueError) as e:
        static_api.backtest(q, None)
    assert str(e.value) == r.json()["detail"]
    assert job.status_code in (422, 404, 401, 503) and bad not in job.text
    # a short value is repeated as it is
    with pytest.raises(ValueError, match="received 'sell'"):
        check_rating_filter("sell")
