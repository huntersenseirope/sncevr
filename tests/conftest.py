# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Test configuration: mock data and known API keys, no network calls."""

import os
import sys
from pathlib import Path

# Forced, not setdefault: a DATA_SOURCE=yahoo exported in the shell would bring the tests onto the network. The tests that
# if they want another source they set it with monkeypatch.
os.environ["DATA_SOURCE"] = "mock"
# Like DATA_SOURCE: the bot's rules file (config/bot.json) does not enter the tests, whatever
# the environment of whoever runs them; the rules tests set it with monkeypatch.
os.environ["BOT_RULES_FILE"] = "off"
os.environ.setdefault("CONTROL_API_KEY", "test-key")
os.environ.setdefault("AUTO_START_BOT", "false")
os.environ.setdefault("LOOP_INTERVAL_SECONDS", "1")
# Protections, archive, Render's relay, the block for candle quality, the backtest
# data archive (DATASET_DIR), volatility sizing (SIZER*), consensus filter
# (RATING_FILTER), the bot's strategy (STRATEGY, STRATEGY_PARAMS: empty = moving_average_crossover
# with the default parameters) and the strategy exits in the bot (STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT):
# off in the tests, whatever the environment of whoever runs them. Empty and not removed: config.py's load_dotenv() does not
# overwrite an already set variable, whereas a removed variable would come back from the developer's .env (empty =
# off). With STANDBY_PRIMARY_URL set main.py would create the relay, which probes the VM over the network.
for _name in ("RISK_MAX_DRAWDOWN_PCT", "RISK_COOLDOWN_BARS", "RISK_STOP_LOSS_PCT", "STATE_DB_PATH", "STANDBY_PRIMARY_URL",
              "DATA_QUALITY_BLOCK", "RENDER", "ENTRY_AFTER_NEW_CROSS", "DATASET_DIR", "SIZER", "SIZER_RISK_PCT",
              "SIZER_ATR_MULT", "SIZER_ATR_WINDOW", "RATING_FILTER", "STRATEGY", "STRATEGY_PARAMS", "STOP_LOSS_PCT",
              "TAKE_PROFIT_PCT", "TRAILING_PCT", "TRAILING_CHANNEL_BARS", "DATA_FALLBACK", "ALPACA_API_KEY_ID",
              "ALPACA_API_SECRET_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "BOT_MODE", "APPROVAL_TTL_MINUTES"):
    os.environ[_name] = ""

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

from strategy.quant_model import BaseStrategy  # noqa: E402

# Series built by hand for the execution tests (manual check).
OPEN = [10, 10, 10, 11, 13, 12, 9, 9.5]
CLOSE = [10, 10, 11, 12, 12.5, 10, 9, 10]
SIGNAL = [0, 0, 1, 1, 0, 0, 1, 1]


class FixedSignal(BaseStrategy):
    """Test strategy: the signal is already in the data's `sig` column."""

    name = "fixed_signal"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = data.copy()
        df["signal"] = df["sig"].astype(int)
        df["position"] = df["signal"].diff().fillna(0).astype(int)
        return df
