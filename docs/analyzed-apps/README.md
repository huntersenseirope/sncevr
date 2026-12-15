# Analyzed apps

One sheet per reference app: what they use for
charts, indicators, notifications and backtesting on the phone.

| App | Package | Sheet |
|---|---|---|
| TradingView | `com.tradingview.tradingviewapp` | [sheet](tradingview.md) (public sources) |
| BTS – Backtest Strategy | `com.backtest` | [sheet](bts-backtest-strategy.md) (public sources) |
| TradeTracer | `ai.tradetracer.app` | [sheet](tradetracer.md) (no public source, waiting for the APK) |
| Replay Trader | `nl.buqe.chartreplay` | [sheet](replay-trader.md) (public sources) |

The sheets are compiled from **public sources**, with the source on each row; the script below
completes them with libraries, permissions and components when the APKs are available.

## How they are made

On your computer, with the phone connected over USB (USB debugging on) and the apps
installed from the Play Store:

```bash
npm i -g rea-agents                     # REA, MIT: https://github.com/morluto/REA
export REA_JADX_MCP_JAR=/path/to/jadx-headless-mcp-0.7.1-all.jar   # SHA-256 6e5eacf5…ff75
export REA_APKTOOL_COMMAND=/path/to/apktool                        # Apktool >= 3.0.2
rea inspect-adb-client && rea inspect-apktool-client                # all ready?
bash tools/analyze_apps.sh              # or: bash tools/analyze_apps.sh tradingview
```

The script copies each APK to `~/qts-apk/<app>/` (outside the repo), analyzes it with REA
and writes `<app>.md` here. Cost: €0 (REA, JADX, Apktool and adb are free).

## Rules

- The APKs and the full REA results **do not go into the repo**: they belong to third
  parties (`.gitignore` excludes `*.apk`).
- The sheets hold only declarations (libraries, permissions, components) and counts, with
  version and date. No code, text or image is copied from the app.
- The goal is to understand features and interoperability for QTS. No circumvention of
  protections, licenses or services (see REA's DISCLAIMER).
- The generated sheets must be reread by hand: the «What to bring to QTS» section is
  filled in after the reread.
