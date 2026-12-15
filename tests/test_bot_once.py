# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Single-cycle bot for GitHub Actions: state persisted between one run and the next."""

import json

import pytest

import utils.data_fetcher as df_mod
from execution.broker import STATUS_REJECTED, PaperBroker
from execution.reconcile import reconcile_broker
from tools import bot_once


# --------------------------------------------------- Broker state
def test_paper_broker_state_round_trip():
    b = PaperBroker(initial_cash=10_000, fee_bps=7)
    b.submit_order("BTC-USD", "BUY", 0.05, 60_000)
    b.submit_order("BTC-USD", "SELL", 0.02, 62_000)
    with pytest.raises(ValueError):
        b.submit_order("BTC-USD", "BUY", 100, 60_000)
    b.mark_price("BTC-USD", 61_000)
    state = json.loads(json.dumps(b.to_state()))          # goes through JSON as on disk
    c = PaperBroker.from_state(state)
    assert c.get_account() == b.get_account()
    assert c.rejected_count == 1 and c.rejected_orders[0].status == STATUS_REJECTED
    assert reconcile_broker(c).ok
    c.submit_order("BTC-USD", "SELL", 0.03, 63_000)        # the ledger continues
    assert reconcile_broker(c).ok and c.get_position("BTC-USD") == pytest.approx(0, abs=1e-12)


def test_from_state_rejects_inconsistent_ledger():
    b = PaperBroker(initial_cash=1_000, fee_bps=0)
    b.submit_order("X", "BUY", 1, 100)
    state = b.to_state()
    state["cash"] = 5_000                                  # cash that does not match the orders
    with pytest.raises(ValueError, match="cash"):
        PaperBroker.from_state(state)


@pytest.mark.parametrize("change", [
    lambda st: st.update(version=2),
    lambda st: st["orders"][0].update(quantity=-1),                    # consistent but meaningless
    lambda st: st["orders"][0].update(side="HOLD"),
    lambda st: st["last_prices"].update(X=-5),
])
def test_from_state_rejects_invalid_values(change):
    b = PaperBroker(initial_cash=1_000, fee_bps=0)
    b.submit_order("X", "BUY", 1, 100)
    b.mark_price("X", 101)
    state = json.loads(json.dumps(b.to_state()))
    change(state)
    with pytest.raises(ValueError):
        PaperBroker.from_state(state)


# ------------------------------------------------------ Single cycle
@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_SOURCE", "mock")
    monkeypatch.setenv("SYMBOL", "BTC-USD")
    monkeypatch.setenv("DATA_INTERVAL", "1h")
    monkeypatch.setenv("DATA_PERIOD", "60d")
    monkeypatch.setenv("INITIAL_CAPITAL", "10000")
    return tmp_path / "state"


def test_first_run_creates_state(env):
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    assert status["mode"] == "github-actions" and status["cycles"] == 1
    assert status["running"] is True and status["symbol"] == "BTC-USD"
    assert status["last_signal"]["action"] in {"BUY", "SELL", "HOLD"}
    assert (env / "broker.json").exists()
    logs = json.loads((env / "logs.json").read_text())
    assert logs and {"timestamp", "level", "message"} <= set(logs[0])
    assert (env / "equity.csv").read_text().count("\n") == 2  # header + one row


def test_state_carries_over_between_runs(env):
    for _ in range(3):
        assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    assert status["cycles"] == 3
    first = status["started_at"]
    bot_once.main(["--state-dir", str(env)])
    assert json.loads((env / "status.json").read_text())["started_at"] == first
    assert (env / "equity.csv").read_text().count("\n") == 5
    broker = PaperBroker.from_state(json.loads((env / "broker.json").read_text()))
    assert reconcile_broker(broker).ok


def test_same_candle_is_not_evaluated_again_in_the_next_run(env, monkeypatch):
    # Without a VM: the evaluation key passes through status.json (last_signal.signal_key).
    import pandas as pd

    import core.engine as engine_mod

    now = {"t": pd.Timestamp("2026-11-30 10:17:00")}
    monkeypatch.setattr(df_mod, "utc_now", lambda: now["t"])
    calls = {"n": 0}
    original = engine_mod.MovingAverageCrossover.generate_signals

    def counted(self, data):
        calls["n"] += 1
        return original(self, data)

    monkeypatch.setattr(engine_mod.MovingAverageCrossover, "generate_signals", counted)
    assert bot_once.main(["--state-dir", str(env)]) == 0
    first = json.loads((env / "status.json").read_text())["last_signal"]
    assert calls["n"] == 1 and first["signal_reused"] is False
    assert first["timestamp"] == "2026-11-30T09:00:00"           # the 10:00 candle is forming
    now["t"] += pd.Timedelta(minutes=30)                          # same candle
    assert bot_once.main(["--state-dir", str(env)]) == 0
    second = json.loads((env / "status.json").read_text())["last_signal"]
    assert calls["n"] == 1 and second["signal_reused"] is True
    assert second["signal_key"] == first["signal_key"] and second["signal"] == first["signal"]
    now["t"] += pd.Timedelta(hours=1)                             # new candle
    assert bot_once.main(["--state-dir", str(env)]) == 0
    third = json.loads((env / "status.json").read_text())["last_signal"]
    assert calls["n"] == 2 and third["timestamp"] == "2026-11-30T10:00:00"


