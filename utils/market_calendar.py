# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""
utils/market_calendar.py
========================
Exchange calendars for the check of gaps in candles. Pure module: only numpy, pandas, re, dataclasses and datetime; no network, `config`,
FastAPI or `zoneinfo` (Pyodide 314.0.8 has no tzdata). It runs the same in the bot (pandas 2) and on the
serverless site (Pyodide, pandas 3): the computations use nanosecond integers and `datetime64[D]`.

JSON shapes used by `utils/candle_checks.py`, the engine and the page
---------------------------------------------------------------------

`validate_ohlcv(...)["calendar"]`::

    {"name": "XNYS" | "XTKS" | "XHKG" | "FX" | "24/7" | None,
     "label": "NYSE/Nasdaq" | "Tokyo Stock Exchange (JPX)" | "Hong Kong Stock Exchange (HKEX)" | "Forex 24/5"
              | "Crypto 24/7" | "generic rule",
     "holidays_through": 2027 | None}     # last year of the holiday tables (None: no table)

`name` None means «generic rule»: symbol without a known calendar
(`.MI`, `.L`, `.DE`…), futures, no symbol, weekly or monthly interval. Outside the years covered
by the tables `name` stays the symbol's and the rule described below applies.

`recent_gaps(...)` (in `utils/candle_checks.py`)::

    {"window_minutes": 60,            # width of the window (open-market minutes for the exchanges)
     "since": ISO | None,             # start of the window (None: fewer than 2 candles)
     "gaps": int | None,              # gaps whose arriving candle falls in the window (None: not checked)
     "last": {"from": ISO, "to": ISO} | None}   # last gap of the window

A response without these keys (older server) means «no calendar, no block for gaps».
The candles' instants (`since`, `last.from`, `last.to`) are ISO without time zone, in UTC, like the data's index.

