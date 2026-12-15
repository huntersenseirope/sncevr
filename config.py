# free signals: https://194-242-56-10.sslip.io/m/gh
"""
config.py
=========
Centralized application configuration.

All parameters are read from environment variables (12-factor app), so the
same code runs identically locally (`.env` file) and on the Oracle VM
(`deploy/compose.yml`, values from the GitHub secrets). No secret is hard-coded.

The bot's trading rules (symbol, strategy, costs, protections, sizer, stops...) have a single
file, `config/bot.json` (BOT_RULES_FILE; empty = that one, `off` = no file). Reading order: code default
→ file → environment variable, which wins. The file is checked at startup (unknown key,
wrong type, NaN or duplicate key stop the startup with the key's name). Do NOT create `config/__init__.py`:
`import config` would load the folder instead of this file.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

# Locally we load an optional .env file; in the container the variables come from Docker.
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover - python-dotenv is optional
    pass


def _env_bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_bps(name: str, default: float) -> float:
    """Cost in basis points: a non-numeric value is a configuration error, not a default."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, received {raw!r}") from exc


def _env_strict_int(name: str, default: int) -> int:
    """Configuration integer: empty or missing = default; a non-integer text is a startup error."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, received {raw!r}") from exc


_TRUE_WORDS = {"1", "true", "yes", "on"}
_FALSE_WORDS = {"0", "false", "no", "off"}


def _env_strict_float(name: str, default: float) -> float:
    """Configuration number: empty or missing = default; a non-numeric text is a startup error."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, received {raw!r}") from exc


def _env_strict_bool(name: str, default: bool) -> bool:
    """Strict switch: 1/true/yes/on, 0/false/no/off (capitals and edge spaces do not count) or empty =
    default; any other text is a startup error, not a silent «false»."""
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    if raw in _TRUE_WORDS:
        return True
    if raw in _FALSE_WORDS:
        return False
    raise ValueError(f"{name} must be 1/true/yes/on or 0/false/no/off (or empty), received {os.getenv(name)!r}")


def _env_risk_float(name: str, default: float = 0.0) -> float:
    """
    Threshold of a protection (in %): empty or missing = default (0 = off, or the rules file's
    value). A non-numeric text is a startup error: a protection that silently turns off because of a
    typo does not protect.
    """
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number (0 or empty = off), received {raw!r}") from exc


def _env_risk_int(name: str, default: int = 0) -> int:
    """Number of candles of a protection: empty or missing = default (0); non-integer = startup error."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer number of candles (0 or empty = off), "
                                                  f"received {raw!r}") from exc


def _env_limit(name: str, default: int, lo: int, hi: int) -> int:
    """Integer in [lo, hi]; empty or missing = default; anything else = startup error."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        value = None
    if value is None or not lo <= value <= hi:
        raise ValueError(f"{name} must be an integer between {lo} and {hi}, received {raw!r}")
    return value


# --- Bot rules in a single file -----------------------------------------------------------------
# Key (same name as the environment variable) -> (Settings attribute, type in the file, does the empty variable
# fall back to the file/default?). With False a variable that is present but empty wins as today (SYMBOL="" stays "").
# A new key is added both here and in config/bot.json.
BOT_RULE_KEYS: dict[str, tuple[str, str, bool]] = {
    "SYMBOL": ("symbol", "str", False),
    "DATA_PERIOD": ("data_period", "str", False),
    "DATA_INTERVAL": ("data_interval", "str", False),
    "LOOP_INTERVAL_SECONDS": ("loop_interval_seconds", "int", True),
    "STRATEGY": ("strategy", "str", True),
    "STRATEGY_PARAMS": ("strategy_params", "dict", True),
    "SHORT_WINDOW": ("short_window", "int", True),
    "LONG_WINDOW": ("long_window", "int", True),
    "INITIAL_CAPITAL": ("initial_capital", "float", True),
    "FEE_BPS": ("fee_bps", "float", True),
    "SLIPPAGE_BPS": ("slippage_bps", "float", True),
    "POSITION_SIZE_PCT": ("position_size_pct", "float", True),
    "TRADE_QUANTITY": ("trade_quantity", "float", True),
    "SIZER": ("sizer", "str", True),
    "SIZER_RISK_PCT": ("sizer_risk_pct", "float", True),
    "SIZER_ATR_MULT": ("sizer_atr_mult", "float", True),
    "SIZER_ATR_WINDOW": ("sizer_atr_window", "int", True),
    "RISK_MAX_DRAWDOWN_PCT": ("risk_max_drawdown_pct", "float", True),
    "RISK_COOLDOWN_BARS": ("risk_cooldown_bars", "int", True),
    "RISK_STOP_LOSS_PCT": ("risk_stop_loss_pct", "float", True),
    "STOP_LOSS_PCT": ("stop_loss_pct", "exit", True),
    "TAKE_PROFIT_PCT": ("take_profit_pct", "exit", True),
    "TRAILING_PCT": ("trailing_pct", "exit", True),
    "RATING_FILTER": ("rating_filter", "str", True),
    "ENTRY_AFTER_NEW_CROSS": ("entry_after_new_cross", "bool", False),
    "DATA_QUALITY_BLOCK": ("data_quality_block", "bool", False),
}
_RULE_TYPE_TEXT = {"str": "a string", "int": "an integer", "float": "a finite number",
                   "bool": "true or false", "dict": "a JSON object", "exit": "a finite number or null"}