def test_logs_are_bounded(env, monkeypatch):
    monkeypatch.setattr(bot_once, "MAX_LOGS", 5)
    for _ in range(4):
        bot_once.main(["--state-dir", str(env)])
    assert len(json.loads((env / "logs.json").read_text())) == 5


def test_disabled_bot_skips_the_cycle(env, monkeypatch):
    bot_once.main(["--state-dir", str(env)])
    monkeypatch.setenv("BOT_ENABLED", "false")
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    assert status["running"] is False and status["cycles"] == 1


def test_mock_fallback_blocks_orders_and_is_recorded(env, monkeypatch):
    monkeypatch.setenv("DATA_SOURCE", "yahoo")
    monkeypatch.setattr(df_mod, "fetch_yahoo", lambda *a, **k: (_ for _ in ()).throw(df_mod.DataFetchError("no")))
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    assert status["data"]["fallback"] is True and status["last_signal"]["order"] is None
    assert "mock" in status["data"]["orders_blocked"]


def test_cycle_error_exits_1_but_saves_state(env, monkeypatch):
    bot_once.main(["--state-dir", str(env)])
    from core.engine import TradingEngine

    monkeypatch.setattr(TradingEngine, "run_cycle", lambda self: (_ for _ in ()).throw(RuntimeError("broken")))
    assert bot_once.main(["--state-dir", str(env)]) == 1
    status = json.loads((env / "status.json").read_text())
    assert "broken" in status["last_error"] and status["cycles"] == 1


def _open_position(env, qty=0.1, price=60_000.0):
    env.mkdir(parents=True, exist_ok=True)
    b = PaperBroker(initial_cash=10_000, fee_bps=5)
    b.submit_order("BTC-USD", "BUY", qty, price)
    b.mark_price("BTC-USD", price)
    (env / "broker.json").write_text(json.dumps(b.to_state()))
    return b.get_account()


def test_fallback_does_not_mark_the_account_at_mock_prices(env, monkeypatch):
    # With Yahoo down the price is that of the mock series (~100): the account must not change value.
    before = _open_position(env)
    monkeypatch.setenv("DATA_SOURCE", "yahoo")
    monkeypatch.setattr(df_mod, "fetch_yahoo", lambda *a, **k: (_ for _ in ()).throw(df_mod.DataFetchError("no")))
    assert bot_once.main(["--state-dir", str(env)]) == 0
    broker = json.loads((env / "broker.json").read_text())
    assert broker["last_prices"] == {"BTC-USD": 60_000.0}
    status = json.loads((env / "status.json").read_text())
    assert status["account"]["equity"] == before["equity"]
    assert not (env / "equity.csv").exists()          # no row with a fake price


@pytest.mark.parametrize("damage", ["tamper", "status", "broker"])
def test_corrupted_state_is_reported_and_not_reset(env, damage):
    assert bot_once.main(["--state-dir", str(env)]) == 0
    broker_before = (env / "broker.json").read_text()
    if damage == "tamper":
        st = json.loads(broker_before); st["cash"] += 100
        (env / "broker.json").write_text(json.dumps(st))
        broker_before = (env / "broker.json").read_text()
    elif damage == "status":
        (env / "status.json").write_text("{not json")
    else:
        (env / "broker.json").write_text("{broken")
        broker_before = "{broken"
    assert bot_once.main(["--state-dir", str(env)]) == 1
    assert (env / "broker.json").read_text() == broker_before    # the account does not restart from zero
    status = json.loads((env / "status.json").read_text())
    assert "Invalid saved state" in status["last_error"] and status["running"] is False
    logs = json.loads((env / "logs.json").read_text())
    assert any("Invalid saved state" in l["message"] for l in logs)


