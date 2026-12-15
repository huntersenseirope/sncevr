"""
The bot's rules in `config/bot.json`, read by `config.py` with the order defaults → file →
environment variable (the environment wins). No network: the test files are in a temporary folder and
`tests/conftest.py` forces `BOT_RULES_FILE=off`, so the real file of the repo does not change the other tests.
"""

import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import config
import main
from config import BOT_RULE_KEYS, Settings
from core.engine import TradingEngine
from utils.data_fetcher import MarketDataFetcher

ROOT = Path(__file__).resolve().parent.parent

# Today's values (written by hand, not read from the code): without a file or environment the configuration is this.
EXPECTED_DEFAULTS = {
    "SYMBOL": "BTC-USD", "DATA_PERIOD": "5d", "DATA_INTERVAL": "5m", "LOOP_INTERVAL_SECONDS": 60,
    "STRATEGY": "moving_average_crossover", "STRATEGY_PARAMS": {}, "SHORT_WINDOW": 20, "LONG_WINDOW": 50,
    "INITIAL_CAPITAL": 10000.0, "FEE_BPS": 5.0, "SLIPPAGE_BPS": 0.0, "POSITION_SIZE_PCT": 100.0,
    "TRADE_QUANTITY": 0.0, "SIZER": "auto", "SIZER_RISK_PCT": 1.0, "SIZER_ATR_MULT": 2.0, "SIZER_ATR_WINDOW": 14,
    "RISK_MAX_DRAWDOWN_PCT": 0.0, "RISK_COOLDOWN_BARS": 0, "RISK_STOP_LOSS_PCT": 0.0, "STOP_LOSS_PCT": None,
    "TAKE_PROFIT_PCT": None, "TRAILING_PCT": None, "RATING_FILTER": "off", "ENTRY_AFTER_NEW_CROSS": False,
    "DATA_QUALITY_BLOCK": False,
}


@pytest.fixture(autouse=True)
def clean_rules_env(monkeypatch):
    """None of the 26 keys in the environment (conftest sets some empty) and no rules file."""
    for key in EXPECTED_DEFAULTS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BOT_RULES_FILE", "off")


def write_rules(tmp_path, content, name="rules.json"):
    path = tmp_path / name
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def use_file(monkeypatch, path):
    monkeypatch.setenv("BOT_RULES_FILE", str(path))


def values(settings):
    return {k: v["value"] for k, v in settings.rules_status()["values"].items()}


def sources(settings):
    return {k: v["source"] for k, v in settings.rules_status()["values"].items()}


# --------------------------------------------------------------------------- a) without a file
def test_expected_defaults_cover_the_26_keys():
    assert len(EXPECTED_DEFAULTS) == 26
    assert set(BOT_RULE_KEYS) == set(EXPECTED_DEFAULTS)


def test_without_file_the_configuration_is_the_one_of_today_with_off():
    s = Settings()
    assert values(s) == EXPECTED_DEFAULTS
    assert set(sources(s).values()) == {"default"}
    status = s.rules_status()
    assert status["file"] is None and status["sha256"] is None


def test_without_file_the_configuration_is_the_one_of_today_when_the_default_file_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_RULES_FILE", "")
    monkeypatch.setattr(config, "RULES_FILE_DEFAULT", tmp_path / "missing" / "bot.json")
    s = Settings()
    assert values(s) == EXPECTED_DEFAULTS
    assert set(sources(s).values()) == {"default"}
    assert s.rules_status()["file"] is None and s.rules_status()["sha256"] is None


def test_the_repo_file_loads_and_has_exactly_the_rule_keys(monkeypatch):
    monkeypatch.setenv("BOT_RULES_FILE", "")
    assert config.RULES_FILE_DEFAULT == ROOT / "config" / "bot.json"
    rules, shown, sha = config._load_rules()
    assert set(rules) == set(BOT_RULE_KEYS)
    assert shown == "config/bot.json" and len(sha) == 64
    s = Settings()
    assert set(sources(s).values()) == {"file"}
    assert s.rules_status()["file"] == "config/bot.json"