_REPO_DIR = Path(__file__).resolve().parent
RULES_FILE_DEFAULT = _REPO_DIR / "config" / "bot.json"
_rules_cache: dict = {}


def _shown_path(path: Path) -> str:
    """Displayed path (messages, /api/status): relative to the repo with «/», never absolute."""
    try:
        return path.resolve().relative_to(_REPO_DIR).as_posix()
    except ValueError:
        return path.name


def _rule_value(shown: str, key: str, kind: str, value):
    """Checks the type of a file key (no new limit: the limits stay those of Settings)."""
    ok = False
    if kind == "str":
        ok = isinstance(value, str)
    elif kind == "int":
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif kind == "bool":
        ok = isinstance(value, bool)
    elif kind == "dict":
        ok = isinstance(value, dict)
    elif kind == "exit" and value is None:
        return None
    elif kind in ("float", "exit"):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        if ok:
            try:
                value = float(value)
            except OverflowError:
                ok = False
            ok = ok and math.isfinite(value)
    if not ok:
        raise ValueError(f"{shown}: {key} must be {_RULE_TYPE_TEXT[kind]}, received {value!r}")
    return value


def _parse_rules(shown: str, raw: bytes) -> dict:
    def no_constant(constant):
        raise ValueError(f"{shown}: value not allowed {constant} (finite numbers only)")

    def no_duplicates(pairs):
        seen = {}
        for key, value in pairs:
            if key in seen:
                raise ValueError(f"{shown}: duplicate key {key!r}")
            seen[key] = value
        return seen

    try:
        data = json.loads(raw.decode("utf-8-sig"), parse_constant=no_constant, object_pairs_hook=no_duplicates)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise ValueError(f"{shown}: invalid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{shown}: the file must contain a JSON object with the rules")
    rules = {}
    for key, value in data.items():
        if key not in BOT_RULE_KEYS:
            raise ValueError(f"{shown}: unknown key {key!r} (allowed: {', '.join(BOT_RULE_KEYS)})")
        rules[key] = _rule_value(shown, key, BOT_RULE_KEYS[key][1], value)
    return rules


def _load_rules() -> tuple[dict, str | None, str | None]:
    """
    Rules of the file (BOT_RULES_FILE: empty = config/bot.json, `off` = no file, relative = from this
    module's folder): (rules, displayed path, sha256 of the bytes read). The missing default file means
    «no rules»; a chosen path that is missing is an error, like any wrong content.
    """
    setting = (os.getenv("BOT_RULES_FILE") or "").strip()
    if setting.lower() == "off":
        return {}, None, None
    explicit = bool(setting)
    path = Path(setting) if explicit else Path(RULES_FILE_DEFAULT)
    if explicit and not path.is_absolute():
        path = _REPO_DIR / path
    shown = _shown_path(path)
    try:
        info = path.stat()
    except OSError:
        if explicit:
            raise ValueError(f"BOT_RULES_FILE: file not found: {shown}") from None
        return {}, None, None
    stamp = (str(path), info.st_mtime_ns, info.st_size)
    hit = _rules_cache.get(stamp)
    if hit is None:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ValueError(f"{shown}: file not readable ({exc.strerror or exc})") from exc
        hit = (_parse_rules(shown, raw), shown, hashlib.sha256(raw).hexdigest())
        _rules_cache.clear()
        _rules_cache[stamp] = hit
    return copy.deepcopy(hit[0]), hit[1], hit[2]


def _rule(name: str, default):
    """Value of the key in the rules file, otherwise the code default."""
    rules = _load_rules()[0]
    return rules[name] if name in rules else default


_SIZERS = ("auto", "percent", "fixed", "volatility")


def _exit_level(name: str, raw, hi: float, inclusive: bool) -> float | None:
    """
    Exit level of the strategy in the bot (STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT), from the raw
    variable or from a number: None, empty or 0 = off (None); otherwise a finite number in (0, hi) or (0, hi]
    (the same limits as `strategy.quant_model.EXIT_LIMITS`). Any other value is a startup error.
    """
    value = raw
    if isinstance(raw, str):
        value = None if not raw.strip() else raw
        if value is not None:
            try:
                value = float(value)
            except ValueError:
                value = math.nan          # non-numeric: rejected by the check below, with the text received
    if value is None:
        return None
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if ok and value == 0:
        return None
    if not (ok and value > 0 and (value <= hi if inclusive else value < hi)):
        bound = f"{hi:g} (included)" if inclusive else f"{hi:g} (excluded)"
        raise ValueError(f"{name} must be a finite number between 0 (off) and {bound}, received {raw!r}")
    return float(value)


