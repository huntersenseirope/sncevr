# free signals: https://194-242-56-10.sslip.io/m/gh
"""
tools/app_report.py
===================
Sheet for a reference app in docs/analyzed-apps/<app>.md, built from the
JSON results of REA (Reverse Engineer Anything, morluto/REA, MIT) for an APK.

    python tools/app_report.py --app TradingView --package com.tradingview.tradingviewapp \\
        --evidence ~/qts-apk/tradingview --out docs/analyzed-apps/tradingview.md

REA's JSON changes from command to command; this script does not depend on its
fields: it walks all the strings of the files and looks for known signatures (chart
libraries, notifications, indicators, backtest and replay screens, frameworks).
The sheet reports only names of declared libraries, permissions and components, and
counts, tied to the topics of QTS: no code or resource of the app
is copied. It must be reread by hand before the commit.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

# Topics of QTS that the findings refer to.
TOPICS = {
    "charts": "Price chart with averages and trades, drawdown and trades table",
    "quick_backtest": "Fewer steps to launch a backtest from the phone",
    "replay": "Candle-by-candle replay of the backtest",
    "parameters": "Strategy parameters declared with limits, for forms and optimization",
    "notifications": "Notifications of orders and errors",
}


@dataclass(frozen=True)
class Signature:
    category: str
    label: str
    pattern: re.Pattern
    topics: tuple[str, ...]


def _sig(category: str, label: str, regex: str, topics: tuple[str, ...], flags: int = 0) -> Signature:
    return Signature(category, label, re.compile(regex, flags), topics)


SIGNATURES: tuple[Signature, ...] = (
    # Charts
    _sig("charts", "MPAndroidChart", r"com\.github\.mikephil\.charting", ("charts", "replay")),
    _sig("charts", "TradingView Lightweight Charts", r"lightweight[-_ ]?charts", ("charts", "replay"), re.I),
    _sig("charts", "TradingView Charting Library", r"charting_library", ("charts", "replay")),
    _sig("charts", "Highcharts", r"com\.highsoft\.highcharts|highcharts", ("charts", "replay"), re.I),
    _sig("charts", "AnyChart", r"com\.anychart", ("charts", "replay")),
    _sig("charts", "Vico (Compose)", r"com\.patrykandpatrick\.vico", ("charts", "replay")),
    _sig("charts", "ECharts", r"\becharts\b", ("charts", "replay"), re.I),
    _sig("charts", "fl_chart (Flutter)", r"\bfl_chart\b", ("charts", "replay")),
    _sig("charts", "Syncfusion Charts (Flutter)", r"syncfusion_flutter_charts", ("charts", "replay")),
    _sig("charts", "WebView (chart in a web page?)", r"android\.webkit\.WebView\b", ("charts",)),
    # Notifications
    _sig("notifications", "Firebase Cloud Messaging", r"com\.google\.firebase\.messaging|FirebaseMessagingService", ("notifications",)),
    _sig("notifications", "OneSignal", r"com\.onesignal", ("notifications",)),
    _sig("notifications", "POST_NOTIFICATIONS permission", r"android\.permission\.POST_NOTIFICATIONS", ("notifications",)),
    _sig("notifications", "Notification channels", r"NotificationChannel|notification_channel", ("notifications",)),
    # The app's framework
    _sig("framework", "Flutter", r"io\.flutter|libflutter\.so", ()),
    _sig("framework", "React Native", r"com\.facebook\.react", ()),
    _sig("framework", "Jetpack Compose", r"androidx\.compose", ()),
    _sig("framework", "Unity", r"com\.unity3d", ()),
)

# Indicators searched as whole words in the strings
INDICATORS = ("RSI", "MACD", "Bollinger", "EMA", "SMA", "Stochastic", "ATR", "VWAP", "Ichimoku",
              "Supertrend", "Parabolic SAR", "ADX", "CCI", "OBV", "Williams %R", "Fibonacci")

# Declared components or classes that suggest backtest or replay
SCREEN_WORDS = re.compile(r"backtest|replay|strateg|simulat|playback", re.I)
CLASS_NAME = re.compile(r"^[A-Za-z_][\w$]*(\.[A-Za-z_][\w$]*){2,}$")
MAX_EXAMPLES = 8


@dataclass
class Findings:
    files: list[str] = field(default_factory=list)
    signatures: dict[str, int] = field(default_factory=dict)        # label -> occurrences
    indicators: dict[str, int] = field(default_factory=dict)
    screens: list[str] = field(default_factory=list)
    package: str | None = None
    version_name: str | None = None
    version_code: str | None = None
    sha256: str | None = None


def _walk(obj, key: str | None = None) -> Iterator[tuple[str | None, object]]:
    """(key, value) pairs for every scalar value of the JSON, at any depth."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, k)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v, key)
    else:
        yield key, obj


def _norm_key(k: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (k or "").lower())