@pytest.mark.parametrize("damage", [
    lambda st: [1, 2],                                   # valid JSON but not an object
    lambda st: "state",
    lambda st: {**st, "cycles": "abc"},
    lambda st: {**st, "cycles": None},
    lambda st: {**st, "cycles": True},
    lambda st: {**st, "cycles": "12"},
    lambda st: {**st, "cycles": 3.7},
    lambda st: {**st, "cycles": -5},
    lambda st: {**st, "last_rejection": 5},
    lambda st: {**st, "last_rejection": "BUY"},
])
def test_status_with_wrong_shape_is_reported_and_not_fatal(env, damage):
    # status.json readable but of the wrong shape: the error must be written in the state (exit 1),
    # the program must not die leaving the last good state on the page.
    assert bot_once.main(["--state-dir", str(env)]) == 0
    broker_before = (env / "broker.json").read_text()
    good = json.loads((env / "status.json").read_text())
    (env / "status.json").write_text(json.dumps(damage(good)))
    assert bot_once.main(["--state-dir", str(env)]) == 1
    assert (env / "broker.json").read_text() == broker_before
    status = json.loads((env / "status.json").read_text())
    assert "Invalid saved state" in status["last_error"] and status["running"] is False
    assert "status.json" in status["last_error"]
    logs = json.loads((env / "logs.json").read_text())
    assert any("Invalid saved state" in l["message"] for l in logs)


@pytest.mark.parametrize("content", ["{broken", '{"a": 1}', '"text"'])
def test_corrupted_logs_do_not_stop_the_cycle(env, content):
    # logs.json unreadable with good state and configuration: the cycle runs, the log
    # registry restarts empty with a warning and the run does not fail after already operating.
    assert bot_once.main(["--state-dir", str(env)]) == 0
    (env / "logs.json").write_text(content)
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    assert status["cycles"] == 2 and status["last_error"] is None
    logs = json.loads((env / "logs.json").read_text())
    assert isinstance(logs, list) and logs
    assert any("logs.json" in l["message"] and l["level"] == "WARNING" for l in logs)
    assert (env / "equity.csv").read_text().count("\n") == 3


@pytest.mark.parametrize("content", ["{}", "[]", "null", "0", "false", '""'])
def test_empty_but_valid_broker_json_is_not_a_fresh_start(env, content):
    # A broker.json that exists is always a state to load: «empty» does not mean «new account».
    assert bot_once.main(["--state-dir", str(env)]) == 0
    (env / "broker.json").write_text(content)
    assert bot_once.main(["--state-dir", str(env)]) == 1
    assert (env / "broker.json").read_text() == content
    status = json.loads((env / "status.json").read_text())
    assert "Invalid saved state" in status["last_error"] and status["cycles"] == 1


def _last_close(monkeypatch, close):
    orig = df_mod.MarketDataFetcher.get_ohlcv_with_info

    def fake(self, symbol, period, interval):
        df, info = orig(self, symbol, period, interval)
        df = df.copy()
        df.iloc[-1, df.columns.get_loc("close")] = close
        return df, info

    monkeypatch.setattr(df_mod.MarketDataFetcher, "get_ohlcv_with_info", fake)


@pytest.mark.parametrize("close", [0.0, -5.0, float("nan")])
def test_invalid_price_fails_the_run_and_keeps_the_state_loadable(env, monkeypatch, close):
    _open_position(env)
    import core.engine as engine_mod

    monkeypatch.setattr(engine_mod.MovingAverageCrossover, "latest_signal",
                        lambda self, data: {"timestamp": "t", "close": 1.0, "signal": 0, "action": "SELL"})
    with monkeypatch.context() as m:
        _last_close(m, close)
        assert bot_once.main(["--state-dir", str(env)]) == 1
    status = json.loads((env / "status.json").read_text())
    assert "Invalid last bar price" in status["last_error"]
    broker = PaperBroker.from_state(json.loads((env / "broker.json").read_text()))
    assert broker.last_prices == {"BTC-USD": 60_000.0} and broker.rejected_count == 0
    assert bot_once.main(["--state-dir", str(env)]) == 0          # the next cycle restarts
    assert json.loads((env / "status.json").read_text())["last_error"] is None