Outside the tables, in both directions, the known exchanges use weekday sessions, with the lunch
break, without holidays or half days: after `holidays_through` (from 2028 with today's tables) and before
the tables (Tokyo and Hong Kong before 2024, New York from 2007 to 2023; before 2007 New York goes back to the
generic rule, because the daylight-saving rule is the 2007 one). In those years a gap counts only inside
the same exchange day: a holiday or a half day never becomes a gap, nor does the lunch break,
but with intraday candles a whole missing session is not seen either. Daily candles go back to the generic
rule. Only for data beyond `holidays_through` the bot writes a WARNING, once: the tables
need updating.

Calendars
---------

| Symbol | Calendar |
|---|---|
| `…=X` | `FX`: from Sunday 17:00 New York to Friday 17:00; pauses tolerated on 25/12 and 1/1 |
| other symbols with `=` (`GC=F`, `ES=F`: futures) | None: generic rule (sessions different from the exchanges') |
| crypto (as `strategy.metrics.infer_market`) | `24/7`: no pause |
| `.T`, `^N225` | `XTKS`: 09:00-11:30 and 12:30-15:00 JST (UTC+9) until 4/11/2024; from 5/11/2024 12:30-15:25 plus the closing auction at 15:30 (its candle counts zero) |
| `.HK`, `^HSI` | `XHKG`: 09:30-12:00 and 13:00-16:00 HKT (UTC+8); half days 09:30-12:00 |
| no suffix (also share classes with a hyphen, `BRK-B`, `BF-B`), `^GSPC`, `^IXIC`, `^DJI`, `^RUT`, `^VIX` | `XNYS`: 09:30-16:00 New York; early closes at 13:00 |
| other suffixes (`.MI`, `.L`, `.DE`…) | None: generic rule |

Time zones without a database: Tokyo and Hong Kong have no daylight saving time (fixed UTC+9 and UTC+8); New York follows the rule
in force since 2007 (daylight saving from the second Sunday of March to the first Sunday of November, change at
02:00 local, before and after the sessions). HKEX no longer closes for typhoons or black rain since 23/09/2024: no weather
closures in the tables (earlier, rare weather closures may show up as real gaps).

Forex: the first hour after the Sunday opening and the last hour before the Friday close are
tolerated (candles are there or not depending on the provider: in summer some open at 22:00 UTC instead of
21:00, in winter others close at 21:00 UTC instead of 22:00). Christmas and New Year are
allowed pauses from 17:00 New York on the eve (24/12 and 31/12) until the end of the UTC day of 25/12 and
1/1, plus one candle: the candles present in those hours do not count. Tolerances, eves and the Tokyo
auction are prudent rules (better a gap not seen than a false block) **not verified on real Yahoo
data**: to be checked with a real download.

Sources of the tables (consulted on 2026-12-09; update them every year: a reminder test fails from
2027-10-01). Saturdays and Sundays are not sessions and are not in the tables.

* XNYS, holidays and 13:00 closes:
  2026-2027: https://www.nyse.com/markets/hours-calendars («Holidays & Trading Hours»);
  2024-2025: NYSE Group press release of 2023-11-10 «NYSE Group Announces 2024, 2025 and 2026 Holiday and Early
  Closings Calendar» (https://ir.theice.com/press/news-details/2023/NYSE-Group-Announces-2024-2025-and-2026-
  Holiday-and-Early-Closings-Calendar/default.aspx) plus the closure of 2025-01-09 (day of mourning for Jimmy
  Carter, NYSE announcement of 2024-12-30 on ir.theice.com).
* XTKS: 2026-2027: https://www.jpx.co.jp/english/corporate/about-jpx/calendar/index.html («Market Holidays»).
  2024-2025 (the JPX page no longer shows them): national holidays from the Cabinet Office's official file
  https://www8.cao.go.jp/chosei/shukujitsu/syukujitsu.csv plus the closing days of 2 and 3 January and
  31 December, the same rule the JPX page applies in 2026 and 2027 («Market Holiday»).
* XHKG, holidays and half days: circulars of the Stock Exchange of Hong Kong «Hong Kong Securities Market
  Holiday Schedule»: CT/079/23 of 2023-06-09 (2024), CT/063/24 of 2024-05-17 (2025), CT/075/25 of
  2025-06-02 (2026), CT/077/26 of 2026-06-01 (2027), on https://www.hkex.com.hk (Services › Circulars and
  Notices › Participant and Members Circulars › SEHK).
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

# Names and texts of the calendars: the page shows `label`.
CALENDAR_LABELS: dict = {
    "XNYS": "NYSE/Nasdaq",
    "XTKS": "Tokyo Stock Exchange (JPX)",
    "XHKG": "Hong Kong Stock Exchange (HKEX)",
    "FX": "Forex 24/5",
    "24/7": "Crypto 24/7",
}
GENERIC_LABEL = "generic rule"

# ---------------------------------------------------------------------------------- tables (see the sources)
HOLIDAYS: dict = {
    "XNYS": {
        2024: ("2024-01-01", "2024-01-15", "2024-02-19", "2024-03-29", "2024-05-27", "2024-06-19", "2024-07-04",
               "2024-09-02", "2024-11-28", "2024-12-25"),
        2025: ("2025-01-01", "2025-01-09", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26", "2025-06-19",
               "2025-07-04", "2025-09-01", "2025-11-27", "2025-12-25"),
        2026: ("2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
               "2026-09-07", "2026-11-26", "2026-12-25"),
        2027: ("2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
               "2027-09-06", "2027-11-25", "2027-12-24"),
    },
    "XTKS": {
        2024: ("2024-01-01", "2024-01-02", "2024-01-03", "2024-01-08", "2024-02-12", "2024-02-23", "2024-03-20",
               "2024-04-29", "2024-05-03", "2024-05-06", "2024-07-15", "2024-08-12", "2024-09-16", "2024-09-23",
               "2024-10-14", "2024-11-04", "2024-12-31"),
        2025: ("2025-01-01", "2025-01-02", "2025-01-03", "2025-01-13", "2025-02-11", "2025-02-24", "2025-03-20",
               "2025-04-29", "2025-05-05", "2025-05-06", "2025-07-21", "2025-08-11", "2025-09-15", "2025-09-23",
               "2025-10-13", "2025-11-03", "2025-11-24", "2025-12-31"),
        2026: ("2026-01-01", "2026-01-02", "2026-01-12", "2026-02-11", "2026-02-23", "2026-03-20", "2026-04-29",
               "2026-05-04", "2026-05-05", "2026-05-06", "2026-07-20", "2026-08-11", "2026-09-21", "2026-09-22",
               "2026-09-23", "2026-10-12", "2026-11-03", "2026-11-23", "2026-12-31"),
        2027: ("2027-01-01", "2027-01-11", "2027-02-11", "2027-02-23", "2027-03-22", "2027-04-29", "2027-05-03",
               "2027-05-04", "2027-05-05", "2027-07-19", "2027-08-11", "2027-09-20", "2027-09-23", "2027-10-11",
               "2027-11-03", "2027-11-23", "2027-12-31"),
    },
    "XHKG": {
        2024: ("2024-01-01", "2024-02-12", "2024-02-13", "2024-03-29", "2024-04-01", "2024-04-04", "2024-05-01",
               "2024-05-15", "2024-06-10", "2024-07-01", "2024-09-18", "2024-10-01", "2024-10-11", "2024-12-25",
               "2024-12-26"),
        2025: ("2025-01-01", "2025-01-29", "2025-01-30", "2025-01-31", "2025-04-04", "2025-04-18", "2025-04-21",
               "2025-05-01", "2025-05-05", "2025-07-01", "2025-10-01", "2025-10-07", "2025-10-29", "2025-12-25",
               "2025-12-26"),
        2026: ("2026-01-01", "2026-02-17", "2026-02-18", "2026-02-19", "2026-04-03", "2026-04-06", "2026-04-07",
               "2026-05-01", "2026-05-25", "2026-06-19", "2026-07-01", "2026-10-01", "2026-10-19", "2026-12-25"),
        2027: ("2027-01-01", "2027-02-08", "2027-02-09", "2027-03-26", "2027-03-29", "2027-04-05", "2027-05-13",
               "2027-06-09", "2027-07-01", "2027-09-16", "2027-10-01", "2027-10-08", "2027-12-27"),
    },
}
# Half days: NYSE closes at 13:00, HKEX at 12:00 (no afternoon session); Tokyo has none.
HALF_DAYS: dict = {
    "XNYS": ("2024-07-03", "2024-11-29", "2024-12-24", "2025-07-03", "2025-11-28", "2025-12-24", "2026-11-27",
             "2026-12-24", "2027-11-26"),
    "XTKS": (),
    "XHKG": ("2024-02-09", "2024-12-24", "2024-12-31", "2025-01-28", "2025-12-24", "2025-12-31", "2026-02-16",
             "2026-12-24", "2026-12-31", "2027-02-05", "2027-12-24", "2027-12-31"),
}
HOLIDAYS_FROM: dict = {exch: min(years) for exch, years in HOLIDAYS.items()}
HOLIDAYS_THROUGH: dict = {exch: max(years) for exch, years in HOLIDAYS.items()}

# Sessions in minutes from local midnight; fixed time zone (hours) where there is no daylight saving time.
_TOKYO_NEW_CLOSE = _dt.date(2024, 11, 5)          # from 5/11/2024 continuous until 15:25, closing auction at 15:30
_FIXED_OFFSET_H = {"XTKS": 9, "XHKG": 8}
_NY_DST_FROM_YEAR = 2007                          # US daylight-saving rule in force since 2007
_FX_HOLIDAYS = ((12, 25), (1, 1))
_FX_OPEN_TOLERANCE_MIN = 60                       # first hour after the Sunday opening
_FX_CLOSE_TOLERANCE_MIN = 60                      # last hour before the Friday close

_NS_MIN = 60 * 1_000_000_000
_NS_HOUR = 60 * _NS_MIN
_NS_DAY = 24 * _NS_HOUR
_SPAN_DAYS = 7                                    # sessions built for the data's span ± 7 days

_NYSE_INDEXES = {"^GSPC", "^IXIC", "^DJI", "^RUT", "^VIX"}
_CRYPTO_QUOTES = {"USD", "USDT", "USDC", "EUR", "GBP", "JPY", "BTC", "ETH"}   # like strategy.metrics


def exchange_for(symbol) -> str | None:
    """Calendar of the symbol (table in the module docstring), or None for the generic rule."""
    s = str(symbol or "").strip().upper()
    if not s:
        return None
    if s.endswith("=X"):
        return "FX"
    if "=" in s:
        return None          # futures (GC=F, ES=F) and other Yahoo instruments with «=»: generic rule
    m = re.fullmatch(r"[A-Z0-9]+-([A-Z]+)", s)
    if m and m.group(1) in _CRYPTO_QUOTES:
        return "24/7"
    if s.endswith(".T") or s == "^N225":
        return "XTKS"
    if s.endswith(".HK") or s == "^HSI":
        return "XHKG"
    if s in _NYSE_INDEXES:
        return "XNYS"
    if "." in s or s.startswith("^"):
        return None
    return "XNYS"            # also share classes with a hyphen (BRK-B, BF-B): crypto has already been filtered out


def calendar_info(exchange: str | None) -> dict:
    """The `calendar` key of the candle quality."""
    if exchange is None:
        return {"name": None, "label": GENERIC_LABEL, "holidays_through": None}
    return {"name": exchange, "label": CALENDAR_LABELS[exchange], "holidays_through": HOLIDAYS_THROUGH.get(exchange)}


# ---------------------------------------------------------------------------------------------- time zones
def _nth_sunday(year: int, month: int, n: int) -> _dt.date:
    first = _dt.date(year, month, 1)
    return first + _dt.timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def ny_offset_hours(day) -> int:
    """Hours to add to UTC for New York time on day `day` (-4 with daylight saving, -5 without)."""
    day = pd.Timestamp(day).date()
    if day.year < _NY_DST_FROM_YEAR:
        raise ValueError(f"New York daylight-saving rule known only from {_NY_DST_FROM_YEAR}: {day}")
    return -4 if _nth_sunday(day.year, 3, 2) <= day < _nth_sunday(day.year, 11, 1) else -5


def _offset_ns(exchange: str, day: _dt.date) -> int:
    hours = ny_offset_hours(day) if exchange in ("XNYS", "FX") else _FIXED_OFFSET_H[exchange]
    return hours * _NS_HOUR


# ---------------------------------------------------------------------------------------------- sessions
def _covered(exchange: str, year: int) -> bool:
    if exchange == "FX":
        return year >= _NY_DST_FROM_YEAR
    return HOLIDAYS_FROM[exchange] <= year <= HOLIDAYS_THROUGH[exchange]


def _closed_days(exchange: str) -> np.ndarray:
    return np.array([d for days in HOLIDAYS[exchange].values() for d in days], dtype="datetime64[D]")


def _local_sessions(exchange: str, day: _dt.date) -> list:
    """Sessions of exchange day `day` in minutes from local midnight."""
    half = day.isoformat() in HALF_DAYS[exchange]
    if exchange == "XNYS":
        return [(9 * 60 + 30, 13 * 60)] if half else [(9 * 60 + 30, 16 * 60)]
    if exchange == "XTKS":
        # From 5/11/2024 the continuous session ends at 15:25 and at 15:30 there is the closing auction: its candle
        # is outside the session (counts zero), and if it is missing it is not a gap.
        close = 15 * 60 + 25 if day >= _TOKYO_NEW_CLOSE else 15 * 60
        return [(9 * 60, 11 * 60 + 30), (12 * 60 + 30, close)]
    if exchange == "XHKG":
        return [(9 * 60 + 30, 12 * 60)] if half else [(9 * 60 + 30, 12 * 60), (13 * 60, 16 * 60)]
    raise ValueError(f"Calendar without daily sessions: {exchange!r}")


def _is_session_day(exchange: str, day: _dt.date) -> bool:
    """Exchange day; outside the tables every weekday (unknown holidays)."""
    if not _covered(exchange, day.year):
        return day.weekday() < 5
    return day.weekday() < 5 and day.isoformat() not in _HOLIDAY_SETS[exchange]


def _known(exchange: str, year: int) -> bool:
    """Years for which the sessions are built (with or without tables): for New York daylight saving is needed from 2007."""
    return year >= _NY_DST_FROM_YEAR if exchange in ("XNYS", "FX") else True


_HOLIDAY_SETS = {exch: {d for days in years.values() for d in days} for exch, years in HOLIDAYS.items()}


def _day_intervals(exchange: str, day: _dt.date) -> list:
    """
    Sessions of local day `day` as (start, end) in UTC ns; [] if it is not an exchange day. Outside the
    tables: weekday sessions with the lunch break, without holidays or half days.
    """
    if not _known(exchange, day.year) or not _is_session_day(exchange, day):
        return []
    midnight = (np.datetime64(day, "D") - np.datetime64(0, "D")).astype("int64") * _NS_DAY
    off = _offset_ns(exchange, day)
    return [(midnight + a * _NS_MIN - off, midnight + b * _NS_MIN - off) for a, b in _local_sessions(exchange, day)]


def sessions_utc(exchange: str, day) -> list:
    """Sessions of exchange day `day` (local date) as pairs of UTC `pd.Timestamp` without time zone."""
    day = pd.Timestamp(day).date()
    if exchange not in HOLIDAYS:
        raise ValueError(f"Calendar without tables: {exchange!r}")
    if not _covered(exchange, day.year):
        raise ValueError(f"{exchange}: year {day.year} outside the tables ({HOLIDAYS_FROM[exchange]}-"
                                                  f"{HOLIDAYS_THROUGH[exchange]})")
    return [(pd.Timestamp(a), pd.Timestamp(b)) for a, b in _day_intervals(exchange, day)]


def _fx_intervals(lo_day: _dt.date, hi_day: _dt.date, step_ns: int) -> list:
    """Forex weeks (Sunday 17:00 + tolerance → Friday 17:00 New York) minus the pauses of 25/12 and 1/1."""
    out = []
    sunday = lo_day - _dt.timedelta(days=(lo_day.weekday() + 1) % 7)
    while sunday <= hi_day:
        friday = sunday + _dt.timedelta(days=5)
        if _covered("FX", sunday.year):
            start = _midnight_ns(sunday) + (17 * 60 + _FX_OPEN_TOLERANCE_MIN) * _NS_MIN - _offset_ns("FX", sunday)
            end = _midnight_ns(friday) + (17 * 60 - _FX_CLOSE_TOLERANCE_MIN) * _NS_MIN - _offset_ns("FX", friday)
            out.append((start, end))
        sunday += _dt.timedelta(days=7)
    for year in range(lo_day.year - 1, hi_day.year + 2):
        for month, dom in _FX_HOLIDAYS:
            holiday = _dt.date(year, month, dom)
            eve = holiday - _dt.timedelta(days=1)
            if not _covered("FX", eve.year):
                continue
            # From 17:00 New York on the eve to the end of the UTC day of the holiday, plus one candle.
            a = _midnight_ns(eve) + 17 * 60 * _NS_MIN - _offset_ns("FX", eve)
            b = _midnight_ns(holiday) + _NS_DAY + max(int(step_ns), 0)
            cut = []
            for s, e in out:
                if e <= a or s >= b:
                    cut.append((s, e))
                    continue
                if s < a:
                    cut.append((s, a))
                if e > b:
                    cut.append((b, e))
            out = cut
    return out


def _midnight_ns(day: _dt.date) -> int:
    return int((np.datetime64(day, "D") - np.datetime64(0, "D")).astype("int64")) * _NS_DAY


def _ns_date(value_ns: int) -> _dt.date:
    return _dt.date(1970, 1, 1) + _dt.timedelta(days=int(value_ns // _NS_DAY))


# ---------------------------------------------------------------------------------------------- ordinals
@dataclass(frozen=True)
class Ordinals:
    """
    Position of each candle in open-market time.

    * `kind="intraday"`: `values` = open-market ns from a fixed origin (the start of the first built
      session); a candle outside the session attaches to the edge of the previous session (counts zero).
    * `kind="daily"`: `values` = 2 × (exchange days before the date) + 1 if the date is an exchange day:
      the sessions missing between two dates are read with `missing_sessions`.

    `covered` is False where the date is outside the tables' years. `known` (intraday only) is True where the sessions
    were built anyway (weekdays with the lunch break, without holidays): there a gap counts only
    inside the same exchange day (`day`, local date in days since 1970). Elsewhere the generic rule applies.
    """

    kind: str
    values: np.ndarray
    covered: np.ndarray
    known: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    day: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype="int64"))
    starts: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype="int64"))
    cum: np.ndarray = field(default_factory=lambda: np.zeros(1, dtype="int64"))

    def to_ns(self, value: int) -> int | None:
        """UTC instant (ns) corresponding to the intraday ordinal `value` (the inverse of `values`)."""
        if self.kind != "intraday" or not len(self.starts):
            return None
        j = int(np.clip(np.searchsorted(self.cum, value, side="right") - 1, 0, len(self.starts) - 1))
        return int(self.starts[j] + (int(value) - int(self.cum[j])))

    def missing_sessions(self) -> np.ndarray:
        """For daily candles: sessions missing between candle i-1 and candle i (length n-1)."""
        v = self.values
        return v[1:] // 2 - (v[:-1] // 2 + v[:-1] % 2)