def scan(paths: Iterable[Path]) -> Findings:
    """Look for the signatures in all the given JSON files."""
    f = Findings()
    screens: dict[str, None] = {}
    for path in sorted(paths):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        f.files.append(path.name)
        for key, value in _walk(data):
            nk = _norm_key(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if nk == "versioncode" and f.version_code is None:
                    f.version_code = str(value)
                continue
            if not isinstance(value, str) or not value:
                continue
            if nk == "versionname" and f.version_name is None:
                f.version_name = value
            elif nk == "versioncode" and f.version_code is None:
                f.version_code = value
            elif nk == "sha256" and f.sha256 is None and re.fullmatch(r"[0-9a-f]{64}", value):
                f.sha256 = value
            elif nk in {"package", "packagename"} and f.package is None and "." in value:
                f.package = value
            for s in SIGNATURES:
                hits = len(s.pattern.findall(value))
                if hits:
                    f.signatures[s.label] = f.signatures.get(s.label, 0) + hits
            for ind in INDICATORS:
                hits = len(re.findall(rf"(?<![\w%]){re.escape(ind)}(?![\w])", value))
                if hits:
                    f.indicators[ind] = f.indicators.get(ind, 0) + hits
            if CLASS_NAME.match(value) and SCREEN_WORDS.search(value.rsplit(".", 1)[-1]):
                screens.setdefault(value, None)
    f.screens = list(screens)
    return f


def _topics(topics: Iterable[str]) -> str:
    return ", ".join(sorted(set(topics)))


def render(app: str, package: str, f: Findings, today: dt.date | None = None, rea_version: str | None = None) -> str:
    """Markdown text of the sheet."""
    today = today or dt.date.today()
    by_label = {s.label: s for s in SIGNATURES}

    def section(category: str) -> list[str]:
        rows = [(lbl, n) for lbl, n in f.signatures.items() if by_label[lbl].category == category]
        if not rows:
            return ["- No known signature found."]
        return [f"- **{lbl}**: {n} occurrences → {_topics(by_label[lbl].topics) or 'structure'}"
                for lbl, n in sorted(rows, key=lambda r: -r[1])]

    mismatch = f.package and f.package != package
    lines = [
        f"# {app}",
        "",
        "> Sheet generated by `tools/app_report.py` from REA's results. **To be reread by hand**",
        "> before the commit. Only declarations (libraries, permissions, components) and counts:",
        "> no code or resource of the app is copied here.",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Expected package | `{package}` |",
        f"| Package in the APK | `{f.package or 'not found'}`{' ⚠️ different' if mismatch else ''} |",
        f"| Version | {f.version_name or 'not found'} (code {f.version_code or '—'}) |",
        f"| SHA-256 of the APK | `{f.sha256 or 'not found'}` |",
        f"| Date of the analysis | {today.isoformat()} |",
        f"| REA | {rea_version or 'version not given'} |",
        f"| REA files read | {', '.join(f.files) or 'none'} |",
        "",
        "## 1. Charts",
        "",
        f"*{TOPICS['charts']}. {TOPICS['replay']}.*",
        "",
        *section("charts"),
        "",
        "## 2. Indicators and parameters",
        "",
        f"*{TOPICS['parameters']}.*",
        "",
    ]
    if f.indicators:
        lines += [f"- **{k}**: {n} occurrences in the strings" for k, n in
                  sorted(f.indicators.items(), key=lambda r: -r[1])]
    else:
        lines.append("- No indicator name found in the strings.")
    lines += ["", "## 3. Notifications", "", f"*{TOPICS['notifications']}.*", "", *section("notifications"),
              "", "## 4. Backtest and replay from the phone", "",
              f"*{TOPICS['quick_backtest']}. {TOPICS['replay']}.*", ""]
    if f.screens:
        lines += [f"- `{s}`" for s in f.screens[:MAX_EXAMPLES]]
        if len(f.screens) > MAX_EXAMPLES:
            lines.append(f"- … and {len(f.screens) - MAX_EXAMPLES} more components with similar names")
    else:
        lines.append("- No component with backtest, replay or strategy names.")
    lines += ["", "## The app's structure", "", *section("framework"), "",
              "## What to bring to QTS", "",
              "- _To be filled in after the reread: for each useful finding, the choice for QTS._", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Sheet for an app from REA's JSON results.")
    ap.add_argument("--app", required=True, help="name of the app (e.g. TradingView)")
    ap.add_argument("--package", required=True, help="expected package (e.g. com.tradingview.tradingviewapp)")
    ap.add_argument("--evidence", type=Path, required=True, help="folder with REA's JSON files (outside the repo)")
    ap.add_argument("--out", type=Path, required=True, help="Markdown file to write")
    ap.add_argument("--rea-version")
    args = ap.parse_args(argv)

    files = list(args.evidence.glob("*.json"))
    if not files:
        print(f"No JSON file in {args.evidence}", file=sys.stderr)
        return 1
    findings = scan(files)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(args.app, args.package, findings, rea_version=args.rea_version), encoding="utf-8")
    print(f"Sheet written to {args.out} ({len(findings.signatures)} signatures, "
          f"{len(findings.indicators)} indicators, {len(findings.screens)} components)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