def _channel_bars(name: str, raw) -> int | None:
    """
    `TRAILING_CHANNEL_BARS` from the raw variable or from a number: None or empty = off (None); otherwise an integer
    between 2 and 200 (text with edge spaces or int, not bool). Any other value, 0 included, is a startup error
    with the value received.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None   # off: config.py does not import strategy/ with the defaults
    from strategy.quant_model import CHANNEL_LIMITS

    lo, hi = CHANNEL_LIMITS
    value = raw
    if isinstance(raw, str):
        text = raw.strip()
        value = int(text) if text.lstrip("+-").isdecimal() else None
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ValueError(f"{name} must be an integer between {lo} and {hi} (empty = off), received {raw!r}")
    return int(value)


@dataclass(frozen=True)
class Settings:
    # --- Application -------------------------------------------------------
    app_name: str = "QuantTradingSystem"
    environment: str = field(default_factory=lambda: os.getenv("ENVIRONMENT", "development"))
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO").upper())

    # Key that protects the control endpoints (start/stop/run).
    # If empty, the endpoints are open (handy locally, not recommended in prod).
    control_api_key: str = field(default_factory=lambda: os.getenv("CONTROL_API_KEY", ""))

    # --- Market data ----------------------------------------------------
    # "yahoo" = real data via yfinance (automatic fallback to mock if it fails)
    # "mock"  = synthetic series (Geometric Brownian Motion), no network required
    # "alpaca" = US stocks and ETFs from Alpaca (Basic plan, IEX feed), keys only from ALPACA_API_KEY_ID and
    # ALPACA_API_SECRET_KEY in the environment (never here: they are not saved in Settings); the rest stays on Yahoo.
    data_source: str = field(default_factory=lambda: os.getenv("DATA_SOURCE", "yahoo").lower())
    # DATA_FALLBACK=yahoo (optional): with DATA_SOURCE=alpaca, if Alpaca does not answer Yahoo is used (declared fallback).
    data_fallback: str | None = field(default_factory=lambda: os.getenv("DATA_FALLBACK", "").strip().lower() or None)
    # Default: crypto (market open 24/7) on 5-minute candles -> signals
    # several times a day. For stocks on a daily basis: SYMBOL=SPY,
    # DATA_INTERVAL=1d, DATA_PERIOD=2y.
    symbol: str = field(default_factory=lambda: os.getenv("SYMBOL", _rule("SYMBOL", "BTC-USD")))
    # Yahoo limits intraday history (5m -> max 60 days): the fetcher
    # automatically shortens the period if too long for the interval.
    data_period: str = field(default_factory=lambda: os.getenv("DATA_PERIOD", _rule("DATA_PERIOD", "5d")))
    data_interval: str = field(default_factory=lambda: os.getenv("DATA_INTERVAL", _rule("DATA_INTERVAL", "5m")))

    # --- Strategy ----------------------------------------------------------
    short_window: int = field(default_factory=lambda: _env_int("SHORT_WINDOW", _rule("SHORT_WINDOW", 20)))
    long_window: int = field(default_factory=lambda: _env_int("LONG_WINDOW", _rule("LONG_WINDOW", 50)))
    # The bot's strategy by name: empty = moving_average_crossover (the moving
    # averages of SHORT_WINDOW and LONG_WINDOW, the bot as always); rsi_macd_fuzzy = RSI + MACD + stochastic;
    # volatility_breakout = breakout after a volatility squeeze.
    # STRATEGY_PARAMS = JSON object with only the chosen strategy's specific fields (e.g. {"rsi_window": 7});
    # empty = defaults. Capital, costs and share stay the usual variables. Read raw and normalized
    # in __post_init__ (strategy lowercased, strategy_params as dict); a wrong value is an error
    # at startup. With the defaults config.py does not import strategy/.
    strategy: str = field(default_factory=lambda: os.getenv("STRATEGY") or _rule("STRATEGY", ""))
    strategy_params: dict = field(default_factory=lambda: os.getenv("STRATEGY_PARAMS") or _rule("STRATEGY_PARAMS", ""))
    initial_capital: float = field(default_factory=lambda: _env_float("INITIAL_CAPITAL", _rule("INITIAL_CAPITAL", 10_000.0)))
    fee_bps: float = field(default_factory=lambda: _env_bps("FEE_BPS", _rule("FEE_BPS", 5.0)))
    # Slippage on the executed price, against you: purchases at price × (1 + s), sales at
    # price × (1 − s). It applies to the bot's paper broker and is the backtests' default.
    # 0 = exact price (as before); recommended 5.
    slippage_bps: float = field(default_factory=lambda: _env_bps("SLIPPAGE_BPS", _rule("SLIPPAGE_BPS", 0.0)))
    # Position size: percentage of the cash invested at every
    # BUY (100 = everything, as in the backtest). It works with any price,
    # even BTC, because the quantity can be fractional.
    position_size_pct: float = field(default_factory=lambda: _env_float("POSITION_SIZE_PCT", _rule("POSITION_SIZE_PCT", 100.0)))
    # Fixed quantity (e.g. 10 shares). If > 0 it takes precedence over POSITION_SIZE_PCT.
    trade_quantity: float = field(default_factory=lambda: _env_float("TRADE_QUANTITY", _rule("TRADE_QUANTITY", 0.0)))
    # Sizing. SIZER empty = auto: fixed quantity with TRADE_QUANTITY > 0,
    # otherwise POSITION_SIZE_PCT (the bot as always); percent and fixed choose them explicitly;
    # volatility = fixed risk per trade: at every BUY SIZER_RISK_PCT % of the cash is risked with a
    # theoretical stop at SIZER_ATR_MULT × ATR(SIZER_ATR_WINDOW) of the signal candle, at most
    # POSITION_SIZE_PCT % of the cash (core.pipeline.VolatilitySizer). Off by default.
    sizer: str = field(default_factory=lambda: (os.getenv("SIZER") or _rule("SIZER", "")).strip().lower() or "auto")
    sizer_risk_pct: float = field(default_factory=lambda: _env_strict_float("SIZER_RISK_PCT", _rule("SIZER_RISK_PCT", 1.0)))
    sizer_atr_mult: float = field(default_factory=lambda: _env_strict_float("SIZER_ATR_MULT", _rule("SIZER_ATR_MULT", 2.0)))
    sizer_atr_window: int = field(default_factory=lambda: _env_strict_int("SIZER_ATR_WINDOW", _rule("SIZER_ATR_WINDOW", 14)))

    # --- Bot ----------------------------------------------------------------
    # Interval (seconds) between one bot cycle and the next.
    loop_interval_seconds: int = field(default_factory=lambda: _env_int("LOOP_INTERVAL_SECONDS", _rule("LOOP_INTERVAL_SECONDS", 60)))
    # Automatically starts the bot when the server starts (and after every restart).
    auto_start_bot: bool = field(default_factory=lambda: _env_bool("AUTO_START_BOT", True))

    # --- Bot protections: all off by default -------------
    # Pause for new BUYs when equity falls RISK_MAX_DRAWDOWN_PCT % below the peak
    # (needs RISK_COOLDOWN_BARS ≥ 1); the same pause after a losing close; bot stop
    # at RISK_STOP_LOSS_PCT % below the entry price. 0 or empty = off.
    risk_max_drawdown_pct: float = field(default_factory=lambda: _env_risk_float("RISK_MAX_DRAWDOWN_PCT", _rule("RISK_MAX_DRAWDOWN_PCT", 0.0)))
    risk_cooldown_bars: int = field(default_factory=lambda: _env_risk_int("RISK_COOLDOWN_BARS", _rule("RISK_COOLDOWN_BARS", 0)))
    risk_stop_loss_pct: float = field(default_factory=lambda: _env_risk_float("RISK_STOP_LOSS_PCT", _rule("RISK_STOP_LOSS_PCT", 0.0)))
    # Day limits: with a loss (RISK_DAILY_LOSS_PCT) or a gain (RISK_DAILY_PROFIT_PCT)
    # for the day, even unrealized, of at least that % on the equity at the close of the first closed candle of the
    # day, it sells at the cycle price and does not buy until the first candle of the next day. Day =
    # UTC date (crypto, forex, symbols without a calendar) or exchange session. 0 or empty = off. With
    # daily candles they never trigger: intraday candles are needed. With RISK_DAILY_LOSS_PCT on a BUY
    # cannot make the limit be exceeded: the quantity is reduced (at least one stop must be on).
    risk_daily_loss_pct: float = field(default_factory=lambda: _env_risk_float("RISK_DAILY_LOSS_PCT"))
    risk_daily_profit_pct: float = field(default_factory=lambda: _env_risk_float("RISK_DAILY_PROFIT_PCT"))

    # Entry only after a new crossover (code part): with true, after a bot start (or the relay's
    # take) no BUY until the signal goes from 0 to 1: it does not buy in the middle of a trend that has
    # already started. Off by default.
    entry_after_new_cross: bool = field(default_factory=lambda: _env_bool("ENTRY_AFTER_NEW_CROSS", _rule("ENTRY_AFTER_NEW_CROSS", False)))

    # --- Strategy exits in the bot: all off by default ----------
    # Stop loss, take profit and trailing stop in % of the executed entry price, with the backtest's rule
    # (core.pipeline.EXIT_BOT_RULE): from the candle closed after the purchase one, sale at the level. Different
    # from RISK_STOP_LOSS_PCT (the protections' stop, at the cycle price). Empty or 0 = off (None). Read
    # raw and validated in __post_init__, so the error shows the value received.
    stop_loss_pct: float | None = field(default_factory=lambda: os.getenv("STOP_LOSS_PCT") or _rule("STOP_LOSS_PCT", None))
    take_profit_pct: float | None = field(default_factory=lambda: os.getenv("TAKE_PROFIT_PCT") or _rule("TAKE_PROFIT_PCT", None))
    trailing_pct: float | None = field(default_factory=lambda: os.getenv("TRAILING_PCT") or _rule("TRAILING_PCT", None))
    # Channel trailing: stop at the minimum of the last N bars (integer between 2 and 200), which rises and does not fall;
    # empty = off (None). Even 0 is an error: only the empty variable turns it off. Read raw and validated in
    # __post_init__ (`_channel_bars`), like the other levels.
    trailing_channel_bars: int | None = field(default_factory=lambda: os.getenv("TRAILING_CHANNEL_BARS"))

    # Daily technical consensus filter: off (empty, default: no download),
    # not_sell (BUY only if the 1d consensus is not «sell» nor «strong sell») or buy (BUY only with «buy» or
    # «strong buy»). Only new BUYs: sales and stops always go through. Unknown value = startup error.
    # Read raw and normalized in __post_init__, so the error shows the value received.
    rating_filter: str = field(default_factory=lambda: os.getenv("RATING_FILTER") or _rule("RATING_FILTER", ""))

    # --- Candle quality --------------------------------------
    # The check (utils/candle_checks.py) always runs and goes in /api/status["data"]["quality"]; with true the
    # orders are suspended when the candles have errors (prices ≤ 0 or non-numeric, high < low). Off
    # by default: gaps and zero volume are still only warnings.
    data_quality_block: bool = field(default_factory=lambda: _env_bool("DATA_QUALITY_BLOCK", _rule("DATA_QUALITY_BLOCK", False)))

    # --- Optional archive -------------------------------------
    # SQLite file with the bot's account, orders, equity and signals. Empty = off (state only in memory).
    state_db_path: str = field(default_factory=lambda: os.getenv("STATE_DB_PATH", "").strip())

    # --- Repeatable backtest data ----------------
    # Folder of the data of the latest runs, to redo them with `dataset=<fingerprint>` without downloading again
    # (utils/dataset_store.py). `auto` (default) = the system's temporary folder + qts-datasets
    # (/tmp/qts-datasets in the container: lost at every deploy); empty or `off` = off.
    dataset_dir: str = field(default_factory=lambda: os.getenv("DATASET_DIR", "auto").strip())
    # Archive limits: beyond them the least recently used files are removed. Outside the limits = startup error.
    dataset_max_files: int = field(default_factory=lambda: _env_limit("DATASET_MAX_FILES", 50, 1, 1000))
    dataset_max_mb: int = field(default_factory=lambda: _env_limit("DATASET_MAX_MB", 100, 1, 10_000))

    # --- Relay (only on the backup server, Render) --------------------
    # /health of the Oracle VM: if set (and AUTO_START_BOT=false) the bot starts here only when the VM does not
    # answer for STANDBY_DOWN_SECONDS and stops when it answers again for STANDBY_UP_SECONDS (core/standby.py).
    # Contains the VM's IP: written on Render by the render-relay.yml workflow from the VM_HOST secret.
    standby_primary_url: str = field(default_factory=lambda: os.getenv("STANDBY_PRIMARY_URL", "").strip())
    standby_check_seconds: str = field(default_factory=lambda: os.getenv("STANDBY_CHECK_SECONDS", ""))
    standby_down_seconds: str = field(default_factory=lambda: os.getenv("STANDBY_DOWN_SECONDS", ""))
    standby_up_seconds: str = field(default_factory=lambda: os.getenv("STANDBY_UP_SECONDS", ""))
    # Render sets RENDER=true in its services: there, without STANDBY_PRIMARY_URL and with AUTO_START_BOT=false,
    # the bot would never start (warning at startup in main.make_relay).
    render: bool = field(default_factory=lambda: _env_bool("RENDER", False))

    # --- Background computations -----------------------
    # POST /api/jobs: backtest and studies in a child process, one at a time, with status and cancellation.
    # The defaults are the production values (deploy/compose.yml does not pass these variables): jobs
    # on and public like the GET studies, `process` runner (`thread` only for development: cancellation
    # does not stop the computation), 120 s timeout (5-600), at most 3 jobs waiting besides the one in
    # progress (0-10). JOBS_REQUIRE_API_KEY=true asks for X-API-Key (CONTROL_API_KEY) to create and cancel.
    # The JOBS_* switches are strict (`_env_strict_bool`). With JOBS_REQUIRE_API_KEY=true and CONTROL_API_KEY
    # empty the server starts anyway (the bot does not stop because of a jobs setting), but POST and cancel
    # of the jobs answer 503 and the startup writes an ERROR: closed, never opened by mistake.
    jobs_enabled: bool = field(default_factory=lambda: _env_strict_bool("JOBS_ENABLED", True))
    jobs_runner: str = field(default_factory=lambda: (os.getenv("JOBS_RUNNER") or "").strip().lower() or "process")
    job_timeout_seconds: int = field(default_factory=lambda: _env_strict_int("JOB_TIMEOUT_SECONDS", 120))
    jobs_max_queued: int = field(default_factory=lambda: _env_strict_int("JOBS_MAX_QUEUED", 3))
    jobs_require_api_key: bool = field(default_factory=lambda: _env_strict_bool("JOBS_REQUIRE_API_KEY", False))

    # --- Order approval from Telegram -----------------------------
    # BOT_MODE: auto (empty = default, orders go out by themselves as always) | approval (the strategy's BUYs and
    # sales wait for a tap on Telegram; the protections go out by themselves). APPROVAL_TTL_MINUTES: validity of
    # a waiting order (1-60). Token and chat only from environment variables: never in logs, messages or APIs.
    bot_mode: str = field(default_factory=lambda: os.getenv("BOT_MODE") or "")
    approval_ttl_minutes: int = field(default_factory=lambda: _env_limit("APPROVAL_TTL_MINUTES", 10, 1, 60))
    telegram_bot_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", "").strip(), repr=False)
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", "").strip(), repr=False)

    # --- CORS ---------------------------------------------------------------
    # Origins from which the browser may call the API (the dashboard on GitHub Pages),
    # comma-separated. Empty = only the dashboard served by the same server.
    cors_origins: list[str] = field(
        default_factory=lambda: [
            o.strip().rstrip("/")
            for o in os.getenv("CORS_ORIGINS", "https://lorenzomp7.github.io").split(",")
            if o.strip()
        ]
    )

    # --- Broker -------------------------------------------------------------
    # "paper"  = simulated in-memory broker (default, safe)
    # "alpaca" = placeholder for Alpaca (paper trading endpoint)
    # "ccxt"   = placeholder for crypto exchanges via ccxt (e.g. Binance testnet)
    broker: str = field(default_factory=lambda: os.getenv("BROKER", "paper").lower())
    alpaca_api_key: str = field(default_factory=lambda: os.getenv("ALPACA_API_KEY", ""))
    alpaca_secret_key: str = field(default_factory=lambda: os.getenv("ALPACA_SECRET_KEY", ""))
    alpaca_base_url: str = field(
        default_factory=lambda: os.getenv("ALPACA_BASE_URL", "https://paper-api.alpaca.markets")
    )
    ccxt_exchange: str = field(default_factory=lambda: os.getenv("CCXT_EXCHANGE", "binance"))
    ccxt_api_key: str = field(default_factory=lambda: os.getenv("CCXT_API_KEY", ""))
    ccxt_secret: str = field(default_factory=lambda: os.getenv("CCXT_SECRET", ""))
    ccxt_sandbox: bool = field(default_factory=lambda: _env_bool("CCXT_SANDBOX", True))

    # --- Bot rules: where each value comes from ----------------------------------------------
    # Filled in __post_init__ (they are not parameters): file read (path relative to the repo, None if
    # none), SHA-256 fingerprint of its bytes and, for each key of BOT_RULE_KEYS, «default», «file»
    # or «environment». `rules_status()` (/api/status) shows them.
    rules_file: str | None = field(init=False, default=None, repr=False, compare=False)
    rules_sha256: str | None = field(init=False, default=None, repr=False, compare=False)
    rule_sources: dict = field(init=False, default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Costs in basis points: a wrong value is a startup error, not a silent default.
        for name, value in (("FEE_BPS", self.fee_bps), ("SLIPPAGE_BPS", self.slippage_bps)):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            if not (ok and math.isfinite(value) and 0 <= value < 10_000):
                raise ValueError(
                    f"{name} must be a finite number between 0 (included) and 10000 (excluded), received {value!r}"
                )
        # The other decimal numbers: float() accepts "nan" and "inf", which are not sensible values.
        # Rejected here, at startup, instead of becoming an error at every cycle (POSITION_SIZE_PCT=nan)
        # or a silent fallback to the percentage (TRADE_QUANTITY=nan or -inf). Finite values
        # behave as before: the percentage is limited to 0-100, TRADE_QUANTITY <= 0 means
        # «use the percentage».
        for name, value in (("POSITION_SIZE_PCT", self.position_size_pct),
                            ("TRADE_QUANTITY", self.trade_quantity)):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            if not (ok and math.isfinite(value)):
                raise ValueError(f"{name} must be a finite number, received {value!r}")
        # Initial capital: same limits as /api/backtest (from 1 to 1e12), so the /api/status
        # params can be sent back to the backtest as they are; below 1 (or <= 0, which
        # PaperBroker.from_state rejects) or not finite is a startup error.
        capital = self.initial_capital
        ok = isinstance(capital, (int, float)) and not isinstance(capital, bool)
        if not (ok and math.isfinite(capital) and 1 <= capital <= 1e12):
            raise ValueError(f"INITIAL_CAPITAL must be a finite number between 1 and 1e12, received {capital!r}")
        # Bot strategy: validated here, so a typo stops the startup instead of every cycle.
        name, params = _strategy_setting(self.strategy, self.strategy_params)
        object.__setattr__(self, "strategy", name)
        object.__setattr__(self, "strategy_params", params)
        # Sizing: always validated, even with another SIZER, so a typo shows up
        # at startup and not on the day fixed risk is turned on.
        if self.sizer not in _SIZERS:
            raise ValueError(f"SIZER must be auto, percent, fixed or volatility (empty = auto), "
                                                          f"received {self.sizer!r}")
        for name, value in (("SIZER_RISK_PCT", self.sizer_risk_pct), ("SIZER_ATR_MULT", self.sizer_atr_mult)):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            if not (ok and math.isfinite(value) and 0 < value <= 100):
                raise ValueError(f"{name} must be a finite number greater than 0 and at most 100, "
                                                                  f"received {value!r}")
        window = self.sizer_atr_window
        if isinstance(window, bool) or not isinstance(window, int) or not 1 <= window <= 500:
            raise ValueError(f"SIZER_ATR_WINDOW must be an integer between 1 and 500, received {window!r}")
        if self.sizer == "fixed" and not self.trade_quantity > 0:
            raise ValueError("SIZER=fixed requires TRADE_QUANTITY > 0")
        if self.sizer in ("percent", "volatility") and self.trade_quantity > 0:
            raise ValueError(f"TRADE_QUANTITY > 0 only applies with SIZER=auto or fixed, received SIZER={self.sizer}")
        # Protections: thresholds in [0, 100), whole candles ≥ 0; drawdown without a pause would do nothing.
        for name, value in (("RISK_MAX_DRAWDOWN_PCT", self.risk_max_drawdown_pct),
                            ("RISK_STOP_LOSS_PCT", self.risk_stop_loss_pct),
                            ("RISK_DAILY_LOSS_PCT", self.risk_daily_loss_pct),
                            ("RISK_DAILY_PROFIT_PCT", self.risk_daily_profit_pct)):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            if not (ok and math.isfinite(value) and 0 <= value < 100):
                raise ValueError(f"{name} must be a finite number between 0 (off) and 100 (excluded), "
                                                                  f"received {value!r}")
        bars = self.risk_cooldown_bars
        if isinstance(bars, bool) or not isinstance(bars, int) or not 0 <= bars <= 10_000:
            raise ValueError(f"RISK_COOLDOWN_BARS must be an integer between 0 and 10000, received {bars!r}")
        if self.risk_max_drawdown_pct > 0 and bars < 1:
            raise ValueError("RISK_MAX_DRAWDOWN_PCT > 0 requires RISK_COOLDOWN_BARS ≥ 1 "
                                                          "(pause candles after the drawdown)")
        # Strategy exits in the bot: empty or 0 = off (None); non-numeric, non-finite or outside
        # the EXIT_LIMITS limits text = startup error, never a stop silently off because of a typo.
        for attr, name, hi, inclusive in (("stop_loss_pct", "STOP_LOSS_PCT", 100.0, False),
                                          ("take_profit_pct", "TAKE_PROFIT_PCT", 1000.0, True),
                                          ("trailing_pct", "TRAILING_PCT", 100.0, False)):
            object.__setattr__(self, attr, _exit_level(name, getattr(self, attr), hi, inclusive))
        object.__setattr__(self, "trailing_channel_bars",
                           _channel_bars("TRAILING_CHANNEL_BARS", self.trailing_channel_bars))
        # Background computations: a wrong value is a startup error, not a silent fallback.
        if self.jobs_runner not in ("process", "thread"):
            raise ValueError(f"JOBS_RUNNER must be process or thread, received {self.jobs_runner!r}")
        for name, value, lo, hi in (("JOB_TIMEOUT_SECONDS", self.job_timeout_seconds, 5, 600),
                                    ("JOBS_MAX_QUEUED", self.jobs_max_queued, 0, 10)):
            if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
                raise ValueError(f"{name} must be an integer between {lo} and {hi}, received {value!r}")
        # Technical consensus filter: edge spaces and capitals tolerated, empty = off; an unknown
        # value does not silently become «off» (the error shows the value received, not the cleaned one).
        raw = self.rating_filter
        mode = (raw.strip().lower() or "off") if isinstance(raw, str) else raw
        if mode not in ("off", "not_sell", "buy"):
            raise ValueError(f"RATING_FILTER must be off, not_sell or buy (empty = off), received {raw!r}")
        object.__setattr__(self, "rating_filter", mode)
        # Order approval: a wrong value is a startup error, not a silent «auto».
        raw = self.bot_mode
        bot_mode = (raw.strip().lower() or "auto") if isinstance(raw, str) else raw
        if bot_mode not in ("auto", "approval"):
            raise ValueError(f"BOT_MODE must be auto or approval (empty = auto), received {raw!r}")
        object.__setattr__(self, "bot_mode", bot_mode)
        ttl = self.approval_ttl_minutes
        if isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= 60:
            raise ValueError(f"APPROVAL_TTL_MINUTES must be an integer between 1 and 60, received {ttl!r}")
        # Source of each rule: environment if the variable exists (and is non-empty, except the keys where an empty
        # variable wins as always), otherwise file if the key is in the file, otherwise default.
        rules, shown, sha = _load_rules()
        sources = {}
        for key, (_attr, _kind, empty_is_default) in BOT_RULE_KEYS.items():
            raw = os.environ.get(key)
            if raw is not None and (raw.strip() or not empty_is_default):
                sources[key] = "environment"
            else:
                sources[key] = "file" if key in rules else "default"
        object.__setattr__(self, "rules_file", shown)
        object.__setattr__(self, "rules_sha256", sha)
        object.__setattr__(self, "rule_sources", sources)

        # Data source: an unknown value or the missing keys stop the startup.
        if self.data_source not in ("yahoo", "mock", "alpaca"):
            raise ValueError(f"DATA_SOURCE must be yahoo, mock or alpaca, received {self.data_source!r}")
        if self.data_fallback not in (None, "yahoo"):
            raise ValueError(f"DATA_FALLBACK must be empty or yahoo, received {self.data_fallback!r}")
        if self.data_source == "alpaca" and not all(os.getenv(n, "").strip() for n in ("ALPACA_API_KEY_ID",
                                                                                      "ALPACA_API_SECRET_KEY")):
            raise ValueError("DATA_SOURCE=alpaca requires ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY "
                                                          "(environment variables only)")

    def rules_status(self) -> dict:
        """Rules file, fingerprint and, for each key, value in use and source (for /api/status)."""
        return {
            "file": self.rules_file,
            "sha256": self.rules_sha256,
            "values": {key: {"value": copy.deepcopy(getattr(self, attr)), "source": self.rule_sources[key]}
                       for key, (attr, _kind, _empty) in BOT_RULE_KEYS.items()},
        }

_DEFAULT_STRATEGY = "moving_average_crossover"     # = strategy.quant_model.DEFAULT_STRATEGY (a test checks it)
_STRATEGY_PARAMS_TEXT = "STRATEGY_PARAMS must be a JSON object (empty = default parameters), received {raw}"


_ECHO = 40                                          # characters of the received value in the messages (like the API)


def _short_repr(value) -> str:
    """Text received in the messages: repr, truncated to 40 characters with «…» (like STRATEGY_CHOICE_TEXT)."""
    text = value if isinstance(value, str) else str(value)
    return repr(text if len(text) <= _ECHO else text[:_ECHO] + "…")


def _short_value(value) -> str:
    """
    JSON value of STRATEGY_PARAMS in the messages: a text like `_short_repr`, the others with their repr
    truncated to 40 characters with «…» (very long lists, huge integers, deep nesting: never a traceback).
    """
    if isinstance(value, str):
        return _short_repr(value)
    try:
        text = repr(value)
    except (RecursionError, ValueError):                # nested too deeply / integer beyond the limit of str()
        text = type(value).__name__
    return text if len(text) <= _ECHO else text[:_ECHO] + "…"


def _strategy_setting(raw_name, raw_params) -> tuple[str, dict]:
    """
    STRATEGY and STRATEGY_PARAMS normalized: (name, converted specific fields). Edge spaces and capitals of the name
    tolerated, empty = moving_average_crossover; empty STRATEGY_PARAMS = {} (also accepts a dict). With the
    defaults nothing is imported; otherwise `strategy.quant_model` (inside the function: no import
    cycle, strategy/ does not import config). JSON values: integers for the integer fields (7.0 counts as 7), numbers for
    the other numbers, booleans and texts rejected for them; one of its texts for a `choice` field; limits of
    `param_specs` and constraints of `__post_init__`.
    """
    name = (raw_name.strip().lower() or _DEFAULT_STRATEGY) if isinstance(raw_name, str) else raw_name
    if isinstance(raw_params, dict):
        parsed = dict(raw_params)
    elif isinstance(raw_params, str):
        text = raw_params.strip()
        try:
            parsed = json.loads(text) if text else {}
        except (ValueError, RecursionError):           # invalid JSON or nested too deeply
            parsed = None
        if not isinstance(parsed, dict):
            raise ValueError(_STRATEGY_PARAMS_TEXT.format(raw=_short_repr(raw_params)))
    else:
        raise ValueError(_STRATEGY_PARAMS_TEXT.format(raw=_short_repr(raw_params)))
    if name == _DEFAULT_STRATEGY and not parsed:
        return name, {}
    from strategy.quant_model import (
        STRATEGY_FIELDS_TEXT,
        STRATEGY_OPTION_TEXT,
        make_strategy,
        strategy_class,
        strategy_names,
    )

    names = strategy_names()
    if not isinstance(name, str) or name not in names:
        raise ValueError(f"STRATEGY must be one of {list(names)} (empty = {_DEFAULT_STRATEGY}), "
                                                  f"received {_short_repr(raw_name) if isinstance(raw_name, str) else repr(raw_name)}")
    if name == _DEFAULT_STRATEGY:
        raise ValueError("STRATEGY_PARAMS: for moving_average_crossover the windows are set with SHORT_WINDOW "
                                                  "and LONG_WINDOW")
    specs = strategy_class(name).param_specs
    allowed = [s.name for s in specs]
    # Very long names truncated, like the values: the message ends up in the logs and the page.
    unknown = sorted(k if len(k) <= _ECHO else k[:_ECHO] + "…" for k in map(str, parsed) if k not in allowed)
    if unknown:
        raise ValueError("STRATEGY_PARAMS: " + STRATEGY_FIELDS_TEXT.format(strategy=name, unknown=unknown,
                                                                         allowed=sorted(allowed)))
    values = {}
    try:
        for spec in specs:
            if spec.name not in parsed:
                continue
            value = parsed[spec.name]
            if spec.kind == "int":
                integral = isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)
                                                      and value.is_integer())
                if isinstance(value, bool) or not integral:
                    raise ValueError(f"{spec.name} must be an integer, received {_short_value(value)}")
                values[spec.name] = spec.check(int(value))
            elif spec.kind == "choice":
                if not isinstance(value, str):
                    raise ValueError(STRATEGY_OPTION_TEXT.format(field=spec.name, choices=list(spec.choices),
                                                                 received=_short_value(value)))
                values[spec.name] = spec.check(value)
            else:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"{spec.name} must be a number")
                # Limits checked on the JSON value (even a huge integer), then float: no OverflowError.
                values[spec.name] = float(spec.check(value))
        make_strategy(name, values)                     # constraints between fields (__post_init__)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"STRATEGY_PARAMS: {exc}") from exc
    return name, values


settings = Settings()
