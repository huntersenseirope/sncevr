# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
web/rating.py
=============
GET /api/rating: reading of the parameters and response, shared
by the API (main.py) and the serverless site (`web/static_api.rating`), so the two responses and the
error texts are the same. Pure module: no network, FastAPI or `config` at module level.

Response
--------
`GET /api/rating?symbol=SPY&timeframes=15m,1h,1d` (both optional: the bot's symbol, all the
timeframes)::

    {"symbol": "SPY",                          # uppercase, like /api/backtest
     "evaluated_at": "2026-12-09T14:35:12",    # computation time, UTC without time zone
     "method": METHOD_TEXT,
     "timeframes": {
        "15m": {"available": true, "interval": "15m", "period": "1mo",
                "data_source": "yahoo" | "mock" | "snapshot", "data_warning": bool,   # true = simulated series
                "bar": "2026-12-09T14:15:00",  # start of the last closed candle (the one that votes): closed
                                               # both at evaluated_at and at the data download time
                "close": float,                # close of that candle
                "label": "strong_buy" | "buy" | "neutral" | "sell" | "strong_sell" | null,
                "label_text": "strong buy" | … | "insufficient data",
                "score": float | null,         # (buys − sells)/total, 6 decimals; null with insufficient data
                "buy": int, "sell": int, "neutral": int, "total": int, "missing": int,   # total + missing = 21
                "reason": str,                 # only with label null
                "groups": {"moving_averages": {label, label_text, score, buy, sell, neutral, total, missing},
                           "oscillators": {…}},
                "votes": [{"name": "sma10", "group": "moving_averages", "vote": 1 | 0 | -1 | null}, …21]},
        "1h": {…},
        "1d": {…} | {"available": false, "interval": "1d", "reason": str}},
     "pivots": {"based_on": "2026-12-08",      # date of the last closed daily candle
                "high": float, "low": float, "close": float,
                "classic": {"P", "R1", "R2", "R3", "S1", "S2", "S3"},
                "fibonacci": {"P", "R1", "R2", "R3", "S1", "S2", "S3"}} | null}

Only the requested timeframes appear in `timeframes`, in the order 15m, 1h, 1d. `pivots` is computed
only when 1d is among the requested timeframes and available (no extra download); otherwise null.

Closed candles (fix): a candle votes only if it is closed both at `evaluated_at` and at the download
time (`fetched_at`, rule of `TradingEngine._closed_bars`): data taken from the cache or downloaded
while the candle was forming do not close it. Without a download time the last candle stays open.
Same rule for the pivots. `frames[tf]` of `rating_response` = (data, source, period, fetched_at | None).
On the serverless site `static_api.rating(params, csv_text, now=None, fetched_at=None)`: the page passes
as `fetched_at` the snapshot's time (`data/index.json` → `symbols[SYMBOL].updated_at`, ISO with time zone);
without it (mock series, missing index) the last daily candle stays open.

