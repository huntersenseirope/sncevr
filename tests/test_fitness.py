"""Strategy fitness: day aggregation, the rule and the verification study. No network."""

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from core.bot_months import STAMP_RE
from strategy import fitness as fit
from strategy.quant_model import StrategyParams, strategy_from_params
from utils.data_fetcher import generate_mock_ohlcv
from web import studies


def _day(n: int) -> str:
    return (date(2026, 1, 1) + timedelta(days=n)).isoformat()


def _series(values, start=0):
    return [(_day(start + i), float(v)) for i, v in enumerate(values)]


def _row(ts, equity, price=100.0, *, cash=None, position=1.0, action="HOLD", source="yahoo"):
    return {"timestamp": ts, "equity": equity, "price": price, "cash": equity if cash is None else cash,
            "position": position, "action": action, "data_source": source}


def _book(rows, capital=10_000.0):
    book = fit.DayBook(capital)
    for r in rows:
        book.add(r)
    return book


# ------------------------------------------------------------------ Rule
def test_positive_windows_and_better_recent_month_is_suitable():
    out = fit.strategy_fitness(_series([0.1] * 30 + [0.3] * 30), [])
    assert out["state"] == fit.SUITABLE == "suitable"
    assert out["days"] == 60 and out["paper_days"] == 60 and out["backtest_days"] == 0
    assert out["sum_long_pct"] == pytest.approx(12.0) and out["sum_short_pct"] == pytest.approx(9.0)
    assert out["monthly_long_pct"] == pytest.approx(6.0) and out["monthly_short_pct"] == pytest.approx(9.0)
    assert out["mostly_backtest"] is False and out["note"] == "course rule, unproven"
    assert out["from"] == _day(0) and out["to"] == _day(59)


def test_negative_short_sum_is_not_suitable():
    out = fit.strategy_fitness(_series([1.0] * 30 + [-0.1] * 30), [])
    assert out["state"] == "not suitable" and out["sum_long_pct"] > 0 > out["sum_short_pct"]


def test_equal_monthly_means_is_not_suitable():
    out = fit.strategy_fitness(_series([0.2] * 60), [])
    assert out["state"] == fit.NOT_SUITABLE and out["monthly_short_pct"] == out["monthly_long_pct"]


def test_negative_long_sum_is_not_suitable():
    out = fit.strategy_fitness(_series([-1.0] * 30 + [0.1] * 30), [])
    assert out["state"] == fit.NOT_SUITABLE


@pytest.mark.parametrize("n", [0, 29, 30, 59])
def test_fewer_than_60_days_is_insufficient(n):
    out = fit.strategy_fitness(_series([0.5] * n), [])
    assert out["state"] == "insufficient data" and out["days"] == n
    assert out["sum_long_pct"] is None and out["monthly_long_pct"] is None
    assert (out["sum_short_pct"] is not None) == (n >= 30)
    assert (out["monthly_short_pct"] is not None) == (n >= 30)


def test_60_days_is_judged():
    assert fit.strategy_fitness(_series([0.1] * 60), [])["state"] != fit.INSUFFICIENT


def test_only_the_latest_60_recorded_days_count_and_gaps_are_not_filled():
    paper = _series([-50.0] * 10) + _series([0.1] * 30 + [0.3] * 30, start=100)
    out = fit.strategy_fitness(paper, [])
    assert out["state"] == fit.SUITABLE and out["from"] == _day(100) and out["days"] == 60


def test_backtest_fills_only_the_days_before_the_first_paper_day():
    backtest = _series([0.1] * 60)
    paper = _series([0.4] * 20, start=40)
    out = fit.strategy_fitness(paper, backtest)
    assert out["paper_days"] == 20 and out["backtest_days"] == 40 and out["days"] == 60
    assert out["sum_long_pct"] == pytest.approx(40 * 0.1 + 20 * 0.4)
    assert out["mostly_backtest"] is True


def test_explicit_first_paper_day_cuts_the_backtest():
    out = fit.strategy_fitness([], _series([0.1] * 70), first_paper_day=_day(60))
    assert out["days"] == 60 and out["to"] == _day(59) and out["backtest_days"] == 60


@pytest.mark.parametrize(("bt_days", "mostly"), [(30, False), (31, True)])
def test_mostly_backtest_is_more_than_half_of_the_long_window(bt_days, mostly):
    paper = _series([0.1] * (60 - bt_days), start=100)
    out = fit.strategy_fitness(paper, _series([0.1] * bt_days))
    assert out["backtest_days"] == bt_days and out["mostly_backtest"] is mostly


