"""
tools/data_snapshot.py
======================
Daily price snapshot for the dashboard on GitHub Pages.

    python -m tools.data_snapshot --out state/data --symbols SPY,QQQ,BTC-USD

Downloads the whole history of daily candles from Yahoo (`max`, like the
"max" period of /api/backtest) for each symbol and writes
`<SYMBOL>.csv` plus `index.json` (rows, first and last date, outcome). If Yahoo
does not answer for a symbol, the previous file stays as it is and `index.json`
reports it: the dashboard shows the date of the last successful update.
Exits with 1 if at least one symbol was not updated.

With `--if-older-than HOURS` it downloads only the symbols whose last successful update
is older than HOURS; a failed symbol is retried after RETRY_AFTER_HOURS, so as not to
query Yahoo at every run (it is the same source as the bot's).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from utils import data_fetcher  # noqa: E402
from web.static_api import snapshot_name  # noqa: E402

DEFAULT_SYMBOLS = "SPY,QQQ,AAPL,MSFT,BTC-USD,ETH-USD"
PERIOD = "max"
RETRY_AFTER_HOURS = 3.0


def file_name(symbol: str) -> str:
    return snapshot_name(symbol)


def _due(entry: dict, hours: float, now: datetime) -> bool:
    """True if the symbol must be downloaded: never succeeded, older than `hours`, or failed a while ago."""
    def ts(key: str) -> datetime | None:
        try:
            return datetime.fromisoformat(entry[key])
        except (KeyError, ValueError, TypeError):
            return None
    failed_at = ts("failed_at")
    if not entry.get("ok") and failed_at and now - failed_at < timedelta(hours=RETRY_AFTER_HOURS):
        return False                                    # failed a short while ago: wait
    updated_at = ts("updated_at")
    return not entry.get("ok") or updated_at is None or now - updated_at >= timedelta(hours=hours)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Daily price snapshot for the static dashboard.")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--symbols", default=DEFAULT_SYMBOLS, help="comma-separated")
    ap.add_argument("--if-older-than", type=float, metavar="HOURS",
                    help="does nothing if the last successful snapshot for all symbols is more recent")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)

    index_path = args.out / "index.json"
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        index = {"symbols": {}}
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    now_dt = datetime.now(timezone.utc)
    if args.if_older_than is not None:
        skipped = [x for x in symbols if not _due(index["symbols"].get(x, {}), args.if_older_than, now_dt)]
        if skipped:
            print(f"Not to be updated now: {', '.join(skipped)}")
        symbols = [x for x in symbols if x not in skipped]
    now = now_dt.isoformat()
    code = 0
    for symbol in symbols:
        entry = index["symbols"].get(symbol, {})
        try:
            path = args.out / file_name(symbol)
        except ValueError as exc:              # invalid symbol: it is reported and the loop goes on
            code = 1
            index["symbols"][symbol] = {"ok": False, "error": str(exc), "failed_at": now}
            print(f"{symbol}: {exc}", file=sys.stderr)
            continue
        try:
            frame = data_fetcher.fetch_yahoo(symbol, PERIOD, "1d")
            frame.index.name = "date"
            frame.round(6).to_csv(path)
            entry = {"file": path.name, "rows": len(frame), "first": str(frame.index[0].date()),
                     "last": str(frame.index[-1].date()), "updated_at": now, "ok": True}
            print(f"{symbol}: {len(frame)} rows up to {entry['last']}")
        except Exception as exc:  # network, Yahoo, nonexistent symbol
            code = 1
            if path.exists() and "rows" not in entry:
                old = pd.read_csv(path, index_col=0, parse_dates=True)
                entry = {"file": path.name, "rows": len(old), "first": str(old.index[0].date()),
                         "last": str(old.index[-1].date())}
            entry.update({"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}", "failed_at": now})
            print(f"{symbol}: NOT updated ({entry['error']})", file=sys.stderr)
        index["symbols"][symbol] = entry
    index["written_at"] = now
    index_path.write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