Errors (422 from the API with the same text as the static site's `ValueError`):
`SYMBOL_ERROR`, `TIMEFRAMES_ERROR` (received value truncated to `ECHO_MAX` characters plus «…»). Only
from the API: 503 with `Retry-After: 5` and `RATING_BUSY_DETAIL` when `RATING_MAX_CONCURRENT` requests are already in
progress (each may download three series). A timeframe that cannot be computed is not an error: it stays
`available: false` with the reason (`DOWNLOAD_REASON`, `STATIC_INTRADAY_REASON`, `NO_CLOSED_REASON`).
"""

from __future__ import annotations

# Texts.
SYMBOL_ERROR = "The symbol must have 1 to 20 characters."
TIMEFRAMES_ERROR = "timeframes must contain only 15m, 1h and 1d separated by commas, received {raw!r}"
ECHO_MAX = 40                   # characters of the received value repeated in the error text (then «…»)
RATING_MAX_CONCURRENT = 2       # /api/rating requests in progress together on the server
RATING_BUSY_DETAIL = ("Technical consensus busy: 2 requests already in progress (each downloads up to three series). "
                                            "Try again in a few seconds.")
# Download failed on the server (type and error, 200 characters at most).
DOWNLOAD_REASON = "data not available: {kind}: {message}"
# Serverless site: only the daily snapshot.
STATIC_INTRADAY_REASON = "without a server there are only daily candles: 15m and 1h are computed with the API"
NO_CLOSED_REASON = "insufficient data: no closed candle"


def parse_rating_query(symbol_raw, timeframes_raw, default_symbol: str) -> tuple[str, list[str]]:
    """
    (symbol, timeframes) from the /api/rating parameters. Symbol: the bot's if missing; the
    length (1-20) is counted on the received value, then edge spaces are removed, like the
    backtest. `timeframes`: empty or missing = all; values among 15m, 1h and 1d separated by commas
    (edge spaces tolerated), duplicates removed, in the order of `TIMEFRAMES`. In the error text the received
    value is truncated to `ECHO_MAX` characters.
    """
    from strategy.rating import TIMEFRAMES

    raw_symbol = str(default_symbol if symbol_raw is None else symbol_raw)
    symbol = raw_symbol.strip()
    if not (1 <= len(raw_symbol) <= 20 and symbol):
        raise ValueError(SYMBOL_ERROR)
    raw = "" if timeframes_raw is None else str(timeframes_raw)
    if not raw.strip():
        return symbol, list(TIMEFRAMES)
    wanted = [part.strip() for part in raw.split(",")]
    if any(part not in TIMEFRAMES for part in wanted):
        # At most ECHO_MAX characters of the received value in the text (422 of the API and the site).
        shown = raw if len(raw) <= ECHO_MAX else raw[:ECHO_MAX] + "…"
        raise ValueError(TIMEFRAMES_ERROR.format(raw=shown))
    return symbol, [tf for tf in TIMEFRAMES if tf in wanted]


def download_reason(exc: BaseException) -> str:
    """Reason of a timeframe whose download failed (type and message, 200 characters)."""
    return DOWNLOAD_REASON.format(kind=type(exc).__name__, message=str(exc)[:200])


def utc_time(value):
    """
    UTC time without time zone (`pd.Timestamp`) from seconds since 1970 (`DataInfo.fetched_at`), from an ISO text
    (with or without time zone: `updated_at` of data/index.json) or from a `Timestamp`; None if missing, 0 or unreadable.
    """
    import math

    import pandas as pd

    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            return pd.Timestamp(float(value), unit="s") if math.isfinite(value) and value > 0 else None
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if ts is pd.NaT:
        return None
    return ts.tz_convert("UTC").tz_localize(None) if ts.tzinfo is not None else ts


def _closed(data, tf: str, now, fetched):
    """Candles closed both at `now` and at the download time; without a download time the last one stays open."""
    from strategy.rating import last_closed

    fetched = utc_time(fetched)
    if fetched is None:
        return data.iloc[:-1]
    return last_closed(data, tf, min(now, fetched))


def _timeframe(tf: str, frame, now) -> tuple[dict, object]:
    """(timeframe entry, closed candles or None) for `frames[tf]` = (data, source, period, fetched_at)."""
    from strategy.rating import technical_rating

    if isinstance(frame, str):
        return {"available": False, "interval": tf, "reason": frame}, None
    data, source, period, fetched = frame
    try:
        closed = _closed(data, tf, now, fetched)
        rated = technical_rating(closed)
    except ValueError as exc:            # no closed candle, missing columns
        return {"available": False, "interval": tf, "reason": str(exc)}, None
    entry = {"available": True, "interval": tf, "period": period, "data_source": source,
             "data_warning": source == "mock"}
    entry.update(rated)
    return entry, closed


def rating_response(symbol: str, frames: dict, now) -> dict:
    """
    Response of /api/rating. `frames[tf]` = (data, source, period, download time or
    None) or the text of the reason why the timeframe is missing; a candle votes only if it is closed both
    at `now` (UTC without time zone) and at the download time.
    `pivots` from the last closed daily candle, only if 1d is among the computed timeframes.
    """
    import pandas as pd

    from strategy.rating import METHOD_TEXT, TIMEFRAMES, pivots

    now = pd.Timestamp(now)
    out = {"symbol": symbol.strip().upper(), "evaluated_at": now.isoformat(), "method": METHOD_TEXT,
           "timeframes": {}, "pivots": None}
    for tf in TIMEFRAMES:
        if tf not in frames:
            continue
        entry, closed = _timeframe(tf, frames[tf], now)
        out["timeframes"][tf] = entry
        if tf == "1d" and closed is not None:
            out["pivots"] = pivots(closed)
    return out
