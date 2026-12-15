# free signals: https://194-242-56-10.sslip.io/m/gh
"""
tools/build_static_site.py
==========================
Builds the static dashboard for GitHub Pages (without a VM):

    python -m tools.build_static_site --out _site --state state --data state/data

* `index.html`  the usual dashboard (templates/dashboard.html)
* `config.js`   `window.QTS_STATIC`: no API, data from files and computations with Pyodide
* `py/`         the Python modules used in the browser and `manifest.json` with the list
* `state/`      bot state written by tools/bot_once.py (status, log, equity)
* `data/`       price snapshot written by tools/data_snapshot.py

From the state folder only the files the dashboard reads are copied.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Modules run in the browser: only numpy and pandas, no server, network or `config`.
# backtest/, core/pipeline.py and execution/ are needed by the event-driven backtest (`engine=events`);
# strategy/rating.py and web/rating.py by the technical consensus (/api/rating).
PY_FILES = [
    "strategy/__init__.py", "strategy/quant_model.py", "strategy/metrics.py", "strategy/research.py",
    "strategy/indicators.py", "strategy/rsi_macd.py", "strategy/volatility_breakout.py", "strategy/optimization.py",
    "utils/__init__.py", "utils/data_fetcher.py", "utils/logger.py",
    "backtest/__init__.py", "backtest/event_driven.py", "core/__init__.py", "core/pipeline.py",
    "execution/__init__.py", "execution/broker.py", "execution/reconcile.py",
    "web/__init__.py", "web/report.py", "web/static_api.py",
    # Technical consensus and pivots.
    "strategy/rating.py", "web/rating.py",
    # The bot's results and the strategy fitness.
    "strategy/fitness.py", "execution/trades.py", "web/bot_results.py",
]
# Modules that may be missing (they arrive with another branch): they enter PY_FILES, and therefore the site and
# the manifest, only if present; without them, the page says that feature is not available.
# Every other missing file is a build error.
# utils/candle_checks.py (candle quality in the backtest's assumptions): without it, the assumption is empty.
# utils/market_calendar.py (exchange calendars): without it, gaps follow the generic rule.
OPTIONAL_PY_FILES = ["web/studies.py", "utils/candle_checks.py", "utils/market_calendar.py"]
PY_FILES += [rel for rel in OPTIONAL_PY_FILES if (ROOT / rel).is_file()]
PYODIDE_PACKAGES = ["numpy", "pandas"]
PYODIDE_URL = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/"
STATE_FILES = ["status.json", "logs.json", "equity.csv"]


def build(out: Path, state: Path | None, data: Path | None, actions_url: str, pyodide_url: str) -> None:
    if out.exists():
        shutil.rmtree(out)
    (out / "py").mkdir(parents=True)
    shutil.copyfile(ROOT / "templates" / "dashboard.html", out / "index.html")
    config = {"pyodide": pyodide_url, "packages": PYODIDE_PACKAGES, "actions_url": actions_url}
    (out / "config.js").write_text(
        "// Static dashboard (GitHub Pages without a VM): bot on GitHub Actions, backtest in the browser.\n"
                f"window.QTS_STATIC = {json.dumps(config, indent=1)};\n", encoding="utf-8")
    files = list(PY_FILES)
    missing = [rel for rel in files if not (ROOT / rel).is_file()]
    if missing:
        raise FileNotFoundError(f"Site modules missing: {missing}")
    for rel in files:
        dst = out / "py" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, dst)
    (out / "py" / "manifest.json").write_text(
        json.dumps({"files": files, "packages": PYODIDE_PACKAGES}, indent=1) + "\n", encoding="utf-8")

    (out / "state").mkdir()
    if state and state.is_dir():
        for name in STATE_FILES:
            if (state / name).is_file():
                shutil.copyfile(state / name, out / "state" / name)
    (out / "data").mkdir()
    if data and data.is_dir():
        for f in data.iterdir():
            if f.suffix in {".csv", ".json"} and f.is_file():
                shutil.copyfile(f, out / "data" / f.name)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Static dashboard for GitHub Pages.")
    ap.add_argument("--out", type=Path, default=Path("_site"))
    ap.add_argument("--state", type=Path, help="folder of the bot's state")
    ap.add_argument("--data", type=Path, help="folder of the price snapshot")
    ap.add_argument("--actions-url", default="", help="page of the workflow, for the bot buttons")
    ap.add_argument("--pyodide-url", default=PYODIDE_URL)
    args = ap.parse_args(argv)
    build(args.out, args.state, args.data, args.actions_url, args.pyodide_url)
    print(f"Static site in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