def test_values_are_rounded_only_in_the_output():
    out = fit.strategy_fitness(_series([0.123456789] * 60), [])
    assert out["sum_long_pct"] == round(0.123456789 * 60, 4)


# ------------------------------------------------------------------ Days
def test_stamp_rule_is_the_one_of_the_bot_months():
    assert fit.STAMP_RE.pattern == STAMP_RE.pattern and fit.STAMP_RE.flags == STAMP_RE.flags


def test_invalid_rows_are_skipped():
    book = fit.DayBook()
    bad = [_row("2026-02-30T00:00:00+00:00", 1.0), _row("nonsense", 1.0), _row("2026-01-01T00:00:00+02:00", 1.0),
           _row("2026-01-01T00:00:00Z", float("nan")), _row("2026-01-01T00:00:00Z", -1.0),
           _row("2026-01-01T00:00:00Z", 1.0, price=0.0), _row("2026-01-01T00:00:00Z", True), None]
    assert [book.add(r) for r in bad] == [False] * len(bad)
    assert book.skipped == len(bad) and book.digests() == []


def test_digests_are_copies_and_sorted():
    book = _book([_row("2026-01-02T00:00:00+00:00", 2.0), _row("2026-01-01T00:00:00+00:00", 1.0)])
    digests = book.digests()
    assert [d["date"] for d in digests] == ["2026-01-01", "2026-01-02"]
    digests[0]["cycles"] = 99
    digests[0]["last"]["equity"] = 99
    assert book.digests()[0]["cycles"] == 1 and book.digests()[0]["last"]["equity"] == 1.0
    other = book.copy()
    other.add(_row("2026-01-03T00:00:00+00:00", 3.0))
    assert len(book.digests()) == 2 and len(other.digests()) == 3


def test_oldest_days_beyond_keep_days_are_dropped():
    book = _book([_row(f"{_day(i)}T00:00:00Z", 1.0) for i in range(fit.KEEP_DAYS + 5)])
    assert len(book.digests()) == fit.KEEP_DAYS and book.digests()[0]["date"] == _day(5)


def test_mock_day_excluded_and_next_real_day_uses_its_own_first_row():
    book = _book([_row("2026-01-01T00:00:00Z", 100.0), _row("2026-01-01T12:00:00Z", 110.0),
                  _row("2026-01-02T00:00:00Z", 500.0), _row("2026-01-02T12:00:00Z", 600.0, source="mock"),
                  _row("2026-01-03T00:00:00Z", 200.0), _row("2026-01-03T12:00:00Z", 220.0)])
    rows = fit.daily_rows(book.digests(), "2026-01-04")
    assert [r["simulated"] for r in rows] == [False, True, False]
    assert rows[1]["mock_cycles"] == 1 and rows[1]["cycles"] == 2
    assert rows[2]["start_equity"] == 200.0 and rows[2]["return_pct"] == pytest.approx(10.0)
    assert fit.paper_returns(rows) == [("2026-01-01", pytest.approx(10.0)), ("2026-01-03", pytest.approx(10.0))]
    assert book.first_real_day == "2026-01-01"


def test_first_real_day_skips_simulated_days():
    book = _book([_row("2026-01-01T00:00:00Z", 1.0, source="mock"), _row("2026-01-02T00:00:00Z", 1.0)])
    assert book.first_real_day == "2026-01-02" and _book([]).first_real_day is None


def test_today_is_excluded_and_gaps_chain_to_the_last_recorded_equity():
    book = _book([_row("2026-01-01T00:00:00Z", 100.0, 10.0), _row("2026-01-05T00:00:00Z", 110.0, 12.0),
                  _row("2026-01-06T00:00:00Z", 120.0, 13.0)])
    rows = fit.daily_rows(book.digests(), "2026-01-06")
    assert [r["date"] for r in rows] == ["2026-01-01", "2026-01-05", "2026-01-06"]
    assert rows[1]["start_equity"] == 100.0 and rows[1]["pnl"] == pytest.approx(10.0)
    assert rows[1]["buy_hold_pct"] == pytest.approx(20.0)
    assert [r["complete"] for r in rows] == [True, True, False]
    assert [d for d, _ in fit.paper_returns(rows)] == ["2026-01-01", "2026-01-05"]


