# free signals: https://194-242-56-10.sslip.io/m/gh
"""
«Off = identical to before» safety net.

The fingerprints in `fixtures/backtest_off_before.json.gz` were recorded on the `main_claude` tree (5e6676c, after the merges) still intact, BEFORE any change to the code. The test recomputes the same cases with the current
code, with and without `rating_filter=off` in the request, and compares the whole JSON (compressed fixture) field by field: numbers with relative and absolute tolerance
1e-9, because the last bit of the floats changes from one CPU to another on GitHub's runners (a sha256 fingerprint on the
text failed at random).
The `dataset_sha256` field (fingerprint of the raw bytes of the data, runner-dependent) is not compared: the numbers are.
The only differences allowed are the two new fields of the dataclass in the `metrics["params"]` echo
(`rating_filter` and `trailing_channel_bars`): they are removed before the fingerprint.
In the grid cases only, the two keys added (`round_trips` and `sample_warning`) are also removed
from each cell and from `best`, after checking that they agree; the backtest bodies keep theirs.

To re-record the fingerprints (never widen the comparison: regenerate only from commit 5e6676c):

    git checkout 5e6676c -- strategy backtest core web main.py config.py   # tree from before
    python -m tests.test_off_identity --record                              # rewrites the fixture
    git checkout HEAD -- strategy backtest core web main.py config.py

The fingerprints depend on the numpy and pandas versions (those pinned in requirements).
"""

import gzip
import json
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("DATA_SOURCE", "mock")

import pandas as pd  # noqa: E402
import pytest  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "backtest_off_before.json.gz"
REL_TOL = ABS_TOL = 1e-9
NOW = pd.Timestamp("2026-11-27 13:37:11")            # frozen intraday mock series: it ends «now»
IGNORED_PARAMS = ("rating_filter", "trailing_channel_bars")
HASH_KEYS = ("dataset_sha256",)   # sha256 of the raw data bytes: changes with the last float bit, the numbers are checked anyway

_STOPS = {"stop_loss_pct": "3", "take_profit_pct": "6", "trailing_pct": "5"}
CASES = {
    "backtest_spy_1y_1d": ("backtest", {"symbol": "SPY", "period": "1y", "interval": "1d"}),
    "backtest_spy_1y_1d_events": ("backtest", {"symbol": "SPY", "period": "1y", "interval": "1d",
                                               "engine": "events"}),
    "backtest_spy_1y_1d_stops": ("backtest", {"symbol": "SPY", "period": "1y", "interval": "1d", **_STOPS}),
    "backtest_spy_1y_1d_stops_events": ("backtest", {"symbol": "SPY", "period": "1y", "interval": "1d",
                                                     "engine": "events", **_STOPS}),
    "backtest_btc_5d_5m": ("backtest", {"symbol": "BTC-USD", "period": "5d", "interval": "5m"}),
    "backtest_rsi_macd_1y_1d_stop": ("backtest", {"symbol": "SPY", "period": "1y", "interval": "1d",
                                                  "strategy": "rsi_macd_fuzzy", "stop_loss_pct": "3"}),
    "grid_spy_2y_slow": ("grid", {"symbol": "SPY", "period": "2y", "interval": "1d", "short_windows": "5,10",
                                  "long_windows": "30,50", "trailing_pct": "5"}),
}


def _strip(obj):
    """Removes from the `params` echoes the two new fields of the dataclass (absent in the earlier code)."""
    if isinstance(obj, dict):
        return {k: (_strip_params(v) if k == "params" and isinstance(v, dict)
                    else _strip_assumptions(v) if k == "assumptions" and isinstance(v, dict) else _strip(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_strip(v) for v in obj]
    return obj


def _strip_assumptions(assumptions: dict) -> dict:
    """Removes `approvals` (new row in the assumptions, absent in the earlier code)."""
    return _strip({k: v for k, v in assumptions.items() if k != "approvals"})


def _strip_params(params: dict) -> dict:
    return {k: v for k, v in params.items() if k not in IGNORED_PARAMS}


def _run(kind: str, query: dict) -> dict:
    from web import static_api, studies

    fn = static_api.backtest if kind == "backtest" else studies.grid
    return fn(dict(query), None)


def _strip_cell(cell: dict) -> dict:
    """Removes the keys of a grid cell (absent in the earlier code), after checking them."""
    if cell.get("round_trips") is None:
        assert cell.get("sample_warning") is None
    else:
        assert cell["sample_warning"] is (cell["round_trips"] < 30)
    return {k: v for k, v in cell.items() if k not in ("round_trips", "sample_warning")}


def _strip_grid(body: dict) -> dict:
    return {**body, "cells": [_strip_cell(c) for c in body["cells"]],
            "best": None if body["best"] is None else _strip_cell(body["best"])}


EXIT_KEYS = ("stop_loss_pct", "take_profit_pct", "trailing_pct", "trailing_channel_bars")


def _compute(extra: dict | None = None) -> dict:
    import utils.data_fetcher as df_mod

    original = df_mod.utc_now
    df_mod.utc_now = lambda: NOW
    try:
        out = {}
        for name, (kind, query) in CASES.items():
            body = _strip(_run(kind, {**query, **(extra or {})}))
            if kind == "backtest":                      # the key only with an exit level set
                exits = any(k in {**query, **(extra or {})} for k in EXIT_KEYS)
                assert ("trade_levels" in body) == exits, (name, exits)
                body.pop("trade_levels", None)
            out[name] = _strip_grid(body) if kind == "grid" else body
        return out
    finally:
        df_mod.utc_now = original


def _first_difference(got, want, path="$"):
    """First point where two JSONs differ (None if equal): numbers with tolerance, the rest exact."""
    if isinstance(want, bool) or isinstance(got, bool):
        return None if got is want else f"{path}: {got!r} instead of {want!r}"
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        if math.isnan(want) and math.isnan(got):
            return None
        if math.isclose(got, want, rel_tol=REL_TOL, abs_tol=ABS_TOL):
            return None
        return f"{path}: {got!r} instead of {want!r}"
    if isinstance(want, dict) and isinstance(got, dict):
        if set(got) != set(want):
            return f"{path}: keys {sorted(set(got) ^ set(want))} on one side only"
        for k in want:
            if k in HASH_KEYS:
                continue
            diff = _first_difference(got[k], want[k], f"{path}.{k}")
            if diff:
                return diff
        return None
    if isinstance(want, list) and isinstance(got, list):
        if len(got) != len(want):
            return f"{path}: {len(got)} items instead of {len(want)}"
        for i, (g, w) in enumerate(zip(got, want)):
            diff = _first_difference(g, w, f"{path}[{i}]")
            if diff:
                return diff
        return None
    return None if got == want else f"{path}: {got!r} instead of {want!r}"


@pytest.mark.parametrize("extra", [None, {"rating_filter": "off"}], ids=["none", "rating_filter_off"])
def test_off_results_match_main_claude(extra):
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as f:
        expected = json.load(f)
    got = json.loads(json.dumps(_compute(extra)))          # same types as the fixture (tuple -> lists)
    assert set(got) == set(expected)
    for name in expected:
        diff = _first_difference(got[name], expected[name], name)
        assert diff is None, diff


if __name__ == "__main__":
    if "--record" not in sys.argv:
        sys.exit("usage: python -m tests.test_off_identity --record")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    with open(FIXTURE, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as f:
        f.write(json.dumps(_compute(), sort_keys=True, separators=(",", ":")).encode())
    print("written", FIXTURE)