def test_config_module_is_the_file_and_not_the_config_folder():
    # A config/__init__.py would make the folder load instead of config.py.
    assert config.__file__.endswith("config.py")
    assert not (ROOT / "config" / "__init__.py").exists()


# --------------------------------------------------------------------------- b) reading order
def test_environment_wins_over_the_file_and_the_file_over_the_default(monkeypatch, tmp_path):
    use_file(monkeypatch, write_rules(tmp_path, {"FEE_BPS": 9}))
    s = Settings()
    assert s.fee_bps == 9.0 and sources(s)["FEE_BPS"] == "file"
    assert sources(s)["SLIPPAGE_BPS"] == "default"
    monkeypatch.setenv("FEE_BPS", "7")
    s = Settings()
    assert s.fee_bps == 7.0 and sources(s)["FEE_BPS"] == "environment"
    monkeypatch.setenv("FEE_BPS", "")
    s = Settings()
    assert s.fee_bps == 9.0 and sources(s)["FEE_BPS"] == "file"


def test_strategy_and_its_params_follow_the_same_order(monkeypatch, tmp_path):
    use_file(monkeypatch, write_rules(tmp_path, {"STRATEGY": "rsi_macd_fuzzy",
                                                 "STRATEGY_PARAMS": {"rsi_window": 7}}))
    s = Settings()
    assert s.strategy == "rsi_macd_fuzzy" and s.strategy_params == {"rsi_window": 7}
    assert sources(s)["STRATEGY"] == "file" and sources(s)["STRATEGY_PARAMS"] == "file"
    monkeypatch.setenv("STRATEGY_PARAMS", '{"rsi_window": 9}')
    s = Settings()
    assert s.strategy_params == {"rsi_window": 9} and sources(s)["STRATEGY_PARAMS"] == "environment"
    assert sources(s)["STRATEGY"] == "file"
    monkeypatch.setenv("STRATEGY", "rsi_macd_fuzzy ")
    monkeypatch.setenv("STRATEGY_PARAMS", "")
    s = Settings()          # STRATEGY from the environment, STRATEGY_PARAMS empty = falls back to the file
    assert s.strategy == "rsi_macd_fuzzy" and sources(s)["STRATEGY"] == "environment"
    assert s.strategy_params == {"rsi_window": 7} and sources(s)["STRATEGY_PARAMS"] == "file"


def test_strategy_params_from_file_for_the_default_strategy_are_rejected_like_the_environment(monkeypatch, tmp_path):
    use_file(monkeypatch, write_rules(tmp_path, {"STRATEGY_PARAMS": {"rsi_window": 7}}))
    with pytest.raises(ValueError, match="STRATEGY_PARAMS"):
        Settings()


def test_stop_levels_and_switches_follow_the_order(monkeypatch, tmp_path):
    use_file(monkeypatch, write_rules(tmp_path, {"STOP_LOSS_PCT": 5, "ENTRY_AFTER_NEW_CROSS": True,
                                                 "SHORT_WINDOW": 10, "SYMBOL": "SPY"}))
    s = Settings()
    assert (s.stop_loss_pct, s.entry_after_new_cross, s.short_window, s.symbol) == (5.0, True, 10, "SPY")
    assert {sources(s)[k] for k in ("STOP_LOSS_PCT", "ENTRY_AFTER_NEW_CROSS", "SHORT_WINDOW", "SYMBOL")} == {"file"}
    monkeypatch.setenv("STOP_LOSS_PCT", "3")
    monkeypatch.setenv("ENTRY_AFTER_NEW_CROSS", "false")
    monkeypatch.setenv("SHORT_WINDOW", "12")
    monkeypatch.setenv("SYMBOL", "QQQ")
    s = Settings()
    assert (s.stop_loss_pct, s.entry_after_new_cross, s.short_window, s.symbol) == (3.0, False, 12, "QQQ")
    assert {sources(s)[k] for k in ("STOP_LOSS_PCT", "ENTRY_AFTER_NEW_CROSS", "SHORT_WINDOW", "SYMBOL")} == {"environment"}