@pytest.mark.parametrize("mid_day", [False, True])
def test_account_reset_restarts_the_base(mid_day):
    rows = [_row("2026-01-01T00:00:00Z", 12_000.0, cash=0.0)]
    if mid_day:
        rows.append(_row("2026-01-02T00:00:00Z", 12_500.0, cash=0.0))
    rows += [_row("2026-01-02T06:00:00Z", 10_000.0, cash=10_000.0, position=0),
             _row("2026-01-02T12:00:00Z", 10_100.0, cash=10_100.0, position=0, action="SELL")]
    day = fit.daily_rows(_book(rows).digests(), "2026-01-03")[1]
    assert day["reset"] is True and day["start_equity"] == 10_000.0
    assert day["return_pct"] == pytest.approx(1.0) and day["pnl"] == pytest.approx(100.0)


def test_a_sale_back_to_the_initial_capital_is_not_a_reset():
    rows = [_row("2026-01-01T00:00:00Z", 12_000.0, cash=0.0),
            _row("2026-01-02T00:00:00Z", 10_000.0, cash=10_000.0, position=0, action="SELL")]
    day = fit.daily_rows(_book(rows).digests(), "2026-01-03")[1]
    assert day["reset"] is False and day["start_equity"] == 12_000.0
    unknown = fit.daily_rows(_book([rows[0], dict(rows[1], action="HOLD")], capital=None).digests(), "2026-01-03")[1]
    assert unknown["reset"] is False


def test_zero_start_gives_no_return():
    rows = fit.daily_rows(_book([_row("2026-01-01T00:00:00Z", 0.0, position=1)]).digests(), "2026-01-02")
    assert rows[0]["return_pct"] is None and fit.paper_returns(rows) == []


def test_backtest_returns_chain_the_daily_closes():
    index = pd.to_datetime(["2026-01-01 12:00", "2026-01-01 13:00", "2026-01-02 00:00", "2026-01-02 23:00"])
    equity = pd.Series([100.0, 110.0, 120.0, 121.0], index=index)
    assert fit.backtest_returns(equity, 100.0) == [("2026-01-01", pytest.approx(10.0)),
                                                   ("2026-01-02", pytest.approx(10.0))]


# ------------------------------------------------------------------ Study
def _study_inputs(n=200, seed=3):
    rng = np.random.default_rng(seed)
    index = pd.date_range("2025-01-01", periods=n * 2, freq="12h")
    held = (rng.random(n * 2) > 0.4).astype(int)
    rets = rng.normal(0.0005, 0.01, n * 2) * held
    equity = pd.Series(1000 * np.cumprod(1 + rets), index=index)
    bench = pd.Series(1000 * np.cumprod(1 + rng.normal(0.0003, 0.01, n * 2)), index=index)
    return equity, bench, held


def _study(equity, bench, held, cost_bps=10.0, exposure=1.0):
    return fit.fitness_study(equity, bench, held, capital=1000.0, cost_bps=cost_bps, exposure=exposure)


@pytest.mark.parametrize("k", [61 * 2, 100 * 2, 151 * 2])
def test_study_uses_only_past_days_truncation(k):
    equity, bench, held = _study_inputs()
    full = _study(equity, bench, held)
    cut = _study(equity[:k], bench[:k], held[:k])
    assert cut["curve"] == full["curve"][:len(cut["curve"])] and cut["days"] == k // 2


def test_study_future_changes_do_not_alter_earlier_days():
    equity, bench, held = _study_inputs()
    full = _study(equity, bench, held)
    changed = equity.copy()
    changed.iloc[300:] *= np.linspace(1.5, 0.2, len(changed) - 300)
    other = _study(changed, bench, held)
    assert other["curve"][:150] == full["curve"][:150]


def test_study_totals_match_the_inputs():
    equity, bench, held = _study_inputs()
    out = _study(equity, bench, held)
    assert out["days"] == 200 and out["start"] == "2025-01-01" and out["long_days"] == 60
    assert out["without_rule"]["final_equity"] == round(float(equity.iloc[-1]), 2)
    assert out["buy_and_hold"]["final_equity"] == round(float(bench.iloc[-1]), 2)
    assert out["paused_days"] == sum(r["state"] == fit.NOT_SUITABLE for r in out["curve"]) > 0
    assert out["insufficient_days"] == 60
    assert out["without_rule"]["max_drawdown_pct"] <= 0
    states = [r["state"] for r in out["curve"]]
    assert out["pauses"] == sum(s == fit.NOT_SUITABLE and states[i - 1] != s for i, s in enumerate(states) if i)