def test_unloadable_broker_state_is_not_written(env, monkeypatch):
    # Last defense: if the state just produced does not reload, broker.json stays what it was before.
    assert bot_once.main(["--state-dir", str(env)]) == 0
    before = (env / "broker.json").read_text()
    from core.engine import TradingEngine

    def corrupt(self):
        self.broker.place_order("BTC-USD", "BUY", 0.001, 50_000.0)   # real order, then broken state
        self.broker.last_prices["BTC-USD"] = 0.0
        return {}

    monkeypatch.setattr(TradingEngine, "run_cycle", corrupt)
    assert bot_once.main(["--state-dir", str(env)]) == 1
    assert (env / "broker.json").read_text() == before
    status = json.loads((env / "status.json").read_text())
    assert "Broker state not saved" in status["last_error"]
    # The account shown is the one left on disk, not the in-memory one never saved.
    assert status["account"] == PaperBroker.from_state(json.loads(before)).get_account()
    assert status["broker_saved"] is False
    assert "last_prices" in status["last_error"]
    logs = json.loads((env / "logs.json").read_text())
    assert any("Broker state not saved" in l["message"] and l["level"] == "ERROR" for l in logs)


def test_status_says_broker_saved_on_a_normal_run(env):
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    assert status["broker_saved"] is True
    saved = PaperBroker.from_state(json.loads((env / "broker.json").read_text())).get_account()
    assert status["account"] == saved


@pytest.mark.parametrize("signal,side,outcome", [
    (0, "SELL", "executed"),        # sell of the open position: filled in memory
    (1, "BUY", "rejected"),        # buy beyond the cash: rejected in memory
])
def test_unsaved_order_is_not_reported_as_done(env, monkeypatch, signal, side, outcome):
    # New state that cannot be reloaded: the page shows the account on disk, and the cycle's order
    # (only in memory) does not appear as done.
    _open_position(env, qty=0.01)
    if signal == 1:                 # no open position, so the BUY is attempted
        b = PaperBroker.from_state(json.loads((env / "broker.json").read_text()))
        b.place_order("BTC-USD", "SELL", 0.01, 60_000.0)
        (env / "broker.json").write_text(json.dumps(b.to_state()))
    before = (env / "broker.json").read_text()
    saved_account = PaperBroker.from_state(json.loads(before)).get_account()
    import core.engine as engine_mod
    from core.engine import TradingEngine

    monkeypatch.setenv("TRADE_QUANTITY", "0.01" if signal == 0 else "1000000")
    monkeypatch.setattr(engine_mod.MovingAverageCrossover, "latest_signal",
                        lambda self, data: {"timestamp": "t", "close": 1.0, "signal": signal, "action": side})
    original = TradingEngine.run_cycle

    def run_then_corrupt(self):
        sig = original(self)
        self.broker.last_prices["BTC-USD"] = 0.0
        return sig

    monkeypatch.setattr(TradingEngine, "run_cycle", run_then_corrupt)
    assert bot_once.main(["--state-dir", str(env)]) == 1
    assert (env / "broker.json").read_text() == before
    status = json.loads((env / "status.json").read_text())
    assert status["broker_saved"] is False
    assert status["account"]["positions"] == saved_account["positions"]
    assert status["account"]["cash"] == saved_account["cash"]
    assert status["account"]["order_counts"] == saved_account["order_counts"]
    sig = status["last_signal"]
    assert sig["action"] == "HOLD" and "not saved" in sig["skipped"] and side in sig["skipped"]
    assert f"{outcome} in memory" in sig["skipped"]
    assert sig["order"] is None and sig["order_saved"] is False      # no «filled» on the page
    assert side in status["last_error"] and "not saved" in status["last_error"]
    assert status["params"]["fee_bps"] == 5.0
    assert not (env / "equity.csv").exists()


@pytest.mark.parametrize("unsaved", [True, False])
def test_last_rejection_follows_the_saved_broker(env, monkeypatch, unsaved):
    # The memory of the rejected BUY goes with the account: if broker.json is not rewritten, in status.json
    # the previous one stays (this cycle's rejection exists only in memory).
    _open_position(env, qty=0.01)
    b = PaperBroker.from_state(json.loads((env / "broker.json").read_text()))
    b.place_order("BTC-USD", "SELL", 0.01, 60_000.0)          # no position: the BUY is attempted
    (env / "broker.json").write_text(json.dumps(b.to_state()))
    previous = ["BUY", 777.0, 1.0]                            # different key: the BUY really goes out
    (env / "status.json").write_text(json.dumps({"cycles": 4, "last_rejection": previous}))
    import core.engine as engine_mod
    from core.engine import TradingEngine

    monkeypatch.setenv("TRADE_QUANTITY", "1000000")
    monkeypatch.setattr(engine_mod.MovingAverageCrossover, "latest_signal",
                        lambda self, data: {"timestamp": "t", "close": 1.0, "signal": 1, "action": "BUY"})
    original = TradingEngine.run_cycle

    def run_then_corrupt(self):
        sig = original(self)
        if unsaved:
            self.broker.last_prices["BTC-USD"] = 0.0
        return sig

    monkeypatch.setattr(TradingEngine, "run_cycle", run_then_corrupt)
    assert bot_once.main(["--state-dir", str(env)]) == (1 if unsaved else 0)
    status = json.loads((env / "status.json").read_text())
    assert status["broker_saved"] is (not unsaved)
    if unsaved:
        assert status["last_rejection"] == previous
    else:
        side, qty, cash, price, fee, slippage = status["last_rejection"]    # from the cycle's memory
        assert (side, qty) == ("BUY", 1_000_000.0) and cash == pytest.approx(b.get_account()["cash"])
        assert price > 0 and (fee, slippage) == (5.0, 0.0)
        assert PaperBroker.from_state(json.loads((env / "broker.json").read_text())).rejected_count == 1