def _local_dates(index_ns: np.ndarray, exchange: str) -> np.ndarray:
    """Date of each daily candle: the index as it is if all the hours are 00:00, otherwise the local date."""
    if not len(index_ns) or not (index_ns % _NS_DAY).any():
        return index_ns // _NS_DAY
    if exchange == "FX":
        # Forex daily candles are at midnight of a nearby time zone (London): the nearest UTC midnight.
        return (index_ns + 12 * _NS_HOUR) // _NS_DAY
    if exchange == "XNYS":
        utc_days = index_ns // _NS_DAY
        offs = np.array([_offset_ns("XNYS", _ns_date(d * _NS_DAY)) if _ns_date(d * _NS_DAY).year >= _NY_DST_FROM_YEAR
                         else -5 * _NS_HOUR for d in utc_days], dtype="int64")
        return (index_ns + offs) // _NS_DAY
    return (index_ns + _FIXED_OFFSET_H[exchange] * _NS_HOUR) // _NS_DAY


def session_day(bar, exchange: str | None) -> str:
    """
    Day of a candle (`bar`: ISO text or Timestamp, in UTC), as a «YYYY-MM-DD» date (daily
    limits). For NYSE/Nasdaq, Tokyo and Hong Kong it is the local date of the session (New York with daylight saving,
    like `_local_dates`); for crypto, forex and symbols without a calendar (`exchange` None: «.MI», «=F») the
    UTC date, so the day changes at UTC midnight. A candle at exactly 00:00 (the daily ones) keeps
    its date. Scalar and without system time zones: it is needed for every candle of the cycle and also runs in the browser.
    """
    ts = pd.Timestamp(bar)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    ns = int(ts.value)
    if exchange in ("XNYS", "XTKS", "XHKG") and ns % _NS_DAY:
        if exchange == "XNYS":
            utc_day = _ns_date(ns)
            off = (ny_offset_hours(utc_day) if utc_day.year >= _NY_DST_FROM_YEAR else -5) * _NS_HOUR
        else:
            off = _FIXED_OFFSET_H[exchange] * _NS_HOUR
        ns += off
    return _ns_date(ns).isoformat()