@pytest.mark.parametrize("held_flag", [0, 1])
def test_study_pause_and_resume_costs_by_hand(held_flag):
    # 60 days +1 %, then a month of losses (pause), then gains again (resume).
    daily = [1.0] * 60 + [-3.0] * 15 + [6.0] * 45
    index = pd.date_range("2025-01-01", periods=len(daily), freq="D")
    equity = pd.Series(1000 * np.cumprod([1 + r / 100 for r in daily]), index=index)
    held = np.full(len(daily), held_flag)
    out = _study(equity, equity, held, cost_bps=100.0, exposure=0.5)
    states = [r["state"] for r in out["curve"]]
    expected, previous = 1000.0, False
    for i, r in enumerate(daily):
        paused = states[i] == fit.NOT_SUITABLE
        factor = 1.0 if paused else 1 + r / 100
        if paused != previous and held_flag:
            factor *= 1 - 0.5 * 100.0 / 10_000
        expected, previous = expected * factor, paused
    assert out["pauses"] >= 1 and any(states[i] == fit.SUITABLE and states[i - 1] == fit.NOT_SUITABLE
                                      for i in range(61, len(daily)))
    assert out["with_rule"]["final_equity"] == pytest.approx(expected, abs=0.01)


def test_study_needs_61_days():
    index = pd.date_range("2025-01-01", periods=60, freq="D")
    equity = pd.Series(1000.0, index=index)
    with pytest.raises(ValueError, match="at least 61 evaluated days, found 60"):
        _study(equity, equity, np.zeros(60))


def test_pause_cost_follows_the_position_of_the_previous_day_only():
    # 60 rising days, then a fall: the pause is charged only if the strategy held at the end of the day BEFORE it.
    index = pd.date_range("2026-01-01", periods=100, freq="D")
    equity = pd.Series(10_000 * np.cumprod([1 + r / 100 for r in [0.1] * 60 + [-1.0] * 40]), index=index)

    def run(held):
        return fit.fitness_study(equity, equity, held, capital=10_000, cost_bps=100, exposure=1.0)

    states = [c["state"] for c in run([0] * 100)["curve"]]
    first = states.index(fit.NOT_SUITABLE)

    def final(*days):
        held = [0] * 100
        for day in days:
            held[day] = 1
        return run(held)["with_rule"]["final_equity"]

    free = final()
    assert final(first - 1) == round(free * 0.99, 2)
    assert final(first) == free


@pytest.mark.parametrize(("fee_bps", "slippage_bps", "share"), [(10.0, 0.0, 100.0), (10.0, 25.0, 40.0),
                                                                 (50.0, 0.0, 100.0)])
def test_study_charges_the_backtest_fee_slippage_and_share(fee_bps, slippage_bps, share):
    data = generate_mock_ohlcv("BTC-USD", "2y", "1d")
    params = StrategyParams(short_window=10, long_window=30, fee_bps=fee_bps, slippage_bps=slippage_bps,
                            position_size_pct=share)
    out = studies.run_fitness_study(params, data, 365, {})
    result = strategy_from_params(params).backtest(data, bars_per_year=365)
    held = result.signals["in_market"].to_numpy()[-len(result.equity_curve):]

    def final(cost_bps, exposure):
        return fit.fitness_study(result.equity_curve, result.benchmark_curve, held, capital=params.initial_capital,
                                 cost_bps=cost_bps, exposure=exposure)["with_rule"]["final_equity"]

    expected = final(fee_bps + slippage_bps, share / 100)
    assert out["with_rule"]["final_equity"] == expected
    assert expected != final(0.0, share / 100), "no pause or resume while holding: the case proves nothing"
    assert expected != final(fee_bps + slippage_bps, 0.0)


def test_study_too_short_suggests_a_longer_period_or_interval():
    index = pd.date_range("2025-01-01", periods=30, freq="D")
    equity = pd.Series(1000.0, index=index)
    with pytest.raises(ValueError, match=r"choose a longer period or a longer interval \(for example 1h or 1d\)"):
        _study(equity, equity, np.zeros(30))