def test_status_failure_still_writes_status_and_logs(env, monkeypatch):
    assert bot_once.main(["--state-dir", str(env)]) == 0
    from core.engine import TradingEngine

    def broken(self):
        raise RuntimeError("broken state")

    monkeypatch.setattr(TradingEngine, "status", broken)
    assert bot_once.main(["--state-dir", str(env)]) == 1
    status = json.loads((env / "status.json").read_text())
    assert "broken state" in status["last_error"] and status["mode"] == "github-actions"
    assert status["cycles"] == 2 and status["broker_saved"] is True
    saved = PaperBroker.from_state(json.loads((env / "broker.json").read_text()))
    assert status["account"] == saved.get_account()
    logs = json.loads((env / "logs.json").read_text())
    assert any("broken state" in l["message"] and l["level"] == "ERROR" for l in logs)
    assert (env / "equity.csv").read_text().count("\n") == 2      # no row for the failed run


# Orders suspended for a long time -> red run
def _yahoo_down(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE", "yahoo")
    monkeypatch.setattr(df_mod, "fetch_yahoo", lambda *a, **k: (_ for _ in ()).throw(df_mod.DataFetchError("no")))


def _blocked_cycles(env):
    return json.loads((env / "status.json").read_text())["blocked_cycles"]


def test_six_blocked_cycles_in_a_row_exit_with_the_dedicated_code(env, monkeypatch, capsys):
    _yahoo_down(monkeypatch)
    for n in range(1, bot_once.BLOCKED_CYCLES_LIMIT):
        assert bot_once.main(["--state-dir", str(env)]) == 0
        assert _blocked_cycles(env) == n
    assert "::error::" not in capsys.readouterr().out
    assert bot_once.main(["--state-dir", str(env)]) == bot_once.BLOCKED_EXIT_CODE == 3
    status = json.loads((env / "status.json").read_text())
    assert status["blocked_cycles"] == 6 and status["cycles"] == 6 and status["last_error"] is None
    assert (env / "broker.json").exists()                                 # the state is saved anyway
    out = capsys.readouterr().out.splitlines()
    errors = [line for line in out if line.startswith("::error::")]
    assert len(errors) == 1 and "6 cycles" in errors[0] and "mock" in errors[0]
    logs = json.loads((env / "logs.json").read_text())
    assert any("6 cycles" in l["message"] and l["level"] == "ERROR" for l in logs)
    # Then only a warning (no email every hour); the first valid cycle resets the counter.
    assert bot_once.main(["--state-dir", str(env)]) == 0 and _blocked_cycles(env) == 7
    out = capsys.readouterr().out.splitlines()
    assert not [line for line in out if line.startswith("::error::")]
    assert [line for line in out if line.startswith("::warning::") and "7 cycles" in line]
    monkeypatch.setenv("DATA_SOURCE", "mock")                             # data of the requested source
    assert bot_once.main(["--state-dir", str(env)]) == 0 and _blocked_cycles(env) == 0


@pytest.mark.parametrize("before, code", [(28, 0), (29, 3), (52, 0), (53, 3)])
def test_red_run_again_every_24_blocked_cycles(env, monkeypatch, before, code):
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    (env / "status.json").write_text(json.dumps({**status, "blocked_cycles": before}))
    _yahoo_down(monkeypatch)
    assert bot_once.main(["--state-dir", str(env)]) == code and _blocked_cycles(env) == before + 1


def test_blocked_for_six_cycles_with_unsaved_broker_exits_with_1(env, monkeypatch):
    # The error takes precedence over the suspended-orders warning.
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    (env / "status.json").write_text(json.dumps({**status, "blocked_cycles": 5}))
    _yahoo_down(monkeypatch)
    from core.engine import TradingEngine

    original = TradingEngine.run_cycle

    def run_then_corrupt(self):
        sig = original(self)
        self.broker.last_prices["BTC-USD"] = 0.0
        return sig

    monkeypatch.setattr(TradingEngine, "run_cycle", run_then_corrupt)
    assert bot_once.main(["--state-dir", str(env)]) == 1
    status = json.loads((env / "status.json").read_text())
    assert status["blocked_cycles"] == 6 and status["broker_saved"] is False


@pytest.mark.parametrize("bad", ["3", -1, 2.5, False, None, [6]])
def test_invalid_blocked_counter_restarts_from_zero_with_a_warning(env, monkeypatch, bad):
    # The counter is only a warning: a damaged value must not stop the bot.
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = json.loads((env / "status.json").read_text())
    (env / "status.json").write_text(json.dumps({**status, "blocked_cycles": bad}))
    _yahoo_down(monkeypatch)
    assert bot_once.main(["--state-dir", str(env)]) == 0 and _blocked_cycles(env) == 1
    status = json.loads((env / "status.json").read_text())
    assert status["cycles"] == 2 and status["last_error"] is None
    logs = json.loads((env / "logs.json").read_text())
    assert any("blocked_cycles" in l["message"] and l["level"] == "WARNING" for l in logs)


def test_blocked_counter_is_unchanged_when_the_bot_is_disabled_or_the_cycle_fails(env, monkeypatch):
    _yahoo_down(monkeypatch)
    for _ in range(6):
        bot_once.main(["--state-dir", str(env)])
    monkeypatch.setenv("BOT_ENABLED", "false")
    assert bot_once.main(["--state-dir", str(env)]) == 0 and _blocked_cycles(env) == 6
    monkeypatch.setenv("BOT_ENABLED", "true")
    from core.engine import TradingEngine

    monkeypatch.setattr(TradingEngine, "run_cycle", lambda self: (_ for _ in ()).throw(RuntimeError("broken")))
    assert bot_once.main(["--state-dir", str(env)]) == 1 and _blocked_cycles(env) == 6


def test_valid_cycle_starts_the_counter_at_zero_and_old_states_count_from_zero(env, monkeypatch):
    assert bot_once.main(["--state-dir", str(env)]) == 0 and _blocked_cycles(env) == 0
    status = json.loads((env / "status.json").read_text())
    del status["blocked_cycles"]                                          # state of an earlier version
    (env / "status.json").write_text(json.dumps(status))
    _yahoo_down(monkeypatch)
    assert bot_once.main(["--state-dir", str(env)]) == 0 and _blocked_cycles(env) == 1


def test_annotation_escapes_newlines_and_percent():
    assert bot_once._annotation("a\n::warning::b\r%c") == "a%0A::warning::b%0D%25c"


def test_log_lines_cannot_become_workflow_commands(monkeypatch, capsys):
    # Everything the cycle writes (logs included) sits between ::stop-commands:: and the token that re-enables
    # the commands: an «::error::» line inside a reason does not become a command. The bot's
    # annotations come after, with newlines and % protected.
    def fake_run(state_dir, enabled, annotations=None):
        print("Orders suspended: x\n::error::injected")
        annotations.append(("error", "line 1\n::warning::line 2"))
        return 3

    monkeypatch.setattr(bot_once, "run", fake_run)
    assert bot_once.main(["--state-dir", "ignored"]) == 3
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("::stop-commands::")
    token = out[0].split("::")[2]
    assert len(token) >= 32
    resume = out.index(f"::{token}::")
    assert out.index("::error::injected") < resume
    assert out[resume + 1:] == ["::error::line 1%0A::warning::line 2"]


def test_unexpected_error_is_logged_while_commands_are_off(monkeypatch, capsys, caplog):
    # An uncaught exception would print the traceback after «::<token>::», with the commands re-enabled:
    # main writes it in the logs with the commands off and exits with 1.
    monkeypatch.setattr(bot_once, "run",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("broken\n::error::injected")))
    with caplog.at_level("ERROR"):
        assert bot_once.main(["--state-dir", "ignored"]) == 1
    out = capsys.readouterr().out.splitlines()
    token = out[0].split("::")[2]
    assert out[-1] == f"::{token}::"
    hits = [r for r in caplog.records if r.levelname == "ERROR" and r.exc_info]
    assert len(hits) == 1 and "broken" in str(hits[0].exc_info[1])