def test_an_empty_variable_keeps_its_meaning_for_the_keys_where_it_never_fell_back(monkeypatch, tmp_path):
    # SYMBOL, DATA_PERIOD, DATA_INTERVAL, ENTRY_AFTER_NEW_CROSS, DATA_QUALITY_BLOCK: as today, the variable
    # present but empty wins (stays «environment»); the other empty ones fall back to the file.
    use_file(monkeypatch, write_rules(tmp_path, {"ENTRY_AFTER_NEW_CROSS": True, "SYMBOL": "SPY"}))
    monkeypatch.setenv("ENTRY_AFTER_NEW_CROSS", "")
    monkeypatch.setenv("SYMBOL", "")
    s = Settings()
    assert s.entry_after_new_cross is False and sources(s)["ENTRY_AFTER_NEW_CROSS"] == "environment"
    assert s.symbol == "" and sources(s)["SYMBOL"] == "environment"


# c) errors at startup
def test_unknown_key_blocks_with_its_name_and_the_path(monkeypatch, tmp_path):
    path = write_rules(tmp_path, {"FEE_BSP": 9})
    use_file(monkeypatch, path)
    with pytest.raises(ValueError) as exc:
        Settings()
    text = str(exc.value)
    assert "'FEE_BSP'" in text and path.name in text and "unknown key" in text and "FEE_BPS" in text


def test_value_out_of_limits_gives_the_same_message_as_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("FEE_BPS", "20000")
    with pytest.raises(ValueError) as from_env:
        Settings()
    monkeypatch.delenv("FEE_BPS")
    use_file(monkeypatch, write_rules(tmp_path, {"FEE_BPS": 20000}))
    with pytest.raises(ValueError) as from_file:
        Settings()
    assert str(from_file.value) == str(from_env.value)
    assert "FEE_BPS must be a finite number between 0" in str(from_file.value)


@pytest.mark.parametrize("content, key", [
    ({"SHORT_WINDOW": "20"}, "SHORT_WINDOW"),
    ({"SHORT_WINDOW": 20.5}, "SHORT_WINDOW"),
    ({"SHORT_WINDOW": True}, "SHORT_WINDOW"),
    ({"DATA_QUALITY_BLOCK": "yes"}, "DATA_QUALITY_BLOCK"),
    ({"FEE_BPS": "5"}, "FEE_BPS"),
    ({"FEE_BPS": True}, "FEE_BPS"),
    ({"SYMBOL": 5}, "SYMBOL"),
    ({"STRATEGY_PARAMS": "{}"}, "STRATEGY_PARAMS"),
    ({"STOP_LOSS_PCT": "5"}, "STOP_LOSS_PCT"),
    ({"STOP_LOSS_PCT": False}, "STOP_LOSS_PCT"),
    ({"FEE_BPS": 1e999}, "FEE_BPS"),
])
def test_wrong_type_blocks_with_the_key_name(monkeypatch, tmp_path, content, key):
    path = write_rules(tmp_path, json.dumps(content).replace("Infinity", "1e999"))
    use_file(monkeypatch, path)
    with pytest.raises(ValueError) as exc:
        Settings()
    assert f"{path.name}: {key} must be" in str(exc.value) and "received" in str(exc.value)


def test_nan_and_infinity_constants_are_rejected(monkeypatch, tmp_path):
    for text in ('{"FEE_BPS": NaN}', '{"FEE_BPS": Infinity}', '{"STOP_LOSS_PCT": -Infinity}'):
        use_file(monkeypatch, write_rules(tmp_path, text))
        with pytest.raises(ValueError, match="rules.json"):
            Settings()


def test_duplicate_key_is_rejected_with_its_name(monkeypatch, tmp_path):
    use_file(monkeypatch, write_rules(tmp_path, '{"FEE_BPS": 5, "FEE_BPS": 6}'))
    with pytest.raises(ValueError, match="FEE_BPS.*duplicate|duplicate.*FEE_BPS"):
        Settings()


def test_invalid_json_and_non_object_are_rejected(monkeypatch, tmp_path):
    use_file(monkeypatch, write_rules(tmp_path, "{not json"))
    with pytest.raises(ValueError, match="rules.json"):
        Settings()
    use_file(monkeypatch, write_rules(tmp_path, "[1, 2]"))
    with pytest.raises(ValueError, match="JSON object"):
        Settings()