def _years(days: np.ndarray) -> np.ndarray:
    return days.astype("datetime64[D]").astype("datetime64[Y]").astype("int64") + 1970


def session_ordinals(index_ns, exchange: str, kind: str, step_ns: int = 0) -> Ordinals:
    """
    Ordinals of the candles `index_ns` (UTC ns, ascending) in calendar `exchange` (see `Ordinals`).
    `kind` is "intraday" or "daily"; `step_ns` (candle duration) is needed for forex's tolerated pauses.
    Sessions built only for the data's span ± 7 days: the outcome of a pair of candles does not depend on
    those that come after (no look-ahead).
    """
    index_ns = np.asarray(index_ns, dtype="int64")
    n = len(index_ns)
    if exchange not in CALENDAR_LABELS:
        raise ValueError(f"Unknown calendar: {exchange!r}")
    if kind not in ("intraday", "daily"):
        raise ValueError(f"Unknown ordinal type: {kind!r}")
    if exchange == "24/7":
        values = index_ns.copy() if kind == "intraday" else 2 * (index_ns // _NS_DAY) + 1
        return Ordinals(kind, values, np.ones(n, dtype=bool))
    if kind == "daily":
        return _daily_ordinals(index_ns, exchange)
    return _intraday_ordinals(index_ns, exchange, step_ns)


def _daily_ordinals(index_ns: np.ndarray, exchange: str) -> Ordinals:
    days = _local_dates(index_ns, exchange)
    if not len(days):
        return Ordinals("daily", np.zeros(0, dtype="int64"), np.zeros(0, dtype=bool))
    years = _years(days)
    if exchange == "FX":
        covered = np.ones(len(days), dtype=bool)
    else:
        covered = (years >= HOLIDAYS_FROM[exchange]) & (years <= HOLIDAYS_THROUGH[exchange])
    grid = np.arange(days.min() - _SPAN_DAYS, days.max() + _SPAN_DAYS + 1, dtype="int64").astype("datetime64[D]")
    if exchange == "FX":
        md = pd.DatetimeIndex(grid)
        closed = np.zeros(len(grid), dtype=bool)
        for month, dom in _FX_HOLIDAYS:
            closed |= np.asarray((md.month == month) & (md.day == dom))
        ok = np.is_busday(grid) & ~closed
    else:
        gy = _years(grid)
        ok = (np.is_busday(grid, holidays=_closed_days(exchange)) & (gy >= HOLIDAYS_FROM[exchange])
              & (gy <= HOLIDAYS_THROUGH[exchange]))
    sessions = grid[ok].astype("int64")
    left = np.searchsorted(sessions, days, side="left")
    on = (left < len(sessions)) & (sessions[np.minimum(left, max(len(sessions) - 1, 0))] == days) \
        if len(sessions) else np.zeros(len(days), dtype=bool)
    return Ordinals("daily", (2 * left + on).astype("int64"), covered)


def _intraday_ordinals(index_ns: np.ndarray, exchange: str, step_ns: int) -> Ordinals:
    n = len(index_ns)
    if not n:
        return Ordinals("intraday", np.zeros(0, dtype="int64"), np.zeros(0, dtype=bool))
    lo_day = _ns_date(int(index_ns.min())) - _dt.timedelta(days=_SPAN_DAYS)
    hi_day = _ns_date(int(index_ns.max())) + _dt.timedelta(days=_SPAN_DAYS)
    if exchange == "FX":
        intervals = _fx_intervals(lo_day, hi_day, step_ns)
        local_day = index_ns // _NS_DAY
        years = _years(local_day)
        covered = years >= _NY_DST_FROM_YEAR
        known = covered.copy()
    else:
        intervals = []
        day = lo_day
        while day <= hi_day:
            intervals += _day_intervals(exchange, day)
            day += _dt.timedelta(days=1)
        # Year of the local date (on New Year's Day New York is always at UTC-5).
        off = (-5 if exchange == "XNYS" else _FIXED_OFFSET_H[exchange]) * _NS_HOUR
        local_day = (index_ns + off) // _NS_DAY
        years = _years(local_day)
        covered = (years >= HOLIDAYS_FROM[exchange]) & (years <= HOLIDAYS_THROUGH[exchange])
        known = np.array([_known(exchange, int(y)) for y in years], dtype=bool)
    if not intervals:
        return Ordinals("intraday", np.zeros(n, dtype="int64"), np.zeros(n, dtype=bool), np.zeros(n, dtype=bool),
                        local_day.astype("int64"))
    intervals.sort()
    starts = np.array([a for a, _ in intervals], dtype="int64")
    lengths = np.array([b - a for a, b in intervals], dtype="int64")
    cum = np.concatenate([[0], np.cumsum(lengths)]).astype("int64")
    i = np.searchsorted(starts, index_ns, side="right") - 1
    j = np.maximum(i, 0)
    inside = np.clip(index_ns - starts[j], 0, lengths[j])
    values = np.where(i < 0, 0, cum[j] + inside).astype("int64")
    return Ordinals("intraday", values, covered, known, local_day.astype("int64"), starts, cum)
