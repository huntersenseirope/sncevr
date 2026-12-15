# free signals: https://194-242-56-10.sslip.io/m/gh
"""Numeric configuration values: a non-finite value is an error at startup, not an error of the cycle."""

import json

import pytest

from config import Settings
from tools import bot_once

FLOAT_SETTINGS = ["POSITION_SIZE_PCT", "TRADE_QUANTITY", "INITIAL_CAPITAL"]


@pytest.mark.parametrize("name", FLOAT_SETTINGS)
@pytest.mark.parametrize("raw", ["nan", "NaN", "inf", "-inf", "Infinity", "-Infinity"])
def test_non_finite_values_are_rejected_at_startup(monkeypatch, name, raw):
    monkeypatch.setenv(name, raw)
    with pytest.raises(ValueError) as exc:
        Settings()
    assert type(exc.value) is ValueError and name in str(exc.value) and "finite" in str(exc.value)


@pytest.mark.parametrize("raw", ["0", "-100", "0.5", "0.999", "1000000000001", "2e12", "nan", "inf"])
def test_initial_capital_within_the_api_limits(monkeypatch, raw):
    # Same limits as /api/backtest (1 to 1e12): the params of /api/status stay valid there.
    monkeypatch.setenv("INITIAL_CAPITAL", raw)
    with pytest.raises(ValueError) as exc:
        Settings()
    assert str(exc.value) == (f"INITIAL_CAPITAL must be a finite number between 1 and 1e12, "
                              f"received {float(raw)!r}")


@pytest.mark.parametrize("raw,expected", [("1", 1.0), ("1e12", 1e12), ("10000", 10_000.0)])
def test_initial_capital_limits_are_inclusive(monkeypatch, raw, expected):
    monkeypatch.setenv("INITIAL_CAPITAL", raw)
    assert Settings().initial_capital == expected


@pytest.mark.parametrize("name,raw,expected", [
    ("POSITION_SIZE_PCT", "-5", -5.0),        # limited to 0-100 by the sizer, as before
    ("POSITION_SIZE_PCT", "150", 150.0),
    ("TRADE_QUANTITY", "-1", -1.0),           # <= 0: the percentage is used, as before
    ("TRADE_QUANTITY", "0.25", 0.25),
    ("INITIAL_CAPITAL", "2500.5", 2500.5),
    ("POSITION_SIZE_PCT", "abc", 100.0),      # non-numeric: the default, as before
    ("TRADE_QUANTITY", "", 0.0),
])
def test_finite_values_behave_as_before(monkeypatch, name, raw, expected):
    monkeypatch.setenv(name, raw)
    assert getattr(Settings(), name.lower()) == expected


@pytest.mark.parametrize("name", FLOAT_SETTINGS)
def test_bot_once_reports_non_finite_settings(monkeypatch, tmp_path, name):
    monkeypatch.setenv("DATA_SOURCE", "mock")
    monkeypatch.setenv(name, "nan")
    state = tmp_path / "state"
    assert bot_once.main(["--state-dir", str(state)]) == 1
    status = json.loads((state / "status.json").read_text())
    assert "Invalid configuration" in status["last_error"] and name in status["last_error"]
    assert not (state / "broker.json").exists()