def test_status_account_has_realized_and_unrealized_pnl(env):
    _open_position(env)                                       # state written without the new fields
    assert bot_once.main(["--state-dir", str(env)]) == 0
    acct = json.loads((env / "status.json").read_text())["account"]
    assert acct["realized_pnl"] + acct["unrealized_pnl"] == pytest.approx(acct["pnl"], abs=0.01)


def test_quality_block_of_new_buys_is_not_a_blocked_cycle(env, monkeypatch, capsys):
    """DATA_QUALITY_BLOCK suspends only new BUYs (exits pass): the bot operates, blocked_cycles stays 0."""
    import core.engine as engine_mod
    from utils.candle_checks import report_skeleton

    monkeypatch.setenv("DATA_QUALITY_BLOCK", "true")
    broken = {**report_skeleton("1h", "crypto"), "ok": False, "bars": 10, "nonpositive_prices": 0,
              "high_below_low": 1, "errors": ["1 candle with high < low"]}
    monkeypatch.setattr(engine_mod, "validate_ohlcv", lambda *a, **k: dict(broken))
    for _ in range(bot_once.BLOCKED_CYCLES_LIMIT + 1):
        assert bot_once.main(["--state-dir", str(env)]) == 0
        status = json.loads((env / "status.json").read_text())
        assert "invalid candles" in status["last_signal"]["orders_blocked"]
        assert status["blocked_cycles"] == 0
    assert "::error::" not in capsys.readouterr().out