def test_an_explicit_missing_path_is_an_error(monkeypatch, tmp_path):
    use_file(monkeypatch, tmp_path / "does-not-exist.json")
    with pytest.raises(ValueError, match="BOT_RULES_FILE.*does-not-exist.json"):
        Settings()


def test_a_relative_path_is_read_from_the_config_folder(monkeypatch):
    monkeypatch.setenv("BOT_RULES_FILE", "config/bot.json")
    assert Settings().rules_status()["file"] == "config/bot.json"


def test_import_config_with_a_wrong_file_exits_with_the_key_name(tmp_path):
    path = write_rules(tmp_path, {"FEE_BSP": 9})
    env = {k: v for k, v in os.environ.items() if k != "BOT_RULES_FILE"}
    env["BOT_RULES_FILE"] = str(path)
    run = subprocess.run([sys.executable, "-c", "import config"], capture_output=True, text=True, env=env,
                         cwd=ROOT)
    assert run.returncode != 0
    assert "FEE_BSP" in run.stderr


# --------------------------------------------------------------------------- d) state and engine
def test_api_status_shows_the_rules_without_file():
    with TestClient(main.app) as client:
        rules = client.get("/api/status").json()["rules"]
    assert rules["file"] is None and rules["sha256"] is None
    assert set(rules["values"]) == set(BOT_RULE_KEYS)
    # conftest sets LOOP_INTERVAL_SECONDS=1 and leaves ENTRY_AFTER_NEW_CROSS and DATA_QUALITY_BLOCK empty: for
    # these two a variable present but empty wins (as today), so the source is «environment»; all the
    # others come from the defaults (variable absent or empty).
    assert rules["values"]["LOOP_INTERVAL_SECONDS"] == {"value": 1, "source": "environment"}
    from_environment = {"LOOP_INTERVAL_SECONDS", "ENTRY_AFTER_NEW_CROSS", "DATA_QUALITY_BLOCK"}
    for key, item in rules["values"].items():
        if key not in from_environment:
            assert item["source"] == "default", key


def test_engine_status_has_the_file_the_sha_and_the_sources(monkeypatch, tmp_path):
    path = write_rules(tmp_path, {"FEE_BPS": 9, "SHORT_WINDOW": 7, "LONG_WINDOW": 21})
    use_file(monkeypatch, path)
    monkeypatch.setenv("LONG_WINDOW", "30")
    engine = TradingEngine(Settings(), fetcher=MarketDataFetcher(source="mock"))
    status = engine.status()
    rules = status["rules"]
    assert rules["file"] == "rules.json"
    assert rules["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert rules["values"]["FEE_BPS"] == {"value": 9.0, "source": "file"}
    assert rules["values"]["SHORT_WINDOW"] == {"value": 7, "source": "file"}
    assert rules["values"]["LONG_WINDOW"] == {"value": 30, "source": "environment"}
    assert rules["values"]["SLIPPAGE_BPS"]["source"] == "default"
    # «Use the bot configuration» reads params: they come from the file.
    assert status["params"]["fee_bps"] == 9
    assert status["params"]["short_window"] == 7 and status["params"]["long_window"] == 30
    json.dumps(status["rules"])                             # serializable (the bot's state/status.json)


def test_the_sha_follows_the_bytes_of_the_file(monkeypatch, tmp_path):
    path = write_rules(tmp_path, {"FEE_BPS": 9})
    use_file(monkeypatch, path)
    first = Settings().rules_status()["sha256"]
    path.write_text(json.dumps({"FEE_BPS": 8}), encoding="utf-8")
    s = Settings()
    assert s.rules_status()["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest() != first
    assert s.fee_bps == 8.0


def test_decimal_keys_are_floats_and_values_are_finite(monkeypatch, tmp_path):
    use_file(monkeypatch, write_rules(tmp_path, {"INITIAL_CAPITAL": 5000, "SIZER_RISK_PCT": 2}))
    s = Settings()
    assert isinstance(s.initial_capital, float) and s.initial_capital == 5000.0
    assert isinstance(s.sizer_risk_pct, float) and math.isfinite(s.sizer_risk_pct)