def test_quality_block_with_a_real_block_still_counts(env, monkeypatch):
    import core.engine as engine_mod
    from utils.candle_checks import report_skeleton

    _yahoo_down(monkeypatch)
    monkeypatch.setenv("DATA_QUALITY_BLOCK", "true")
    broken = {**report_skeleton("1h", "crypto"), "ok": False, "bars": 10, "errors": ["1 candle with high < low"]}
    monkeypatch.setattr(engine_mod, "validate_ohlcv", lambda *a, **k: dict(broken))
    for n in (1, 2):
        assert bot_once.main(["--state-dir", str(env)]) == 0
        assert _blocked_cycles(env) == n


# ------------------------------------------------ Recent gaps and block of new BUYs
def _recent_gap_everywhere(monkeypatch):
    """Every recent-gap check finds a gap in the last hour (the mock has none)."""
    import core.engine as engine_mod

    fake = {"window_minutes": 60, "since": "2026-12-09T09:00:00", "gaps": 1,
            "last": {"from": "2026-12-09T08:00:00", "to": "2026-12-09T10:00:00"}}
    monkeypatch.setattr(engine_mod, "recent_gaps", lambda *a, **k: dict(fake))


def _status(env):
    return json.loads((env / "status.json").read_text())


def test_quality_blocked_since_survives_between_runs(env, monkeypatch, capsys):
    monkeypatch.setenv("DATA_QUALITY_BLOCK", "true")
    _recent_gap_everywhere(monkeypatch)
    assert bot_once.main(["--state-dir", str(env)]) == 0
    first = _status(env)
    since = first["quality_blocked_since"]
    assert since and first["data"]["quality"]["blocked_since"] == since
    assert first["data"]["quality"]["block_reasons"] == ["recent_gaps"]
    assert "gaps in the candles of the last hour" in first["last_signal"]["orders_blocked"]
    assert first["blocked_cycles"] == 0 and first["quality_alerted_at"] is None
    assert bot_once.main(["--state-dir", str(env)]) == 0
    second = _status(env)
    assert second["quality_blocked_since"] == since and second["data"]["quality"]["blocked_since"] == since
    assert second["blocked_cycles"] == 0
    out = capsys.readouterr().out
    assert "::error::" not in out and "more than 2 hours" not in out
    # no more gaps: the block ends and blocked_since resets
    monkeypatch.undo()
    monkeypatch.setenv("DATA_SOURCE", "mock")
    monkeypatch.setenv("SYMBOL", "BTC-USD")
    monkeypatch.setenv("DATA_INTERVAL", "1h")
    monkeypatch.setenv("DATA_PERIOD", "60d")
    monkeypatch.setenv("DATA_QUALITY_BLOCK", "true")
    assert bot_once.main(["--state-dir", str(env)]) == 0
    third = _status(env)
    assert third["quality_blocked_since"] is None and third["data"]["quality"]["block_reasons"] == []


def test_quality_alert_after_two_hours_is_a_yellow_warning(env, monkeypatch, capsys):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setenv("DATA_QUALITY_BLOCK", "true")
    _recent_gap_everywhere(monkeypatch)
    assert bot_once.main(["--state-dir", str(env)]) == 0
    capsys.readouterr()
    status = _status(env)
    old = (datetime.now(timezone.utc) - timedelta(hours=3)).replace(tzinfo=None).isoformat()
    (env / "status.json").write_text(json.dumps({**status, "quality_blocked_since": old}))
    assert bot_once.main(["--state-dir", str(env)]) == 0           # yellow warning, not a red run
    out = capsys.readouterr().out
    assert "::warning::" in out and "new BUYs suspended for more than 2 hours because of candle quality" in out
    assert "::error::" not in out
    status = _status(env)
    assert status["quality_blocked_since"] == old + "+00:00" and status["blocked_cycles"] == 0
    assert status["quality_alerted_at"].endswith("+00:00")
    logs = json.loads((env / "logs.json").read_text())
    assert any(l["level"] == "ERROR" and "more than 2 hours" in l["message"] for l in logs)
    # the run after (an hour later) does not repeat the warning: the next one in 2 hours
    assert bot_once.main(["--state-dir", str(env)]) == 0
    assert "more than 2 hours" not in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["bogus", 5, ["x"]])
def test_invalid_quality_blocked_since_restarts_with_a_warning(env, monkeypatch, capsys, bad):
    monkeypatch.setenv("DATA_QUALITY_BLOCK", "true")
    _recent_gap_everywhere(monkeypatch)
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = _status(env)
    (env / "status.json").write_text(json.dumps({**status, "quality_blocked_since": bad}))
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = _status(env)
    assert isinstance(status["quality_blocked_since"], str) and status["quality_blocked_since"] != bad
    assert "quality_blocked_since" in capsys.readouterr().out


def test_quality_block_keys_only_with_the_block_on(env):
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = _status(env)
    assert "quality_blocked_since" not in status and "quality_alerted_at" not in status


@pytest.mark.parametrize("bad_data", ["x", 5, {"quality": "x"}, {"quality": {"block_reasons": "x"}},
                                      {"quality": {"block_reasons": ["bogus"]}}])
def test_malformed_saved_quality_restarts_from_zero_with_a_warning(env, monkeypatch, capsys, bad_data):
    """data / data.quality / block_reasons unreadable in status.json: it restarts from zero with a ::warning::."""
    monkeypatch.setenv("DATA_QUALITY_BLOCK", "true")
    assert bot_once.main(["--state-dir", str(env)]) == 0
    status = _status(env)
    (env / "status.json").write_text(json.dumps({**status, "data": bad_data}))
    capsys.readouterr()
    assert bot_once.main(["--state-dir", str(env)]) == 0
    out = capsys.readouterr().out
    assert "::warning::" in out and "restarts from zero" in out
    rewritten = _status(env)
    assert rewritten["cycles"] == status["cycles"] + 1 and isinstance(rewritten["data"], dict)
    assert rewritten["written_at"] != status["written_at"]
    assert bot_once.main(["--state-dir", str(env)]) == 0
    assert _status(env)["cycles"] == status["cycles"] + 2


# ------------------------------------------------- Strategy in the logs
@pytest.mark.parametrize("strategy, params, expected", [
    ("", "", "Bot strategy: 'moving_average_crossover', parameters short_window=20, long_window=50"),
    ("rsi_macd_fuzzy", '{"rsi_window": 7}',
     "Bot strategy: 'rsi_macd_fuzzy', parameters rsi_window=7, macd_fast=12, macd_slow=26, macd_signal=9, sto_k=14, "
     "sto_smooth=3, norm_window=50, rsi_low=30.0, rsi_med=50.0, rsi_high=70.0, sto_low=20.0, sto_med=50.0, sto_high=80.0, "
     "sigma=1.0, threshold=0.1"),
])
def test_logs_say_which_strategy_runs_like_the_loop(env, monkeypatch, strategy, params, expected):
    """Even without a VM the logs say which strategy runs: the same INFO line as `_loop`, right after the engine."""
    monkeypatch.setenv("STRATEGY", strategy)
    monkeypatch.setenv("STRATEGY_PARAMS", params)
    monkeypatch.setenv("SHORT_WINDOW", "20")
    monkeypatch.setenv("LONG_WINDOW", "50")
    assert bot_once.main(["--state-dir", str(env)]) == 0
    logs = json.loads((env / "logs.json").read_text())
    lines = [l for l in logs if l["message"].startswith("Bot strategy: ")]
    assert [(l["level"], l["message"]) for l in lines] == [("INFO", expected)]
    # Same line as the continuous cycle (`_loop`), from the same strategy.
    from config import Settings
    from core.engine import TradingEngine, strategy_log_line
    assert strategy_log_line(TradingEngine(Settings())) == expected
